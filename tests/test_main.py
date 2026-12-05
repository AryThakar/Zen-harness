# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Main, end to end with a scripted model: the ReAct loop, the human step (interrupt / resume), output validation,
restarts, stop, and task events in the inbox."""

import time

import pytest

from harness.agents.main import Main
from harness.model import Reply, ScriptedModel, call
from harness.rag.embed import HashEmbedder
from harness.rag.index import SearchIndex
from harness.store import Store
from harness.tools.core import ok
from harness.tools.workspace import Workspace


class Setup:
    def __init__(self, tmp_path, steps, tasks=None):
        self.tmp = tmp_path
        self.store = Store(tmp_path / "data")
        self.ws_row = self.store.create_workspace("Test")
        self.chat = self.store.create_chat(self.ws_row["id"])
        self.ws = Workspace(self.store.folder(self.ws_row["id"]) / "files-root")
        self.index = SearchIndex(self.store.folder(self.ws_row["id"]) / "index.db", HashEmbedder())
        self.model = ScriptedModel(steps)
        self.main = self.make(tasks)

    def make(self, tasks=None):
        def model_for(lane, cancel):
            self.model.cancel = cancel
            return self.model
        return Main(self.store, lambda chat: (self.ws, self.index), model_for, tasks=tasks,
                    checkpoints=self.tmp / "checkpoints.db")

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
    assert len(first["tools"]) == 13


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


def test_a_reply_placing_a_missing_file_is_checked_once(tmp_path):
    s = Setup(tmp_path, ["Here: ![Chart](charts/none.png)", "Sorry - no chart was made."])
    s.say("show the chart")
    check = [m for m in s.store.messages(s.chat["id"]) if m["kind"] == "check"][0]
    assert "charts/none.png" in check["content"] and s.reply() == "Sorry - no chart was made."


def test_invented_numbers_after_tool_use_are_checked(tmp_path):
    s = Setup(tmp_path, [call("read", path="sales.csv"), "Sales were 1,234, then 5,678 and 9,999.", "Sales were 120."])
    s.ws.put("sales.csv", b"month,sales\nJan,120\n")
    s.say("sales?")
    check = [m for m in s.store.messages(s.chat["id"]) if m["kind"] == "check"][0]
    assert "1,234" in check["content"] and s.reply() == "Sales were 120."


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


class FakeTasks:
    def __init__(self):
        self.started = []

    def start(self, chat_id, title, brief, level):
        self.started.append((title, brief, level))
        return ok({"task": 1, "status": "working", "note": "Task 1 started."})

    def message(self, chat_id, task_id, text):
        return ok({"sent": text})

    def cancel(self, chat_id, task_id):
        return ok({"status": "canceled"})

    def status_line(self, chat_id):
        return '<task_status>Task 1 "Forecast": working, step 3 of at most 80.</task_status>' if self.started else ""

    def locked(self, chat_id):
        return {"sales.csv"} if self.started else set()


def test_delegating_steering_and_a_task_event_starting_a_turn(tmp_path):
    tasks = FakeTasks()
    s = Setup(tmp_path, [call("start_task", title="Forecast", brief="Forecast sales.csv, 6 months, with a range."),
                         "Started it in the background.",
                         lambda msgs: "status seen" if "<task_status>" in msgs[-1]["content"] else "no status",
                         "Task 1 is done: sales grow 3.8% a month."], tasks=tasks)
    s.say("forecast my sales", level="high")
    assert tasks.started == [("Forecast", "Forecast sales.csv, 6 months, with a range.", "high")]
    s.say("how's it going?")
    assert s.reply() == "status seen"  # the status line rides on the user's newest message
    s.main.event(s.chat["id"], "<task_event>Task 1 completed. Result: sales grow 3.8% a month.</task_event>")
    assert s.main.idle(s.chat["id"], 10)
    assert s.kinds()[-2:] == ["event", "assistant"] and "3.8%" in s.reply()


def test_main_cant_write_what_the_task_holds(tmp_path):
    tasks = FakeTasks()
    tasks.started.append(("x", "y", "low"))
    s = Setup(tmp_path, [call("write", path="sales.csv", content="x"), "I'll leave it to the task."], tasks=tasks)
    s.ws.put("sales.csv", b"a\n1\n")
    s.say("overwrite sales.csv")
    tool = [m for m in s.store.messages(s.chat["id"]) if m["role"] == "tool"][0]
    assert "in use by the running task" in tool["content"] and s.ws.read_bytes("sales.csv") == b"a\n1\n"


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
