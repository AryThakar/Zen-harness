# SPDX-License-Identifier: Apache-2.0
"""The app's one API (/assistant/...), with a scripted model: a message in and its reply, files, pins, the file panel's
routes, the console, the status, and the safety checks. (The page's own translations - a chat replayed, a live turn's
events, questions and approvals - are in test_page.py.)"""

import json

import pytest
from fastapi.testclient import TestClient

from harness.api.app import Parts, create_app
from harness.model import ScriptedModel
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
    ws = client.post("/assistant/workspaces", json={"name": "Mine"}).json()
    chat = client.post(f"/assistant/workspaces/{ws['id']}/chats").json()
    yield client, parts, models, ws, chat
    client.__exit__(None, None, None)


def events(client, path, body=None, until=("done", "error", "question", "stopped", "end")) -> list[tuple[str, dict]]:
    """A server-sent event stream, read to its end: (event, data) pairs."""
    out, name = [], None
    with client.stream("POST" if body is not None else "GET", path, json=body) as r:
        assert r.status_code == 200
        for line in r.iter_lines():
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: "):
                out.append((name, json.loads(line[6:])))
                if name in until:
                    break
    return out


def upload(client, ws, name, data, kind="text/plain"):
    return client.post(f"/assistant/workspaces/{ws['id']}/files", files={"file": (name, data, kind)})


def test_a_message_goes_in_and_the_reply_is_stored_and_traced(setup):
    client, parts, models, ws, chat = setup
    models["main"].steps = ["Hi! What can I do?"]
    said = events(client, f"/assistant/chats/{chat['id']}/messages", {"text": "hello", "level": "high"})
    assert said[-1] == ("done", {"answer": "Hi! What can I do?"})
    got = client.get(f"/assistant/chats/{chat['id']}/messages").json()
    rows = [(m["role"], m.get("text")) for m in got["messages"] if m["role"] in ("user", "assistant")]
    assert rows == [("user", "hello"), ("assistant", "Hi! What can I do?")]
    assert got["chat"]["level"] == "high" and got["chat"]["title"] == "hello" and got["running"] is False
    assert models["main"].requests[0]["level"].value == "high"
    assert client.get(f"/assistant/chats/{chat['id']}/traces").json()[0]["ended"] == "done"


def test_upload_list_serve_and_delete_a_file(setup):
    client, parts, models, ws, chat = setup
    up = upload(client, ws, "sales.csv", b"a,b\n1,2\n", "text/csv")
    assert up.status_code == 201 and up.json()["id"] == "sales.csv" and up.json()["by"] == "user"
    listed = client.get(f"/assistant/workspaces/{ws['id']}/items").json()
    assert [i["id"] for i in listed] == ["agent.md", "sales.csv"] and listed[0]["memory"]  # memory first
    served = client.get(f"/assistant/workspaces/{ws['id']}/items/sales.csv/file")
    assert served.content == b"a,b\n1,2\n" and "sandbox" in served.headers["content-security-policy"]
    assert client.delete(f"/assistant/workspaces/{ws['id']}/items/sales.csv").status_code == 204
    assert [i["id"] for i in client.get(f"/assistant/workspaces/{ws['id']}/items").json()] == ["agent.md"]
    assert client.delete(f"/assistant/workspaces/{ws['id']}/items/agent.md").status_code == 409  # Zen's memory stays


def test_requests_from_other_sites_and_other_hosts_are_refused(setup):
    client, parts, models, ws, chat = setup
    other = client.post(f"/assistant/chats/{chat['id']}/messages", json={"text": "x"},
                        headers={"origin": "https://evil.example"})
    assert other.status_code == 403
    rebound = client.get("/assistant/workspaces", headers={"host": "attacker.example"})
    assert rebound.status_code == 400


def test_a_wrong_zen_code_is_refused_plainly(setup):
    client, parts, models, ws, chat = setup
    out = client.post("/assistant/zen-code", json={"code": "not a code"})
    assert out.status_code == 400 and "Zen code" in out.json()["detail"]


def test_an_upload_returns_at_once_and_is_indexed_in_the_background(setup):
    from harness.rag.indexer import indexer_for
    client, parts, models, ws, chat = setup
    assert upload(client, ws, "notes.md", b"The kiwi harvest is in May.", "text/markdown").status_code == 201
    indexer = indexer_for(*parts.workspace(ws["id"]))
    assert indexer.wait(10)
    assert indexer.state["running"] is False and indexer.state["error"] is None
    assert parts.workspace(ws["id"])[1].count(("document",)) == 1


def test_the_status_asks_the_connected_model(tmp_path):
    class Hub:
        endpoint = object()

        def model_for(self, cancel):
            return ScriptedModel([], slot_tokens=168_448)

    parts = Parts(Store(tmp_path / "data"), lambda cancel: ScriptedModel([]), HashEmbedder, checkpoints=tmp_path / "c.db")
    with TestClient(create_app(parts, Hub())) as client:
        status = client.get("/assistant/status").json()
    assert status["ready"] is True and status["state"] == "ready" and status["model"] == "scripted"
    assert status["connected"] is True


def test_pins_are_set_from_the_page(setup):
    client, parts, models, ws, chat = setup
    upload(client, ws, "report.md", b"# Harvest\n\n41 tonnes.", "text/markdown")
    pins = f"/assistant/chats/{chat['id']}/pins"
    assert client.put(pins, json={"pins": ["Report.md"]}).json()["pins"] == [{"id": "report.md", "name": "report.md"}]
    assert client.get(f"/assistant/chats/{chat['id']}/messages").json()["chat"]["pins"] == ["report.md"]
    assert client.put(pins, json={"pins": ["missing.md"]}).status_code == 404
    assert client.put(pins, json={"pins": []}).json()["pins"] == []


def test_a_web_picture_is_shown_through_the_server_and_never_kept(setup, monkeypatch):
    from harness.tools import webpage
    client, parts, models, ws, chat = setup
    asked = []
    monkeypatch.setattr(webpage, "_fetch_image", lambda url, limit, http, resolve, allow_svg: (
        asked.append((url, allow_svg)), (b"GIF89a-picture", "image/gif"))[1])
    r = client.get("/assistant/web/image", params={"url": "https://upload.example.org/panda.gif"})
    assert r.status_code == 200 and r.content == b"GIF89a-picture" and r.headers["content-type"] == "image/gif"
    assert "sandbox" in r.headers["content-security-policy"] and asked == [("https://upload.example.org/panda.gif", False)]
    assert [i["id"] for i in client.get(f"/assistant/workspaces/{ws['id']}/items").json()] == ["agent.md"]  # not kept
    monkeypatch.setattr(webpage, "_fetch_image", lambda *a, **k: None)
    assert client.get("/assistant/web/image", params={"url": "http://127.0.0.1/x.png"}).status_code == 404


def test_the_routes_the_file_panel_uses(setup):
    client, parts, models, ws, chat = setup
    base, items = f"/assistant/workspaces/{ws['id']}", f"/assistant/workspaces/{ws['id']}/items"
    labels = client.get("/assistant/tools").json()
    assert labels["web_fetch"] == {"doing": "Reading a page", "done": "Read a page"} and len(labels) == 14
    assert client.patch(base, json={"name": "Cafe"}).json()["name"] == "Cafe"
    upload(client, ws, "notes.md", b"first", "text/markdown")
    assert client.put(f"{items}/notes.md/text", json={"text": "second"}).json()["bytes"] == 6
    versions = client.get(f"{items}/notes.md/versions").json()
    assert len(versions) == 1
    assert client.post(f"{items}/notes.md/restore", json={"version": versions[0]["version"]}).json()["versions"] == 2
    assert client.get(f"{items}/notes.md/file").content == b"first"
    upload(client, ws, "sales.csv", b"region,amount\nNorth,10\nSouth,20\n", "text/csv")
    grid = client.get(f"{items}/sales.csv/rows", params={"limit": 1}).json()
    assert grid == {"columns": ["region", "amount"], "rows": [["North", 10]], "total_rows": 2}
    assert client.get(f"{base}/find", params={"q": "sales"}).json()["files"][0]["path"] == "sales.csv"
    assert client.get(f"{items}/notes.md/preview").status_code == 404  # no page tried


def test_the_console_runs_a_program_the_user_types_into(setup):
    client, parts, models, ws, chat = setup
    base = f"/assistant/workspaces/{ws['id']}"
    upload(client, ws, "hello.py", b"name = input('Your name? ')\nprint('Hello,', name)\nopen('greeted.txt', 'w').write(name)\n",
           "text/x-python")
    session = client.post(f"{base}/items/hello.py/console").json()["session"]
    assert client.post(f"{base}/console/{session}/input", json={"line": "Ary"}).json() == {"ok": True}
    said = events(client, f"{base}/console/{session}")
    out = "".join(d["text"] for name, d in said if name == "out")
    assert "Your name? " in out and "Hello, Ary" in out
    name, end = said[-1]
    assert name == "end" and end["exit_code"] == 0 and [f["path"] for f in end["files"]] == ["greeted.txt"]
    w, _ = parts.workspace(ws["id"])
    assert "Hello, Ary" in w.entry("hello.py")["meta"]["console"]["session"]  # kept, so Zen can read it


def test_an_error_names_its_own_line_in_a_file_saved_on_windows(setup):
    """A file with Windows line ends ("\\r\\n") keeps its line numbers: Windows' text mode once wrote them "\\r\\r\\n",
    and an error on line 3 was shown on line 5 (and Ask Zen to fix sent that line)."""
    client, parts, models, ws, chat = setup
    base = f"/assistant/workspaces/{ws['id']}"
    upload(client, ws, "bill.py", b"bill = ['420', '310']\r\n\r\ntotal = sum(bill)\r\nprint(total)\r\n", "text/x-python")
    session = client.post(f"{base}/items/bill.py/console").json()["session"]
    err = "".join(d["text"] for name, d in events(client, f"{base}/console/{session}") if name == "err")
    assert 'File "bill.py", line 3' in err and "total = sum(bill)" in err and "TypeError" in err


def test_a_page_that_reloads_finds_the_programs_still_running(setup):
    client, parts, models, ws, chat = setup
    base = f"/assistant/workspaces/{ws['id']}"
    upload(client, ws, "wait.py", b"input('Go? ')\n", "text/x-python")
    session = client.post(f"{base}/items/wait.py/console").json()["session"]
    running = client.get(f"{base}/consoles").json()
    assert [(r["session"], r["path"]) for r in running] == [(session, "wait.py")] and running[0]["seconds"] >= 0
    client.post(f"{base}/console/{session}/stop")
    events(client, f"{base}/console/{session}")  # to its end
    assert client.get(f"{base}/consoles").json() == []


def test_the_weather_shows_where_the_answer_places_it():
    """The weather card is the step's (its readings) and shows in the answer only where it places ![..](weather) - no
    longer a card of its own between the words (the design agreed 2026-12-05)."""
    from harness.api.page import artifacts
    result = {"status": "ok", "place": "Pune, Maharashtra, India", "current": {"temperature_c": 23}, "show": "![..](weather)",
              "summary": "Pune, 23°C"}
    assert artifacts({"name": "weather", "id": "call-1", "input": {}}, result) == [
        {"type": "weather", "place": "Pune, Maharashtra, India", "current": {"temperature_c": 23}, "step": "call-1"}]


def test_the_api_is_documented_and_only_one():
    from harness.api.app import create_app as make
    paths = make().openapi()["paths"]
    assert all(p.startswith("/assistant/") or p == "/health" for p in paths) and len(paths) > 30


def test_a_pictures_key_saved_in_model_settings_is_used_at_once_and_never_shown(setup, tmp_path, monkeypatch):
    import dataclasses

    from harness import config
    from harness.api import page
    from harness.tools import image_gen
    client = setup[0]
    file = tmp_path / "settings.env"
    file.write_text("KAGGLE_URL=https://x.example\n\n# Pictures: a free key\n# POLLINATIONS_KEY=\n", encoding="utf-8")
    moved = dataclasses.replace(config.settings, model_settings=str(file))
    monkeypatch.setattr(config, "settings", moved)
    monkeypatch.setattr(page, "settings", moved)
    for name in ("POLLINATIONS_KEY", "POLLINATIONS_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    assert client.get("/assistant/status").json()["pictures"] is False
    assert client.put("/assistant/pictures-key", json={"key": "sk_test_123456"}).json() == {"pictures": True}
    lines = file.read_text(encoding="utf-8").splitlines()
    assert lines[-1] == "POLLINATIONS_KEY=sk_test_123456" and lines[-2] == "# Pictures: a free key"  # under its note
    assert image_gen.pictures_key() == "sk_test_123456"  # no restart
    said = client.get("/assistant/status").json()
    assert said["pictures"] is True and "sk_test" not in json.dumps(said)
    assert client.put("/assistant/pictures-key", json={"key": "no good"}).status_code == 400
    assert client.put("/assistant/pictures-key", json={"key": ""}).json() == {"pictures": False}  # taken out
    assert "POLLINATIONS_KEY=" not in file.read_text(encoding="utf-8").replace("# POLLINATIONS_KEY=", "")
