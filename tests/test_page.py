# SPDX-License-Identifier: Apache-2.0
"""The page's API (api/page.py): v1's /assistant contract on v2's agent - a chat replayed as the page draws it, a live
turn as v1's server events, questions and approvals answered from the message box, steering, and the items."""

import json
import re
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from harness.api.app import Parts, create_app
from harness.api.page import MAX_MESSAGE
from harness.model import ScriptedModel, call
from harness.rag.embed import HashEmbedder
from harness.store import Store


@pytest.fixture
def setup(tmp_path):
    model = ScriptedModel([])

    def model_for(cancel):
        model.cancel = cancel
        return model

    parts = Parts(Store(tmp_path / "data"), model_for, HashEmbedder, checkpoints=tmp_path / "cp.db")
    client = TestClient(create_app(parts))
    client.__enter__()
    ws = client.post("/assistant/workspaces", json={"name": "Cafe"}).json()
    chat = client.post(f"/assistant/workspaces/{ws['id']}/chats").json()
    yield client, parts, model, ws, chat
    client.__exit__(None, None, None)


def events(client, method, path, body=None) -> list[tuple[str, dict]]:
    out, name = [], None
    with client.stream(method, path, json=body) as r:
        assert r.status_code == 200
        for line in r.iter_lines():
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: "):
                out.append((name, json.loads(line[6:])))
    return out


def test_a_project_was_last_used_when_its_newest_chat_changed(setup):
    client, parts, model, ws, chat = setup
    other = client.post("/assistant/workspaces", json={"name": "Other"}).json()
    parts.store._run("UPDATE workspaces SET updated = '2026-01-01T00:00:00'")  # both made long ago
    parts.store._run("UPDATE chats SET updated = '2026-03-01T00:00:00' WHERE id = ?", (chat["id"],))
    listed = client.get("/assistant/workspaces").json()
    assert [w["name"] for w in listed] == ["Cafe", "Other"]  # chatted in, so first
    assert [w["updated_at"] for w in listed] == ["2026-03-01T00:00:00", "2026-01-01T00:00:00"]
    assert listed[1]["id"] == other["id"] and listed[1]["chats"] == 0


def test_a_turn_streams_as_v1_events_with_its_steps_and_their_evidence(setup):
    client, parts, model, ws, chat = setup
    model.steps = [call("run_python", code="print(6 * 7)"), "It is 42."]
    got = events(client, "POST", f"/assistant/chats/{chat['id']}/messages", {"text": "6 times 7?", "level": "high"})
    names = [n for n, _ in got]
    assert names.index("tool_start") < names.index("tool_end") and names[-1] == "done" and "stats" in names
    start = got[names.index("tool_start")][1]
    assert start["name"] == "run_python" and start["input"] == {"code": "print(6 * 7)"}
    evidence = [d["artifact"] for n, d in got if n == "artifact"][0]
    assert evidence["type"] == "code" and evidence["step"] == start["id"] and "42" in evidence["output"]
    assert got[-1][1]["answer"] == "It is 42." and model.requests[0]["level"].value == "high"


def test_a_chat_replays_in_the_pages_rows(setup):
    client, parts, model, ws, chat = setup
    model.steps = [call("run_python", code="print(1)"), "Done."]
    events(client, "POST", f"/assistant/chats/{chat['id']}/messages", {"text": "go"})
    shown = client.get(f"/assistant/chats/{chat['id']}/messages").json()
    roles = [m["role"] for m in shown["messages"]]
    assert roles == ["user", "assistant", "tool", "artifact", "assistant", "trace"]
    user, step = shown["messages"][0], shown["messages"][1]
    assert user["text"] == "go" and step["tools"][0]["name"] == "run_python"  # the words typed, not the stamp
    assert shown["messages"][-1]["trace"]["ended"] == "done" and shown["running"] is False
    listed = client.get(f"/assistant/workspaces/{ws['id']}/chats").json()[0]
    assert listed["running"] is False and listed["pending"] is None and "updated_at" in listed


def test_a_question_waits_in_the_message_box_and_the_answer_streams_the_rest(setup):
    client, parts, model, ws, chat = setup
    model.steps = [call("ask_user", question="Day first or month first?", options=["day", "month"]),
                   lambda msgs: "You said " + json.loads([m for m in msgs if m["role"] == "tool"][-1]["content"])["answer"]]
    first = events(client, "POST", f"/assistant/chats/{chat['id']}/messages", {"text": "count April orders"})
    assert first[-1][0] == "question" and first[-1][1]["options"] == ["day", "month"]
    pending = client.get(f"/assistant/workspaces/{ws['id']}/chats").json()[0]["pending"]
    assert pending["question"] == "Day first or month first?"
    rest = events(client, "POST", f"/assistant/chats/{chat['id']}/answer", {"answer": "day"})
    assert rest[-1] == ("done", {"answer": "You said day"})


def test_an_approval_is_allowed_from_the_message_box(setup):
    client, parts, model, ws, chat = setup
    w, _ = parts.workspace(ws["id"])
    w.put("old.txt", b"x")
    model.steps = [call("delete", path="old.txt"), "Deleted it."]
    first = events(client, "POST", f"/assistant/chats/{chat['id']}/messages", {"text": "delete old.txt"})
    card = first[-1][1]
    assert first[-1][0] == "question" and card["options"] == ["Allow", "Don't allow"]
    assert card["approval"] == {"action": "delete_files", "named": ["old.txt"]}
    rest = events(client, "POST", f"/assistant/chats/{chat['id']}/answer", {"answer": "Allow"})
    assert rest[-1][0] == "done" and not w.exists("old.txt")
    shown = client.get(f"/assistant/chats/{chat['id']}/messages").json()["messages"]
    assert any(m["role"] == "tool" and m["summary"] == '{"allowed": true}' for m in shown)


def test_words_sent_while_a_turn_works_join_it_and_show_there(setup):
    client, parts, model, ws, chat = setup
    entered, gate = threading.Event(), threading.Event()

    def first(msgs):
        entered.set()
        gate.wait(5)
        return call("read", path="")
    model.steps = [first, "Split by region, as you asked."]
    got = []
    runner = threading.Thread(target=lambda: got.extend(
        events(client, "POST", f"/assistant/chats/{chat['id']}/messages", {"text": "analyse"})))
    runner.start()
    assert entered.wait(5)
    assert client.post(f"/assistant/chats/{chat['id']}/steer", json={"text": "also by region"}).status_code == 202
    gate.set()
    runner.join(10)
    assert ("steer", {"text": "also by region"}) in got and got[-1][0] == "done"
    shown = client.get(f"/assistant/chats/{chat['id']}/messages").json()["messages"]
    assert [m["text"] for m in shown if m["role"] == "steer"] == ["also by region"]


def test_one_waiting_message_and_taking_it_back(setup):
    client, parts, model, ws, chat = setup
    entered, gate = threading.Event(), threading.Event()

    def first(msgs):
        entered.set()
        gate.wait(5)
        return call("read", path="")
    model.steps = [first, "Done."]
    got = []
    runner = threading.Thread(target=lambda: got.extend(
        events(client, "POST", f"/assistant/chats/{chat['id']}/messages", {"text": "analyse"})))
    runner.start()
    assert entered.wait(5)
    base = f"/assistant/chats/{chat['id']}"
    assert client.post(f"{base}/steer", json={"text": "also by region"}).status_code == 202
    assert client.post(f"{base}/steer", json={"text": "and by month"}).status_code == 409  # one at a time
    listed = client.get(f"/assistant/workspaces/{ws['id']}/chats").json()
    assert next(c for c in listed if c["id"] == chat["id"])["queued"] == ["also by region"]  # a reload shows it
    assert client.delete(f"{base}/steer").json() == {"removed": ["also by region"]}
    gate.set()
    runner.join(10)
    assert got[-1][0] == "done" and not any(name == "steer" for name, _ in got)


def test_a_moved_file_keeps_its_old_name_and_a_version_can_be_read(setup):
    client, parts, model, ws, chat = setup
    w, _ = parts.workspace(ws["id"])
    w.put("game.py", b"print(1)\n")
    w.put("game.py", b"print(2)\n")
    w.move("game.py", "games/runner.py")
    base = f"/assistant/workspaces/{ws['id']}/items"
    listed = {i["id"]: i for i in client.get(base).json()}
    assert listed["games/runner.py"]["was"] == ["game.py"]
    version = client.get(f"{base}/games%2Frunner.py/versions").json()[0]["version"]
    got = client.get(f"{base}/games%2Frunner.py/versions/{version}")
    assert got.status_code == 200 and got.content == b"print(1)\n"
    assert client.get(f"{base}/games%2Frunner.py/versions/nope").status_code == 404


def test_a_step_that_changed_files_says_which():
    from harness.api.page import Turn
    turn = Turn(None, "c")
    turn.started = True
    turn.translate({"type": "tool", "id": "1", "name": "write", "input": {"path": "a.py"}, "status": "running"})
    said, _ = turn.translate({"type": "tool", "id": "1", "name": "write", "status": "ok", "files": ["a.py"]})
    assert said[0][0] == "tool_end" and said[0][1]["files"] == ["a.py"]


def test_the_live_status_events():
    from harness.api.page import Turn
    turn = Turn(None, "c")
    turn.started = True
    start = json.dumps({"path": "games/dino.py", "content": "import random\nimport time\n"})[:60]
    said, _ = turn.translate({"type": "call", "name": "write", "chars": 900, "start": start, "lines": 31})
    assert said[0][0] == "writing" and json.loads(said[0][1]["text"]) == {
        "chars": 900, "name": "write", "lines": 31, "file": "games/dino.py", "field": "content"}
    assert turn.translate({"type": "thinking", "text": "The user wants"})[0] == [("thought", {"text": "The user wants"})]
    assert turn.translate({"type": "progress", "done": 500, "total": 900, "cached": 0})[0] == []  # read in a blink
    assert turn.translate({"type": "progress", "done": 6000, "total": 12000, "cached": 2000})[0] == [
        ("reading", {"done": 4000, "total": 10000})]


def test_items_by_path_and_their_routes(setup):
    client, parts, model, ws, chat = setup
    base = f"/assistant/workspaces/{ws['id']}"
    up = client.post(f"{base}/files", files={"file": ("sales.csv", b"region,amount\nNorth,10\n", "text/csv")}).json()
    assert up["id"] == "sales.csv" and up["kind"] == "table"
    w, _ = parts.workspace(ws["id"])
    w.put("charts/monthly.chart.json", json.dumps({"chart": "line", "title": "Monthly", "x": ["Jan", "Feb"],
                                                   "y": [1, 2]}).encode())
    ids = [i["id"] for i in client.get(f"{base}/items").json()]
    assert "charts/monthly.chart.json" in ids
    assert client.get(f"{base}/items/charts%2Fmonthly.chart.json/file").json()["title"] == "Monthly"
    csv = client.get(f"{base}/items/charts/monthly.chart.json/csv").text
    assert "Jan" in csv and "Feb" in csv
    assert client.get(f"{base}/items/sales.csv/rows").json()["rows"] == [["North", 10]]
    assert client.put(f"/assistant/chats/{chat['id']}/pins", json={"pins": ["Sales.csv"]}).json()["pins"] == [
        {"id": "sales.csv", "name": "sales.csv"}]
    assert client.delete(f"{base}/items/sales.csv").status_code == 204 and not w.exists("sales.csv")


def test_a_chart_downloads_as_a_picture_and_as_its_numbers(setup):
    client, parts, model, ws, chat = setup
    w, _ = parts.workspace(ws["id"])
    w.put("charts/sales.chart.json", json.dumps({"chart": "bar", "title": "Sales", "x": ["North", "South"],
                                                 "y": [10, 20], "y_label": "sales"}).encode())
    base = f"/assistant/workspaces/{ws['id']}/items/charts/sales.chart.json"
    png = client.get(f"{base}/png")
    assert png.status_code == 200 and png.content[:4] == b"\x89PNG"
    rows = client.get(f"{base}/csv").text.lstrip("\ufeff").splitlines()
    assert rows[1].startswith("North") and rows[2].startswith("South")


# ---------------------------------------------------------------- the review of 2026-12-22
def test_a_text_is_shown_and_saved_in_its_own_encoding(setup):
    client, parts, model, ws, chat = setup
    base = f"/assistant/workspaces/{ws['id']}/items/cafe.csv"
    files, _ = parts.workspace(ws["id"])
    files.put("cafe.csv", "city,price\r\nCaf\u00e9,5\r\n".encode("cp1252"), by="user", strict=False)
    shown = client.get(f"{base}/file?text=1")
    assert shown.text == "city,price\nCaf\u00e9,5\n" and "utf-8" in shown.headers["content-type"]
    assert client.get(f"{base}/file").content == "city,price\r\nCaf\u00e9,5\r\n".encode("cp1252")  # the download: as it is
    assert client.get(f"{base}/rows").json()["rows"] == [["Caf\u00e9", 5]]
    assert client.put(f"{base}/text", json={"text": shown.text + "Bar,7\n"}).status_code == 200
    assert files.read_bytes("cafe.csv") == "city,price\r\nCaf\u00e9,5\r\nBar,7\r\n".encode("cp1252")
    before = client.get(f"{base}/versions").json()[0]["version"]
    assert client.get(f"{base}/versions/{before}?text=1").text == "city,price\nCaf\u00e9,5\n"


def test_a_long_text_can_be_sent_and_the_page_knows_the_limit(setup):
    client, parts, model, ws, chat = setup
    model.steps = ["Read."]
    pasted = "Summarise this. " + "A line of a long article. " * 2000
    got = events(client, "POST", f"/assistant/chats/{chat['id']}/messages", {"text": pasted})
    assert got[-1] == ("done", {"answer": "Read."}) and pasted.strip() in model.requests[0]["messages"][-1]["content"]
    page = (Path(__file__).parents[1] / "web/js/app.js").read_text("utf-8")
    assert int(re.search(r"const MAX_MESSAGE = (\d+);", page)[1]) == MAX_MESSAGE
    assert client.post(f"/assistant/chats/{chat['id']}/messages", json={"text": "x" * (MAX_MESSAGE + 1)}).status_code == 422


def test_a_moved_file_keeps_its_pin_and_its_place_on_an_old_message(setup):
    client, parts, model, ws, chat = setup
    files, _ = parts.workspace(ws["id"])
    files.put("budget.csv", b"a,b\n1,2\n", by="user")
    assert client.put(f"/assistant/chats/{chat['id']}/pins", json={"pins": ["budget.csv"]}).status_code == 200
    model.steps = ["Seen."]
    events(client, "POST", f"/assistant/chats/{chat['id']}/messages", {"text": "look", "files": ["budget.csv"]})
    files.move("budget.csv", "2025/budget.csv")
    listed = client.get(f"/assistant/workspaces/{ws['id']}/chats").json()
    assert listed[0]["pins"] == ["2025/budget.csv"]
    replay = client.get(f"/assistant/chats/{chat['id']}/messages").json()["messages"]
    assert [f["id"] for f in replay[0]["files"]] == ["2025/budget.csv"]
    assert client.put(f"/assistant/chats/{chat['id']}/pins", json={"pins": []}).json() == {"pins": []}  # unpinned by it too


def test_the_end_of_a_stopped_turn_is_not_part_of_the_next_reply():
    from harness.api.page import Turn
    turn = Turn(None, "c")
    assert turn.translate({"type": "tool", "id": "1", "name": "run_python", "status": "stopped"}) == ([], False)
    assert turn.translate({"type": "turn", "state": "stopped"}) == ([], False)
    assert turn.translate({"type": "error", "message": "no room"}) == ([("error", {"message": "no room"})], True)
    turn.translate({"type": "turn", "state": "running"})
    assert turn.translate({"type": "text", "text": "Hi"}) == ([("text", {"text": "Hi"})], False)


def test_a_chart_file_is_served_as_the_page_can_read_it(setup):
    client, parts, model, ws, chat = setup
    files, _ = parts.workspace(ws["id"])
    files.put("charts/a.chart.json", b'{"chart": "line", "title": "t", "x": [1, 2], "y": [NaN, "5"]}')
    got = client.get(f"/assistant/workspaces/{ws['id']}/items/charts/a.chart.json/file")
    assert json.loads(got.text, parse_constant=lambda c: pytest.fail(c))["y"] == [None, 5]
    files.put("charts/b.chart.json", b"[1, 2]")
    assert client.get(f"/assistant/workspaces/{ws['id']}/items/charts/b.chart.json/file").text == "[1, 2]"


def test_a_project_asked_for_twice_at_once_is_opened_once(setup):
    client, parts, model, ws, chat = setup
    for _ in range(10):
        fresh = parts.store.create_workspace("T")["id"]
        got, go = [], threading.Barrier(4)

        def ask():
            go.wait()
            got.append(parts.workspace(fresh)[0])
        threads = [threading.Thread(target=ask) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(got) == 4 and len({id(w) for w in got}) == 1


def test_a_file_that_cannot_be_changed_now_is_said_by_the_page(setup, monkeypatch):
    client, parts, model, ws, chat = setup
    files, _ = parts.workspace(ws["id"])
    files.put("plan.txt", b"one", by="user")

    def held(*a, **k):
        raise PermissionError(13, "Access is denied", str(files.files / "plan.txt"))
    monkeypatch.setattr("harness.tools.workspace.os.chmod", held)
    gone = client.delete(f"/assistant/workspaces/{ws['id']}/items/plan.txt")
    assert gone.status_code == 409 and "open in another program" in gone.json()["detail"] and files.exists("plan.txt")


def test_the_console_ends_a_program_that_prints_without_end(setup, monkeypatch):
    from harness.tools import console
    monkeypatch.setattr(console, "MAX_PRINTED", 200_000)
    _, parts, _, ws, _ = setup
    files, _ = parts.workspace(ws["id"])
    files.put("loop.py", b"while True: print('x' * 1000)")
    session = console.start(files, "loop.py")
    end = [e for e in session.follow(wait=30) if e][-1]
    assert end["type"] == "end" and end["stopped"].startswith("stopped after printing")
    assert sum(len(e["text"]) for e in session.events if e["type"] == "out") <= 200_000
