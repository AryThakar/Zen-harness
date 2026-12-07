# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The page's API (api/page.py): v1's /assistant contract on v2's agent - a chat replayed as the page draws it, a live
turn as v1's server events, questions and approvals answered from the message box, steering, and the items."""

import json
import threading

import pytest
from fastapi.testclient import TestClient

from harness.api.app import Parts, create_app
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
