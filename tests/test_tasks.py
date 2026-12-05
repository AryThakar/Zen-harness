# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The task protocol, end to end: main and the worker on scripted models, running at the same time."""

import threading
import time

import pytest

from harness.agents.main import Main
from harness.agents.tasks import TaskManager
from harness.model import ScriptedModel, call
from harness.rag.embed import HashEmbedder
from harness.rag.index import SearchIndex
from harness.store import Store
from harness.tools.workspace import Workspace


class App:
    def __init__(self, tmp_path, main_steps, worker_steps, store=None):
        self.tmp = tmp_path
        self.store = store or Store(tmp_path / "data")
        if store is None:
            row = self.store.create_workspace("T")
            self.chat = self.store.create_chat(row["id"])
        self.ws = Workspace(tmp_path / "ws")
        self.index = SearchIndex(tmp_path / "index.db", HashEmbedder())
        self.models = {"main": ScriptedModel(main_steps), "worker": ScriptedModel(worker_steps)}

        def model_for(lane, cancel):
            self.models[lane].cancel = cancel
            return self.models[lane]

        opener = lambda chat: (self.ws, self.index)  # noqa: E731
        self.main = Main(self.store, opener, model_for, checkpoints=tmp_path / "cp.db")
        self.tasks = TaskManager(self.store, opener, model_for, self.main.bus, self.main.saver)
        self.main.tasks, self.tasks.main = self.tasks, self.main

    def say(self, text, wait=True):
        self.main.send(self.chat["id"], text, "high")
        if wait:
            assert self.main.idle(self.chat["id"], 20)

    def task(self, n=1):
        return self.store.task(n) or {"status": None, "step": -1}  # not created yet

    def until(self, check, timeout=20):
        end = time.time() + timeout
        while time.time() < end:
            if check():
                return True
            time.sleep(0.02)
        raise AssertionError("timed out")

    def replies(self):
        return [m["content"] for m in self.store.messages(self.chat["id"]) if m["kind"] == "assistant"]  # main's only

    def statuses(self):
        return [e["task"]["status"] for e in self.main.bus.of(self.chat["id"], "task")]


def test_delegate_work_finish_and_main_reports_it(tmp_path):
    app = App(tmp_path,
              [call("start_task", title="Sales", brief="Total of sales.csv."), "Started task 1.",
               lambda msgs: "Task 1 says the total is 15." if "completed" in msgs[-1]["content"] else "??"],
              [call("read", path="sales.csv"), call("run_python", code="print(10 + 5)"),
               call("finish", answer="The total is 15.", caveats=["two rows only"], files=[], sources=["sales.csv"])])
    app.ws.put("sales.csv", b"amount\n10\n5\n")
    app.say("total of my sales, please")
    app.until(lambda: app.task()["status"] == "completed")
    app.until(lambda: len(app.replies()) == 3)
    assert app.replies()[-1] == "Task 1 says the total is 15."
    task = app.task()
    assert task["result"]["answer"] == "The total is 15." and "sales.csv" in task["files_held"] and task["step"] == 3
    assert app.statuses()[0] == "working" and app.statuses()[-1] == "completed"
    assert any(t["lane"] == "worker" and t["body"]["how"] == "completed" for t in app.store.traces(app.chat["id"]))
    worker_first = app.models["worker"].requests[0]["messages"]
    assert "Total of sales.csv." in worker_first[-1]["content"]  # the brief, not main's conversation
    assert all("total of my sales" not in str(m.get("content")) for m in worker_first)  # context isolation


def test_the_worker_asks_main_asks_the_user_and_the_answer_resumes_it(tmp_path):
    app = App(tmp_path,
              [call("start_task", title="April", brief="Orders in April from orders.csv."), "Started.",
               lambda msgs: call("ask_user", question="Day first or month first?", options=["day", "month"])
               if "needs an answer" in msgs[-1]["content"] else "??",
               call("message_task", task_id=1, message="day first"), "Passed your answer on.",
               "Task 1: 18 orders in April."],
              [call("ask_main", question="Day first or month first?", options=["day", "month"]),
               lambda msgs: call("finish", answer=f"18 orders ({msgs[-1]['content']}).", caveats=[], files=[])])
    app.say("how many orders in April?", wait=False)  # main ends up waiting for the user's answer: never idle
    app.until(lambda: app.task()["status"] == "input-required")
    assert app.task()["question"]["question"] == "Day first or month first?"
    app.until(lambda: [e for e in app.main.bus.of(app.chat["id"], "card") if e.get("state") == "waiting"])
    app.main.answer(app.chat["id"], {"choice": "day"})
    app.until(lambda: app.task()["status"] == "completed")
    assert "day first" in app.task()["result"]["answer"]
    app.until(lambda: app.replies()[-1] == "Task 1: 18 orders in April.")
    assert app.statuses().count("input-required") == 1


def test_main_steers_the_running_worker(tmp_path):
    steered = threading.Event()
    app = App(tmp_path,
              [call("start_task", title="Trend", brief="Monthly trend of sales.csv."), "Started.",
               call("message_task", task_id=1, message="also split it by region"), "Sent.", "Done, by region too."],
              [lambda msgs: (steered.wait(5), call("read", path="sales.csv"))[1],
               lambda msgs: call("finish", answer="Trend up; by region: North leads." if any(
                   "<update_from_main>" in str(m.get("content")) for m in msgs) else "no update seen", caveats=[])])
    app.ws.put("sales.csv", b"region,amount\nN,1\n")
    app.say("show the trend")
    app.say("oh, and split by region")
    steered.set()
    app.until(lambda: app.task()["status"] == "completed")
    assert app.task()["result"]["answer"] == "Trend up; by region: North leads."


def test_main_sees_the_status_line_and_the_locked_file(tmp_path):
    gate = threading.Event()
    app = App(tmp_path,
              [call("start_task", title="Clean", brief="Clean sales.csv."), "Started.",
               lambda msgs: "seen: " + msgs[-1]["content"].split("<task_status>")[-1][:120],
               call("write", path="sales.csv", content="x"), "Left it alone.", "Done."],
              [call("read", path="sales.csv"), lambda msgs: (gate.wait(10), call("finish", answer="ok", caveats=[]))[1]])
    app.ws.put("sales.csv", b"a\n1\n")
    app.say("clean my file")
    app.until(lambda: app.task()["step"] >= 1)
    app.say("how is it going?")
    assert 'Task 1 "Clean": working, step 1' in app.replies()[-1] and "read sales.csv" in app.replies()[-1]
    app.say("overwrite sales.csv with x")
    tool = [m for m in app.store.messages(app.chat["id"]) if m["kind"] == "tool"][-1]
    assert "in use by the running task" in tool["content"] and app.ws.read_bytes("sales.csv") == b"a\n1\n"
    gate.set()
    app.until(lambda: app.task()["status"] == "completed")


def test_one_task_at_a_time(tmp_path):
    gate = threading.Event()
    app = App(tmp_path,
              [call("start_task", title="A", brief="a"), "Started A.",
               call("start_task", title="B", brief="b"), "A is still running.", "A done."],
              [lambda msgs: (gate.wait(10), call("finish", answer="ok", caveats=[]))[1]])
    app.say("do A")
    app.say("do B too")
    tool = [m for m in app.store.messages(app.chat["id"]) if m["kind"] == "tool"][-1]
    assert "still running" in tool["content"] and "One task at a time" in tool["content"]
    gate.set()
    app.until(lambda: app.task()["status"] == "completed")


def test_cancel_stops_the_worker(tmp_path):
    gate = threading.Event()
    app = App(tmp_path,
              [call("start_task", title="Long", brief="Something long."), "Started.",
               call("cancel_task", task_id=1), "Stopped it."],
              [lambda msgs: (gate.wait(10), call("read", path=""))[1], "never reached"])
    app.say("do the long thing")
    app.until(lambda: app.task()["step"] == 0 and app.task()["status"] == "working")
    app.say("actually stop it")
    gate.set()
    app.until(lambda: app.task()["status"] == "canceled")
    assert app.replies()[-1] == "Stopped it."


def test_a_finish_with_invented_numbers_is_sent_back_once(tmp_path):
    app = App(tmp_path, [call("start_task", title="Sum", brief="Sum it."), "Started.", "Reported."],
              [call("run_python", code="print(2 + 2)"),
               call("finish", answer="The sums are 4, 17.5, 233.1 and 9,876.", caveats=[]),
               call("finish", answer="The sum is 4.", caveats=[])])
    app.say("sum it")
    app.until(lambda: app.task()["status"] == "completed")
    assert app.task()["result"]["answer"] == "The sum is 4."
    first_finish = [m for m in app.store.task_messages(1) if m["role"] == "tool"][1]
    assert "17.5" in first_finish["content"] and "Fix it" in first_finish["content"]


def test_a_waiting_task_survives_a_restart(tmp_path):
    app = App(tmp_path, [call("start_task", title="Q", brief="Ask first."), "Started.",
                         "I'll ask you.", "Done."],
              [call("ask_main", question="Which one?", options=["a", "b"])])
    app.say("start")
    app.until(lambda: app.task()["status"] == "input-required")
    again = App(tmp_path, ["Passed it on.", "Task done: you chose b."],
                [lambda msgs: call("finish", answer=f"Chose {msgs[-1]['content']}", caveats=[])], store=app.store)
    again.chat = app.chat
    assert again.tasks.restore() == 1
    out = again.tasks.message(app.chat["id"], 1, "b")
    assert out.ok
    again.until(lambda: again.task()["status"] == "completed")
    assert '"answer": "b"' in again.task()["result"]["answer"]


def test_the_status_only_moves_along_the_state_machine(tmp_path):
    from harness.agents.tasks import TaskError
    app = App(tmp_path, [], [])
    task = app.store.create_task(app.chat["id"], "T", "b", "low")
    with pytest.raises(TaskError):
        app.tasks._move(task["id"], "completed")  # submitted -> completed skips working
    app.tasks._move(task["id"], "working")
    app.tasks._move(task["id"], "input-required")
    app.tasks._move(task["id"], "working")
    app.tasks._move(task["id"], "completed")
    with pytest.raises(TaskError):
        app.tasks._move(task["id"], "working")  # an ended task stays ended
