# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The API, with scripted models: chats, messages in and out, cards, tasks, files, and the safety checks."""

import time

import pytest
from fastapi.testclient import TestClient

from harness.api.app import Parts, create_app
from harness.model import ScriptedModel, call
from harness.rag.embed import HashEmbedder
from harness.store import Store


@pytest.fixture
def setup(tmp_path):
    models = {"main": ScriptedModel([]), "worker": ScriptedModel([])}

    def model_for(lane, cancel):
        models[lane].cancel = cancel
        return models[lane]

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
    assert listed[0]["path"] == "sales.csv" and listed[0]["by"] == "user"
    served = client.get(f"/api/workspaces/{ws['id']}/files/sales.csv")
    assert served.content == b"a,b\n1,2\n" and "sandbox" in served.headers["content-security-policy"]
    assert client.delete(f"/api/workspaces/{ws['id']}/files/sales.csv").status_code == 204
    assert client.get(f"/api/workspaces/{ws['id']}/files").json() == []


def test_a_task_shows_with_its_steps_and_can_be_canceled(setup):
    import threading
    client, parts, models, ws, chat = setup
    gate = threading.Event()
    models["main"].steps = [call("start_task", title="Long", brief="Do a long thing."), "Started.", "Stopped it."]
    models["worker"].steps = [lambda msgs: (gate.wait(10), call("read", path=""))[1], "never"]
    client.post(f"/api/chats/{chat['id']}/messages", json={"text": "do it"})
    wait(parts, chat["id"])
    tasks = client.get(f"/api/chats/{chat['id']}/tasks").json()
    assert tasks[0]["status"] == "working" and tasks[0]["steps"][0]["kind"] == "w-user"
    assert client.post(f"/api/tasks/{tasks[0]['id']}/level", json={"level": "max"}).json()["level"] == "max"
    assert client.post(f"/api/tasks/{tasks[0]['id']}/cancel").status_code == 202
    gate.set()
    end = time.time() + 10
    while client.get(f"/api/chats/{chat['id']}/tasks").json()[0]["status"] != "canceled":
        assert time.time() < end
        time.sleep(0.05)


def test_the_worker_messages_dont_show_as_main_messages(setup):
    client, parts, models, ws, chat = setup
    models["main"].steps = [call("start_task", title="T", brief="b"), "Started.", "Done: 42."]
    models["worker"].steps = [call("finish", answer="It is 42.", caveats=[])]
    client.post(f"/api/chats/{chat['id']}/messages", json={"text": "go"})
    end = time.time() + 10
    while parts.store.task(1) is None or parts.store.task(1)["status"] != "completed":
        assert time.time() < end
        time.sleep(0.05)
    wait(parts, chat["id"])
    kinds = [m["kind"] for m in client.get(f"/api/chats/{chat['id']}/messages").json()["messages"]]
    assert not any(k.startswith("w-") for k in kinds) and "event" in kinds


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
