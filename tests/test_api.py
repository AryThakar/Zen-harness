# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The API, with a scripted model: chats, messages in and out, cards, files, and the safety checks."""

import time

import pytest
from fastapi.testclient import TestClient

from harness.api.app import Parts, create_app
from harness.model import ScriptedModel, call
from harness.rag.embed import HashEmbedder
from harness.store import Store


@pytest.fixture
def setup(tmp_path):
    models = {"main": ScriptedModel([])}

    def model_for(cancel):
        models["main"].cancel = cancel
        return models["main"]

    parts = Parts(Store(tmp_path / "data"), model_for, HashEmbedder, checkpoints=tmp_path / "cp.db")
    client = TestClient(create_app(parts))
    client.__enter__()
    ws = client.post("/api/workspaces", json={"name": "Mine"}).json()
    chat = client.post(f"/api/workspaces/{ws['id']}/chats").json()
    yield client, parts, models, ws, chat
    client.__exit__(None, None, None)


def wait(parts, chat_id):
    assert parts.main.idle(chat_id, 20)


def test_a_message_goes_in_and_the_reply_is_stored(setup):
    client, parts, models, ws, chat = setup
    models["main"].steps = ["Hi! What can I do?"]
    assert client.post(f"/api/chats/{chat['id']}/messages", json={"text": "hello", "level": "high"}).status_code == 202
    wait(parts, chat["id"])
    got = client.get(f"/api/chats/{chat['id']}/messages").json()
    assert [m["kind"] for m in got["messages"]] == ["user", "assistant"] and got["chat"]["level"] == "high"
    assert got["messages"][1]["content"] == "Hi! What can I do?" and got["chat"]["title"] == "hello"
    assert models["main"].requests[0]["level"].value == "high"
    assert client.get(f"/api/chats/{chat['id']}/traces").json()[0]["body"]["how"] == "done"


def test_a_question_card_is_answered_through_the_api(setup):
    client, parts, models, ws, chat = setup
    models["main"].steps = [call("ask_user", question="Which?", options=["a", "b"]), "You picked a."]
    client.post(f"/api/chats/{chat['id']}/messages", json={"text": "choose"})
    end = time.time() + 10
    while not [e for e in parts.bus.of(chat["id"], "card") if e.get("state") == "waiting"]:
        assert time.time() < end
        time.sleep(0.02)
    cards = [m for m in client.get(f"/api/chats/{chat['id']}/messages").json()["messages"] if m["kind"] == "card"]
    assert cards[0]["card"]["options"] == ["a", "b"]
    client.post(f"/api/chats/{chat['id']}/answer", json={"choice": "a"})
    wait(parts, chat["id"])
    assert client.get(f"/api/chats/{chat['id']}/messages").json()["messages"][-1]["content"] == "You picked a."


def test_upload_list_serve_and_delete_a_file(setup):
    client, parts, models, ws, chat = setup
    up = client.post(f"/api/workspaces/{ws['id']}/files", files={"file": ("sales.csv", b"a,b\n1,2\n", "text/csv")})
    assert up.status_code == 201 and up.json()["path"] == "sales.csv"
    listed = client.get(f"/api/workspaces/{ws['id']}/files").json()
    assert "agent.md" in [f["path"] for f in listed]  # the project's memory, made when it opened
    listed = [f for f in listed if f["path"] != "agent.md"]
    assert listed[0]["path"] == "sales.csv" and listed[0]["by"] == "user"
    served = client.get(f"/api/workspaces/{ws['id']}/files/sales.csv")
    assert served.content == b"a,b\n1,2\n" and "sandbox" in served.headers["content-security-policy"]
    assert client.delete(f"/api/workspaces/{ws['id']}/files/sales.csv").status_code == 204
    assert [f["path"] for f in client.get(f"/api/workspaces/{ws['id']}/files").json()] == ["agent.md"]


def test_requests_from_other_sites_and_other_hosts_are_refused(setup):
    client, parts, models, ws, chat = setup
    other = client.post(f"/api/chats/{chat['id']}/messages", json={"text": "x"}, headers={"origin": "https://evil.example"})
    assert other.status_code == 403
    rebound = client.get("/api/workspaces", headers={"host": "attacker.example"})
    assert rebound.status_code == 400


def test_a_wrong_zen_code_is_refused_plainly(setup):
    client, parts, models, ws, chat = setup
    out = client.post("/api/zen-code", json={"code": "not a code"})
    assert out.status_code == 400 and "Zen code" in out.json()["detail"]


def test_an_upload_returns_at_once_and_the_index_shows_its_progress(setup):
    from harness.rag.indexer import indexer_for
    client, parts, models, ws, chat = setup
    up = client.post(f"/api/workspaces/{ws['id']}/files", files={"file": ("notes.md", b"The kiwi harvest is in May.",
                                                                          "text/markdown")})
    assert up.status_code == 201
    assert indexer_for(*parts.workspace(ws["id"])).wait(10)
    state = client.get(f"/api/workspaces/{ws['id']}/index").json()
    assert state["running"] is False and state["passages"]["document"] == 1 and state["error"] is None


def test_the_status_asks_the_connected_model(tmp_path):
    class Hub:
        endpoint = object()

        def model_for(self, cancel):
            return ScriptedModel([], slot_tokens=168_448)

    parts = Parts(Store(tmp_path / "data"), lambda cancel: ScriptedModel([]), HashEmbedder, checkpoints=tmp_path / "c.db")
    with TestClient(create_app(parts, Hub())) as client:
        status = client.get("/api/status").json()
    assert status["slot_tokens"] == 168_448 and [lvl["value"] for lvl in status["levels"]] == ["low", "high", "max"]


def test_pins_are_set_from_the_page(setup):
    client, parts, models, ws, chat = setup
    client.post(f"/api/workspaces/{ws['id']}/files", files={"file": ("report.md", b"# Harvest\n\n41 tonnes.", "text/markdown")})
    assert client.put(f"/api/chats/{chat['id']}/pins", json={"pins": ["Report.md"]}).json()["pins"] == ["report.md"]
    assert client.get(f"/api/chats/{chat['id']}/messages").json()["chat"]["pins"] == ["report.md"]
    assert client.put(f"/api/chats/{chat['id']}/pins", json={"pins": ["missing.md"]}).status_code == 404
    assert client.put(f"/api/chats/{chat['id']}/pins", json={"pins": []}).json()["pins"] == []


def test_a_web_picture_is_shown_through_the_server_and_never_kept(setup, monkeypatch):
    from harness.tools import webpage
    client, parts, models, ws, chat = setup
    asked = []
    monkeypatch.setattr(webpage, "_fetch_image", lambda url, limit, http, resolve, allow_svg: (
        asked.append((url, allow_svg)), (b"GIF89a-picture", "image/gif"))[1])
    r = client.get("/api/web/image", params={"url": "https://upload.example.org/panda.gif"})
    assert r.status_code == 200 and r.content == b"GIF89a-picture" and r.headers["content-type"] == "image/gif"
    assert "sandbox" in r.headers["content-security-policy"] and asked == [("https://upload.example.org/panda.gif", False)]
    assert [f["path"] for f in client.get(f"/api/workspaces/{ws['id']}/files").json()] == ["agent.md"]  # shown, not kept
    monkeypatch.setattr(webpage, "_fetch_image", lambda *a, **k: None)
    assert client.get("/api/web/image", params={"url": "http://127.0.0.1/x.png"}).status_code == 404


def test_the_routes_the_file_panel_uses(setup):
    client, parts, models, ws, chat = setup
    base = f"/api/workspaces/{ws['id']}"
    labels = client.get("/api/tools").json()
    assert labels["web_fetch"] == {"doing": "Reading a page", "done": "Read a page"} and len(labels) == 14
    assert client.patch(base, json={"name": "Cafe"}).json()["name"] == "Cafe"
    client.post(f"{base}/files", files={"file": ("notes.md", b"first", "text/markdown")})
    assert client.put(f"{base}/text/notes.md", json={"text": "second"}).json()["bytes"] == 6
    versions = client.get(f"{base}/versions/notes.md").json()
    assert len(versions) == 1
    assert client.post(f"{base}/restore/notes.md", json={"version": versions[0]["version"]}).json()["versions"] == 2
    assert client.get(f"{base}/files/notes.md").content == b"first"
    client.post(f"{base}/files", files={"file": ("sales.csv", b"region,amount\nNorth,10\nSouth,20\n", "text/csv")})
    grid = client.get(f"{base}/rows/sales.csv", params={"limit": 1}).json()
    assert grid == {"columns": ["region", "amount"], "rows": [["North", 10]], "total_rows": 2}
    assert [f["path"] for f in client.get(f"{base}/find", params={"q": "sales"}).json()["files"]][0] == "sales.csv"
    assert client.get(f"{base}/preview/notes.md").status_code == 404  # no page tried


def test_the_console_runs_a_program_the_user_types_into(setup):
    import json as _json
    client, parts, models, ws, chat = setup
    base = f"/api/workspaces/{ws['id']}"
    program = b"name = input('Your name? ')\nprint('Hello,', name)\nopen('greeted.txt', 'w').write(name)\n"
    client.post(f"{base}/files", files={"file": ("hello.py", program, "text/x-python")})
    session = client.post(f"{base}/console", json={"path": "hello.py"}).json()["session"]
    assert client.post(f"{base}/console/{session}/input", json={"line": "Ary"}).json() == {"typed": True}
    events = []
    with client.stream("GET", f"{base}/console/{session}") as r:
        for line in r.iter_lines():
            if line.startswith("data: "):
                events.append(_json.loads(line[6:]))
                if events[-1]["type"] == "end":
                    break
    out = "".join(e["text"] for e in events if e["type"] == "out")
    assert "Your name? " in out and "Hello, Ary" in out and events[-1]["exit_code"] == 0
    assert events[-1]["files"] == ["greeted.txt"]
    w, _ = parts.workspace(ws["id"])
    assert "Hello, Ary" in w.entry("hello.py")["meta"]["console"]["session"]  # kept, so Zen can read it
