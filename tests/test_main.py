# SPDX-License-Identifier: Apache-2.0
"""The agent, end to end with a scripted model: the ReAct loop, the human step (interrupt / resume), output
validation, restarts, stop, the step budget, and messages sent while a turn works (steering)."""

import json
import threading
import time

from harness.agents.main import Main
from harness.model import Reply, ScriptedModel, call
from harness.rag.embed import HashEmbedder
from harness.rag.index import SearchIndex
from harness.store import Store
from harness.tools.core import ToolError, needs_approval
from harness.tools.workspace import Workspace


class Setup:
    def __init__(self, tmp_path, steps):
        self.tmp = tmp_path
        self.store = Store(tmp_path / "data")
        self.ws_row = self.store.create_workspace("Test")
        self.chat = self.store.create_chat(self.ws_row["id"])
        self.ws = Workspace(self.store.folder(self.ws_row["id"]) / "files-root")
        self.index = SearchIndex(self.store.folder(self.ws_row["id"]) / "index.db", HashEmbedder())
        self.model = ScriptedModel(steps)
        self.main = self.make()

    def make(self):
        def model_for(cancel):
            self.model.cancel = cancel
            return self.model
        return Main(self.store, lambda chat: (self.ws, self.index), model_for, checkpoints=self.tmp / "checkpoints.db")

    def say(self, text, level="low", wait=True):
        self.main.send(self.chat["id"], text, level)
        if wait:
            assert self.main.idle(self.chat["id"], 20)

    def kinds(self):
        return [m["kind"] for m in self.store.messages(self.chat["id"])]

    def waiting(self, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            cards = [e for e in self.main.bus.of(self.chat["id"], "card") if e.get("state") == "waiting"]
            if cards:
                return cards[-1]["card"]
            time.sleep(0.02)
        raise AssertionError("no card came")

    def reply(self):
        return [m for m in self.store.messages(self.chat["id"]) if m["role"] == "assistant"][-1]["content"]


def test_a_plain_reply_is_stored_named_and_traced(tmp_path):
    s = Setup(tmp_path, ["Hello! How can I help?"])
    s.say("hi there")
    assert s.kinds() == ["user", "assistant"] and s.reply() == "Hello! How can I help?"
    assert s.store.chat(s.chat["id"])["title"] == "hi there"
    trace = s.store.traces(s.chat["id"])[0]["body"]
    assert trace["how"] == "done" and len(trace["steps"]) == 1
    first = s.model.requests[0]
    assert first["messages"][0]["role"] == "system" and "Zen" in first["messages"][0]["content"]
    assert len(first["tools"]) == 14


def test_a_tool_then_an_answer_and_the_turn_is_searchable_later(tmp_path):
    s = Setup(tmp_path, [call("read", path="notes.md"), "The note says the launch is on Friday."])
    s.ws.put("notes.md", b"Launch: Friday")
    s.say("what does my note say?")
    tool = [m for m in s.store.messages(s.chat["id"]) if m["role"] == "tool"][0]
    assert "Launch: Friday" in tool["content"] and s.kinds() == ["user", "assistant", "tool", "assistant"]
    hits = s.index.search("launch Friday", ("chat",), 3)[0]
    assert hits and "launch is on Friday" in hits[0].text  # remembered for search_knowledge(in="chats")


def test_a_question_pauses_the_turn_and_the_answer_resumes_it(tmp_path):
    s = Setup(tmp_path, [call("ask_user", question="Day first or month first?", options=["day", "month"]),
                         lambda msgs: f"You chose {[m for m in msgs if m['role'] == 'tool'][-1]['content']}"])
    s.say("count April orders", wait=False)
    card = s.waiting()
    assert card["type"] == "question" and card["options"] == ["day", "month"]
    s.main.answer(s.chat["id"], {"choice": "day"})
    assert s.main.idle(s.chat["id"], 10) and '"answer": "day"' in s.reply()


def test_a_typed_message_answers_the_waiting_question(tmp_path):
    s = Setup(tmp_path, [call("ask_user", question="Which file?", options=["a", "b"]), "Using b."])
    s.say("open it", wait=False)
    s.waiting()
    s.say("b please")
    tool = [m for m in s.store.messages(s.chat["id"]) if m["role"] == "tool"][-1]
    assert '"answer": "b please"' in tool["content"] and s.reply() == "Using b."


def test_an_approval_is_carried_out_only_on_a_yes(tmp_path):
    s = Setup(tmp_path, [call("delete", path="old.txt"), "Deleted.", call("delete", path="keep.txt"), "Kept it."])
    s.ws.put("old.txt", b"x")
    s.ws.put("keep.txt", b"y")
    s.say("delete old.txt", wait=False)
    assert s.waiting()["type"] == "approval"
    s.main.answer(s.chat["id"], {"approved": True})
    assert s.main.idle(s.chat["id"], 10) and not s.ws.exists("old.txt")
    s.say("delete keep.txt", wait=False)
    end = time.time() + 10
    while len([e for e in s.main.bus.of(s.chat["id"], "card") if e.get("state") == "waiting"]) < 2:
        assert time.time() < end
        time.sleep(0.02)
    s.main.answer(s.chat["id"], {"approved": False})
    assert s.main.idle(s.chat["id"], 10) and s.ws.exists("keep.txt")


def test_a_waiting_turn_survives_a_restart(tmp_path):
    s = Setup(tmp_path, [call("ask_user", question="Go on?", options=["yes", "no"])])
    s.say("start", wait=False)
    s.waiting()
    s.model.steps = ["Going on, as you said."]
    again = s.make()  # a new app over the same store and checkpoints
    assert again.restore() == 1
    again.answer(s.chat["id"], {"choice": "yes"})
    assert again.idle(s.chat["id"], 10)
    assert [m for m in s.store.messages(s.chat["id"]) if m["role"] == "assistant"][-1]["content"] == "Going on, as you said."


def test_a_reply_placing_a_missing_file_is_put_right_without_a_rewrite(tmp_path):
    s = Setup(tmp_path, ["Here: ![Chart](charts/none.png)", "never asked for"])
    s.say("show the chart")
    assert "check" not in s.kinds() and s.reply() == "Here:"
    assert any("charts/none.png" in c for c in s.store.traces(s.chat["id"])[-1]["body"]["checks"])


def test_the_words_are_not_policed_live(tmp_path):
    # the live numbers check sent 4 good replies of 5 back in real chats (2026-12-06): the evals measure it instead
    s = Setup(tmp_path, [call("read", path="sales.csv"), "Sales were 1,234, then 5,678 and 9,999.", "never asked for"])
    s.ws.put("sales.csv", b"month,sales\nJan,120\n")
    s.say("sales?")
    assert "check" not in s.kinds() and s.reply() == "Sales were 1,234, then 5,678 and 9,999."


def test_the_same_failing_call_is_refused_the_second_time(tmp_path):
    s = Setup(tmp_path, [call("read", path="missing.md"), call("read", path="missing.md"), "It isn't there."])
    s.say("read missing.md")
    tools = [m["content"] for m in s.store.messages(s.chat["id"]) if m["role"] == "tool"]
    assert "already failed" in tools[1]


def test_a_stop_ends_the_turn(tmp_path):
    def slow(msgs):
        time.sleep(0.3)
        return "too late"
    s = Setup(tmp_path, [slow, "unused"])
    s.say("long one", wait=False)
    time.sleep(0.05)
    s.main.stop(s.chat["id"])
    assert s.main.idle(s.chat["id"], 10)
    states = [e["state"] for e in s.main.bus.of(s.chat["id"], "turn")]
    assert states[-1] in ("stopped", "done")


def test_a_message_sent_while_the_turn_works_joins_it_before_the_next_step(tmp_path):
    entered, gate = threading.Event(), threading.Event()

    def first(msgs):
        entered.set()
        gate.wait(5)
        return call("read", path="")

    def second(msgs):
        said = [str(m.get("content")) for m in msgs if m["role"] == "user"]
        return "steered" if any("split by region" in t for t in said) else "not steered"

    s = Setup(tmp_path, [first, second])
    s.say("analyse sales", wait=False)
    assert entered.wait(5)
    s.main.send(s.chat["id"], "also split by region")  # while the first step runs
    gate.set()
    assert s.main.idle(s.chat["id"], 10)
    assert s.reply() == "steered" and s.kinds() == ["user", "assistant", "tool", "steer", "assistant"]
    assert len(s.store.traces(s.chat["id"])) == 1  # one turn, not two


def test_one_message_waits_to_join_and_can_be_taken_back(tmp_path):
    entered, gate = threading.Event(), threading.Event()

    def first(msgs):
        entered.set()
        gate.wait(5)
        return call("read", path="")

    def second(msgs):
        said = [str(m.get("content")) for m in msgs if m["role"] == "user"]
        return "joined" if any("by region" in t for t in said) else "alone"

    s = Setup(tmp_path, [first, second])
    s.say("analyse sales", wait=False)
    assert entered.wait(5)
    chat = s.chat["id"]
    assert s.main.steer(chat, "also by region") and s.main.queued(chat) == ["also by region"]
    assert not s.main.steer(chat, "and by month")  # one at a time: the page shows it, and ✕ takes it back
    assert s.main.unsteer(chat) == ["also by region"] and s.main.queued(chat) == []
    assert s.main.running_for(chat) >= 0  # a page that comes now starts its clock where the turn's is
    gate.set()
    assert s.main.idle(chat, 10)
    assert s.reply() == "alone" and "steer" not in s.kinds() and s.main.running_for(chat) is None
    assert s.main.unsteer(chat) == []  # nothing waits now


def test_stop_gives_a_waiting_message_back_instead_of_starting_a_turn_with_it(tmp_path):
    entered = threading.Event()

    def slow(msgs):
        entered.set()
        time.sleep(0.3)
        return call("read", path="")

    s = Setup(tmp_path, [slow, "unused", "unused"])
    s.say("long one", wait=False)
    assert entered.wait(5)
    assert s.main.steer(s.chat["id"], "actually, stop and do X")
    assert s.main.stop(s.chat["id"]) == ["actually, stop and do X"]
    assert s.main.idle(s.chat["id"], 10)
    assert [m["kind"] for m in s.store.messages(s.chat["id"])].count("user") == 1  # no new turn began


def test_a_waiting_message_joins_after_the_turns_question_is_answered_not_as_its_answer(tmp_path):
    entered = threading.Event()

    def asks(msgs):
        entered.set()
        time.sleep(0.2)  # the message comes while this step works
        return call("ask_user", question="Day first or month first?", options=["day", "month"])

    def after(msgs):
        said = [str(m.get("content")) for m in msgs if m["role"] == "user"]
        return "with the note" if any("use euros" in t for t in said) else "without it"

    s = Setup(tmp_path, [asks, after])
    s.say("convert the dates", wait=False)
    assert entered.wait(5)
    assert s.main.steer(s.chat["id"], "use euros too")
    s.waiting()
    assert s.main.queued(s.chat["id"]) == ["use euros too"]  # still waiting: the question is the user's to answer
    s.main.answer(s.chat["id"], {"choice": "day"})
    assert s.main.idle(s.chat["id"], 10)
    assert s.reply() == "with the note" and s.kinds().count("steer") == 1


def test_a_message_that_comes_as_the_turn_ends_starts_the_next_turn(tmp_path):
    entered, gate = threading.Event(), threading.Event()

    def last(msgs):
        entered.set()
        gate.wait(5)
        return "First answer."

    s = Setup(tmp_path, [last, "Second answer."])
    s.say("hi", wait=False)
    assert entered.wait(5)
    assert s.main.steer(s.chat["id"], "and another thing")  # no step left to join: it starts a turn of its own
    gate.set()
    assert s.main.idle(s.chat["id"], 10)
    assert s.kinds() == ["user", "assistant", "user", "assistant"] and s.reply() == "Second answer."


def test_the_last_steps_are_told_how_many_are_left(tmp_path, monkeypatch):
    from harness.agents import main as main_module
    monkeypatch.setattr(main_module, "MAX_ROUNDS", 3)
    monkeypatch.setattr(main_module, "STEPS_WARN", 1)
    s = Setup(tmp_path, [call("read", path=""), call("read", path=""), "Done."])
    s.say("look around")
    assert "2 steps left" in s.model.requests[1]["messages"][-1]["content"]
    assert "check" not in s.kinds()  # the note goes with that step only


def test_the_last_round_gets_no_tools(tmp_path, monkeypatch):
    from harness.agents import main as main_module
    monkeypatch.setattr(main_module, "MAX_ROUNDS", 2)
    s = Setup(tmp_path, [call("read", path=""), call("read", path=""), "Here is what I found."])
    s.say("look around")
    assert s.model.requests[-1]["tool_choice"] == "none" and s.reply() == "Here is what I found."


def test_a_picture_a_tool_showed_goes_to_the_model_as_a_picture(tmp_path):
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (20, 20), "red").save(buf, "PNG")
    s = Setup(tmp_path, [call("read", path="red.png"), "It is a red square."])
    s.ws.put("red.png", buf.getvalue())
    s.say("what is in red.png?")
    sent = s.model.requests[1]["messages"]
    parts = [m for m in sent if isinstance(m.get("content"), list)][-1]["content"]
    assert parts[1]["type"] == "image_url" and parts[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_the_workspace_rides_on_the_users_messages_all_first_then_only_changes(tmp_path):
    s = Setup(tmp_path, ["one", "two", "three"])
    s.ws.put("sales.csv", b"a\n1\n")
    s.ws.put("work/tmp.txt", b"x")
    s.say("hi")
    s.ws.put("notes.md", b"new")
    s.say("again")
    s.say("third")
    users = [m for m in s.store.messages(s.chat["id"]) if m["kind"] == "user"]
    assert "[Workspace now:\nsales.csv" in users[0]["content"] and "work/" not in users[0]["content"]
    assert "[Workspace changes since the last message:\n+ notes.md" in users[1]["content"]
    assert "Workspace" not in users[2]["content"] and users[2]["text"] == "third"  # nothing changed: no note


def test_a_cut_tells_the_turn_what_left_and_carries_standing_instructions(tmp_path, monkeypatch):
    from harness.agents import context
    s = Setup(tmp_path, ["Oui.", "D'accord."])
    s.say("From now on, always answer in French. " + "filler words here " * 300)
    first = s.model.requests[0]
    base = s.model.count_tokens(first["messages"][:1], first["tools"])
    monkeypatch.setattr(context, "WINDOW", base + 600)
    s.say("and now?")
    turn2 = [m for m in s.store.messages(s.chat["id"]) if m["kind"] == "user"][-1]
    assert "1 earlier turn of this chat is out of view" in turn2["content"] and "This chat started" in turn2["content"]
    assert "always answer in French" in turn2["content"] and "[Workspace now:" in turn2["content"]
    assert not any("filler words" in str(m.get("content")) for m in s.model.requests[-1]["messages"])


def test_an_earlier_turns_bulk_goes_once_it_ends(tmp_path):
    s = Setup(tmp_path, [call("read", path="big.txt"), "It is long.", "Next answer."])
    s.ws.put("big.txt", b"a line of the long file\n" * 800)
    s.say("read big.txt")
    s.say("and then?")
    tool = [m for m in s.model.requests[-1]["messages"] if m["role"] == "tool"][0]
    assert len(tool["content"]) < 3_200 and "an earlier result, shortened" in tool["content"]


def test_copies_of_the_apps_notes_are_taken_out_of_a_reply(tmp_path):
    s = Setup(tmp_path, ["[Fri 04 Dec 2026, 14:05] The answer is 4.\n[Workspace now:\nx.csv: table, 3 bytes]"])
    s.say("2+2?")
    assert s.reply() == "The answer is 4."


def test_a_picture_sent_with_a_message_goes_to_the_model_with_it(tmp_path):
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (20, 20), "green").save(buf, "PNG")
    s = Setup(tmp_path, ["A green square."])
    s.ws.put("photo.png", buf.getvalue(), by="user")
    s.main.send(s.chat["id"], "what is this?", "low", ["photo.png"])
    assert s.main.idle(s.chat["id"], 20)
    assert s.kinds()[:2] == ["user", "picture"]  # no read call needed
    parts = [m for m in s.model.requests[0]["messages"] if isinstance(m.get("content"), list)][0]["content"]
    assert parts[1]["type"] == "image_url"


def test_a_page_placed_while_still_broken_gets_a_note(tmp_path, monkeypatch):
    from harness.tools import browser
    monkeypatch.setattr(browser, "available", lambda: True)
    monkeypatch.setattr(browser, "try_page", lambda html, shot, card=None: {"errors": ["Uncaught TypeError: x is null"],
                                                                 "clicked": ["Start"]})
    s = Setup(tmp_path, [call("write", path="game.html", content="<button>Start</button>"),
                         "Here's your game! ![Game](game.html)", "never asked for"])
    s.say("make a game")
    assert "check" not in s.kinds()
    assert s.reply().startswith("Here's your game! ![Game](game.html)\n\n> **Note:** game.html fails when used: ")
    assert "x is null" in s.reply() and s.reply().endswith("- it may not work yet.")


def test_the_time_stamp_carries_the_time_zone():
    from datetime import datetime, timedelta, timezone
    from harness.agents import notes, prompts
    stamped = prompts.stamp(datetime(2026, 12, 5, 9, 30, tzinfo=timezone(timedelta(hours=5, minutes=30))))
    assert stamped == "[Sat 05 Dec 2026, 09:30 UTC+05:30]" and notes.without_notes(stamped + " Hello.") == "Hello."


def test_a_web_picture_no_tool_returned_is_taken_out(tmp_path):
    s = Setup(tmp_path, ["Here: ![Panda](https://made.up/panda.jpg)", "never asked for"])
    s.say("show me a red panda")
    assert "check" not in s.kinds() and s.reply() == "Here:"


def test_a_web_picture_from_a_search_is_shown_without_any_approval(tmp_path, monkeypatch):
    from harness.tools import web
    monkeypatch.setattr(web, "_ddgs_images", lambda q, backend: [
        {"title": "Panda", "image": "https://upload.example.org/panda.jpg", "width": 9, "height": 9,
         "url": "https://commons.example.org/p", "source": "Commons"}])
    s = Setup(tmp_path, [call("web_search", query="red panda", kind="images"),
                         "Here: ![A red panda](https://upload.example.org/panda.jpg)"])
    s.say("show me a red panda")
    assert "check" not in s.kinds() and "card" not in s.kinds()  # shown: no file, no approval
    assert s.ws.paths() == []


def test_several_downloads_in_one_step_are_one_approval(tmp_path, monkeypatch):
    from harness.tools import web
    monkeypatch.setattr(web.webpage, "look", lambda url, **k: {"url": url, "name": url.rsplit("/", 1)[1],
                                                               "host": "example.org", "bytes": 1024})
    got = []
    monkeypatch.setattr(web, "carry_out_download", lambda ws, approval, **k: (
        got.append(approval["name"]), web.ok({"path": approval["name"]}))[1])
    s = Setup(tmp_path, [{"text": "", "calls": [call("download", url="https://example.org/a.png"),
                                                call("download", url="https://example.org/b.png")]},
                         "Both are in your files."])
    s.say("download both", wait=False)
    card = s.waiting()
    assert card["type"] == "approval" and len(card["items"]) == 2 and "a.png" in card["summary"]
    s.main.answer(s.chat["id"], {"approved": True})
    assert s.main.idle(s.chat["id"], 10) and got == ["a.png", "b.png"]
    tools = [m for m in s.store.messages(s.chat["id"]) if m["role"] == "tool"]
    assert len(tools) == 2  # each call gets its result


def test_a_change_to_agent_md_rides_on_the_next_message_and_the_system_prompt_holds(tmp_path):
    from harness.tools import files
    s = Setup(tmp_path, [call("edit", path="agent.md", old_text=files.AGENT_ZEN,
                              new_text=files.AGENT_ZEN + "\n- lives in Pune"), "Noted.", "Hello."])
    files.ensure_agent_md(s.ws)
    s.say("remember: I live in Pune")
    s.say("hi again")
    systems = {r["messages"][0]["content"] for r in s.model.requests}
    assert len(systems) == 1 and "lives in Pune" not in next(iter(systems))  # the cached prompt's start never changed
    last = [m for m in s.store.messages(s.chat["id"]) if m["kind"] == "user"][-1]["content"]
    assert "[agent.md was changed since you last saw it" in last and "- lives in Pune" in last
    s.model.steps.append("Again.")
    s.say("third")
    assert "agent.md was changed" not in [m for m in s.store.messages(s.chat["id"]) if m["kind"] == "user"][-1]["content"]


def test_pictures_beyond_the_cap_keep_the_newest_and_old_tool_pictures_become_a_line():
    from harness.agents import context
    pic = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}
    user_pic = {"role": "user", "kind": "picture", "by": "user", "content": [{"type": "text", "text": "[sent]"}, pic]}
    tries = {"role": "user", "kind": "picture", "by": "tools", "content": [{"type": "text", "text": "[tries]"}] + [pic] * 8}
    out = context.fewer_pictures([user_pic, tries])
    assert sum(p.get("type") == "image_url" for p in out[1]["content"]) == 6  # the newest 6 of the 8 stay
    assert isinstance(out[0]["content"], str)  # the oldest went, not the newest
    assert isinstance(context.lean(tries)["content"], str) and isinstance(context.lean(user_pic)["content"], list)


def test_a_page_changed_several_times_in_one_step_is_tried_once_after_the_last(tmp_path, monkeypatch):
    import json
    from harness.model import Reply, ToolCall
    from harness.tools import files
    tries = []
    monkeypatch.setattr(files, "try_page", lambda path, content, keep=None: (tries.append(content) or
                        ({"tried": "Tried in a browser: no errors."}, [])))
    edits = [ToolCall(f"c{i}", "edit", json.dumps({"path": "card.html", "old_text": f"v{i}", "new_text": f"v{i + 1}"}))
             for i in range(3)]
    s = Setup(tmp_path, [Reply(tool_calls=edits, finish="tool_calls"), "Done."])
    s.ws.put("card.html", b"<p>v0</p>")
    s.say("make it v3")
    results = [json.loads(m["content"]) for m in s.store.messages(s.chat["id"]) if m["role"] == "tool"]
    assert tries == ["<p>v3</p>"]  # once, the page as the last edit left it
    assert [r.get("tried", "")[:13] for r in results] == ["Not tried yet", "Not tried yet", "Tried in a br"]


def test_a_new_chat_is_named_after_its_first_answer_from_the_same_prompt(tmp_path):
    s = Setup(tmp_path, ["The harvest was 41 tonnes.", "Kiwi Harvest Size From The Orchard Report", "Yes."])
    s.model.names_chats = True
    s.say("how big was the kiwi harvest in the report?")
    assert s.store.chat(s.chat["id"])["title"] == "Kiwi Harvest Size From The Orchard Report"
    answer, naming = s.model.requests[0]["messages"], s.model.requests[1]["messages"]
    assert naming[:len(answer)] == answer and naming[-1]["content"].startswith("[App] Name this conversation")
    s.say("and the year before?")  # named once: the second answer is just an answer
    assert s.store.chat(s.chat["id"])["title"] == "Kiwi Harvest Size From The Orchard Report" and len(s.model.requests) == 3


def test_a_chat_that_begins_with_a_greeting_is_named_once_it_has_a_subject(tmp_path):
    s = Setup(tmp_path, ["Hi! What's on your mind?", "none",
                         "Here is your samurai game.", "Samurai Fighting Game In The Browser",
                         "Done."])
    s.model.names_chats = True
    s.say("hi")
    assert s.store.chat(s.chat["id"])["title"] == "hi"  # no subject yet: its words stay, not a name from the notes
    s.say("make me a samurai fighting game")
    assert s.store.chat(s.chat["id"])["title"] == "Samurai Fighting Game In The Browser"
    s.say("make it harder")  # named: the third answer is just an answer
    assert len(s.model.requests) == 5


def test_the_naming_prompt_says_to_name_from_the_users_words_and_not_the_apps_notes():
    from harness.agents import prompts
    assert "not from the app's notes" in prompts.TITLE and "write only: none" in prompts.TITLE
    assert prompts.clean_title("none") == "" and prompts.clean_title("None.") == ""


def test_a_turn_stopped_in_the_middle_of_a_step_says_where_it_stopped(tmp_path):
    from harness.model import Cancelled
    s = Setup(tmp_path, [])

    def stuck(msgs):  # the model still thinking when the user stops
        s.model.cancel.wait(5)
        raise Cancelled
    s.model.steps.append(stuck)
    s.say("a hard one", wait=False)
    time.sleep(0.2)
    s.main.stop(s.chat["id"])
    assert s.main.idle(s.chat["id"], 10)
    trace = s.store.traces(s.chat["id"])[-1]["body"]
    assert trace["how"] == "stopped" and trace["stopped_in"]["step"] == 1 and trace["stopped_in"]["prompt_tokens"] > 0


def test_a_fault_in_the_app_still_ends_the_turn_and_says_why(tmp_path):
    def broken(messages):
        raise RuntimeError("a bug in a node")
    s = Setup(tmp_path, [broken, "Fine now."])
    s.say("hi")
    chat = s.chat["id"]
    assert not s.main.running(chat)  # before: the turn stayed "running" (its live dot on) until the next message
    errors = s.main.bus.of(chat, "error")
    assert errors and "RuntimeError: a bug in a node" in errors[-1]["message"]
    trace = s.store.traces(chat)[0]["body"]
    assert trace["how"] == "failed" and "a bug in a node" in trace["error"]
    s.say("again")  # the chat goes on
    assert s.reply() == "Fine now." and not s.main.running(chat)


def test_each_message_gets_its_own_id_while_chats_store_at_once(tmp_path):
    store = Store(tmp_path / "data")
    ws = store.create_workspace("Busy")
    chats = [store.create_chat(ws["id"])["id"] for _ in range(4)]
    got: dict[str, list[tuple[int, int]]] = {c: [] for c in chats}

    def write(chat):
        for n in range(150):
            got[chat].append((store.append(chat, "assistant", {"role": "assistant", "content": f"{chat}:{n}"}), n))
    threads = [threading.Thread(target=write, args=(c,)) for c in chats]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    by_id = {m["id"]: (c, m["content"]) for c in chats for m in store.messages(c)}
    for chat, ids in got.items():  # each id returned is that chat's own message, the one just stored
        assert all(by_id[i] == (chat, f"{chat}:{n}") for i, n in ids)


def test_a_step_counts_its_prompt_once(tmp_path):
    s = Setup(tmp_path, ["Hello!"])
    counted = []
    real = s.model.count_tokens
    s.model.count_tokens = lambda messages, tools=None, level=None: counted.append(1) or real(messages, tools)
    s.say("hi")
    assert len(counted) == 1  # fit() counts it; the step's numbers reuse that (before: 2, a round trip each)


def test_a_store_from_before_loses_its_lane_column_and_keeps_its_traces(tmp_path):
    import sqlite3
    db = sqlite3.connect(tmp_path / "zen.db")  # as the two-agent design left it: a lane on every trace
    db.executescript("CREATE TABLE traces (id INTEGER PRIMARY KEY, chat TEXT NOT NULL, ref TEXT NOT NULL, lane TEXT "
                     "NOT NULL, body TEXT NOT NULL, created TEXT NOT NULL); INSERT INTO traces (chat, ref, lane, body, "
                     "created) VALUES ('c', 't1', 'main', '{\"how\": \"done\"}', '2026-12-01');")
    db.commit()
    db.close()
    store = Store(tmp_path)
    store.add_trace("c", "t2", {"how": "failed"})
    assert [(t["ref"], t["body"]["how"]) for t in store.traces("c")] == [("t1", "done"), ("t2", "failed")]
    assert "lane" not in {r[1] for r in store._db.execute("PRAGMA table_info(traces)")}


def test_every_turn_is_traced_with_its_prompt_version_and_latency(tmp_path, monkeypatch):
    from harness.agents import main as main_module, prompts
    from harness.tools import registry
    s = Setup(tmp_path, ["Hello!"])
    s.say("hi")
    trace = s.store.traces(s.chat["id"])[0]["body"]
    assert trace["prompt"] == main_module.PROMPT == prompts.version(registry.specs())
    assert {"first_token_seconds", "prompt_seconds", "cached_tokens", "prompt_tokens"} <= set(trace["steps"][0])
    # the version is the prompt's words: the same words, the same version; one word changed, another
    assert prompts.version(registry.specs()) == main_module.PROMPT
    monkeypatch.setattr(prompts, "MAIN", prompts.MAIN.replace("assistant", "helper", 1))
    assert prompts.version(registry.specs()) != main_module.PROMPT


# ---------------------------------------------------------------- the review of 2026-12-22
def results(s):
    return [json.loads(m["content"]) for m in s.store.messages(s.chat["id"]) if m["role"] == "tool"]


def test_a_script_that_failed_runs_again_once_its_file_is_fixed(tmp_path):
    s = Setup(tmp_path, [call("write", path="game.py", content="print(1/0)\n"), call("run_python", file="game.py"),
                         call("run_python", file="game.py"),
                         call("edit", path="game.py", old_text="1/0", new_text="6*7"),
                         call("run_python", file="game.py"), "It works now."])
    s.say("make a game")
    _, first, same, _, fixed = results(s)
    assert first["status"] == "failed" and "already failed" in same["error"]  # nothing changed: the loop rule holds
    assert fixed["status"] == "ok" and fixed["output"].strip() == "42"


def test_a_failed_call_may_be_made_again_after_the_user_answers(tmp_path):
    s = Setup(tmp_path, [call("read", path="plan.txt"), call("ask_user", question="Is it there now?", options=["Yes", "No"]),
                         call("read", path="plan.txt"), "Read."])
    s.say("read my plan", wait=False)
    s.waiting()
    s.ws.put("plan.txt", b"the plan", by="user")
    s.main.answer(s.chat["id"], {"choice": "Yes"})
    assert s.main.idle(s.chat["id"], 20)
    assert results(s)[-1]["status"] == "ok" and "the plan" in results(s)[-1]["text"]


def test_stop_ends_a_running_script_and_the_next_message_is_answered(tmp_path):
    slow = "import time\nprint('begun', flush=True)\nopen('part.txt', 'w').write('half')\ntime.sleep(60)"
    s = Setup(tmp_path, [{"calls": [call("run_python", code=slow), call("read", path="part.txt")]}, "The second answer."])
    s.say("run it", wait=False)
    end = time.time() + 20
    while not (s.ws.files / "part.txt").exists() and time.time() < end:
        time.sleep(0.05)
    began = time.time()
    s.main.stop(s.chat["id"])
    s.main.send(s.chat["id"], "something else")  # at once, while the stopped turn is still ending
    assert s.main.idle(s.chat["id"], 20) and time.time() - began < 15  # not the script's 60 s
    assert [e["state"] for e in s.main.bus.of(s.chat["id"], "turn")] == ["running", "stopped", "running", "done"]
    assert s.reply() == "The second answer."
    script, read = results(s)
    assert script["status"] == "stopped" and "begun" in script["output"] and script["files"] == ["part.txt"]
    assert read["status"] == "stopped"  # every call has its result, so the chat stays whole for the model
    assert s.kinds().count("user") == 2 and "steer" not in s.kinds()


def test_stop_lets_go_of_any_tool_that_takes_long(tmp_path, monkeypatch):
    from harness.agents import main as agent
    from harness.tools import registry
    monkeypatch.setattr(agent, "STOP_WAIT", 0.1)
    begun = threading.Event()

    def reading(ctx, url, start=0):
        begun.set()
        time.sleep(3)
    monkeypatch.setattr(registry.TOOLS["web_fetch"], "run", reading)
    s = Setup(tmp_path, [call("web_fetch", url="https://slow.example")])
    s.say("read it", wait=False)
    assert begun.wait(10)
    began = time.time()
    s.main.stop(s.chat["id"])
    assert s.main.idle(s.chat["id"], 10) and time.time() - began < 2
    assert results(s)[0]["status"] == "stopped"


def test_a_stop_pressed_before_the_turn_begins_still_stops_it(tmp_path):
    s = Setup(tmp_path, ["never written", "The next one."])
    opened = s.main.open_workspace
    s.main.open_workspace = lambda chat: (time.sleep(0.3), opened(chat))[1]  # a project that opens slowly
    s.main.send(s.chat["id"], "go")
    time.sleep(0.1)
    s.main.stop(s.chat["id"])
    assert s.main.idle(s.chat["id"], 10)
    assert [e["state"] for e in s.main.bus.of(s.chat["id"], "turn")][-1] == "stopped" and s.model.requests == []
    s.model.steps = ["The next one."]
    s.say("again")
    assert s.reply() == "The next one."


def test_an_approved_action_that_fails_is_told_and_the_turn_goes_on(tmp_path, monkeypatch):
    from harness.tools import web

    def refused(ws, approval):
        raise ToolError("The site refused the download (403).")
    monkeypatch.setattr(web, "carry_out_download", refused)
    monkeypatch.setattr(web, "download", lambda url, save_as=None: needs_approval("download", "Download a.csv?", url=url))
    s = Setup(tmp_path, [{"calls": [call("download", url="https://a.example/a.csv"), call("delete", path="old.txt")]},
                         "The site refused it; the old file is gone."])
    s.ws.put("old.txt", b"old")
    s.say("get it and tidy up", wait=False)
    s.waiting()
    s.main.answer(s.chat["id"], {"approved": True})
    assert s.main.idle(s.chat["id"], 20)
    got, gone = results(s)
    assert got["status"] == "failed" and "403" in got["error"] and gone["done"] == "deleted old.txt"
    assert s.reply().startswith("The site refused it") and not s.main.bus.of(s.chat["id"], "error")


def test_a_question_whose_options_are_not_a_list_is_sent_back(tmp_path):
    s = Setup(tmp_path, [call("ask_user", question="Which?", options="red, blue"),
                         call("ask_user", question="Which?", options=["red", "blue"]), "Blue it is."])
    s.say("pick", wait=False)
    assert s.waiting()["options"] == ["red", "blue"] and "options must be a list" in results(s)[0]["error"]
    s.main.answer(s.chat["id"], {"choice": "blue"})
    assert s.main.idle(s.chat["id"], 20)


def test_a_long_turns_shortening_ends_with_it():
    from harness.agents import context

    def count(messages):
        return sum(len(str(m.get("content") or "")) for m in messages)

    def step(i):
        return [{"role": "assistant", "content": "", "tool_calls": [{"id": f"{i}", "function": {"name": "read", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": f"{i}", "content": "x" * 20_000}]
    system = [{"role": "system", "content": "s"}]
    long = [{"role": "user", "kind": "user", "content": "a long job"}, *(m for i in range(8) for m in step(i))]
    sent, window = context.fit(system, long, 100_000, count, context.Window())
    assert window.inner and count(sent) <= 100_000
    again, kept = context.fit(system, long, 100_000, count, context.Window.load(window.dump()))
    assert kept.inner == window.inner and again == sent  # the same turn: the cut stays, so the prompt's cache holds
    after = [*long, {"role": "assistant", "content": "done"}, {"role": "user", "kind": "user", "content": "next"}, *step(99)]
    sent, window = context.fit(system, after, 100_000, count, window)
    assert window.inner == 0 and len(sent[-1]["content"]) == 20_000  # the new turn's result whole


def test_a_deleted_chat_leaves_no_trace(tmp_path):
    s = Setup(tmp_path, ["hello"])
    s.say("my private words")
    other = s.store.create_chat(s.ws_row["id"])
    s.store.add_trace(other["id"], "t", {"how": "done"})
    assert len(s.store.traces()) == 2
    s.store.delete_chat(s.chat["id"])
    assert [t["chat"] for t in s.store.traces()] == [other["id"]]
    s.store.delete_workspace(s.ws_row["id"])
    assert s.store.traces() == []
