# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The tools as the model sees them, and the permission layer between them and the agent."""

import json

import pytest

from harness.agents import permissions
from harness.rag.embed import HashEmbedder
from harness.rag.index import SearchIndex
from harness.tools import registry
from harness.tools.registry import Context
from harness.tools.workspace import Workspace


@pytest.fixture
def ctx(tmp_path):
    return Context(Workspace(tmp_path / "ws"), SearchIndex(tmp_path / "i.db", HashEmbedder()))


def test_the_agent_has_14_tools_in_a_fixed_order():
    assert [s["function"]["name"] for s in registry.specs()] == [
        "read", "write", "edit", "move", "delete", "download", "run_python", "search_knowledge", "pin", "web_search",
        "web_fetch", "weather", "generate_image", "ask_user"]


def test_every_spec_is_valid_openai_tool_json_with_its_fields_described():
    for spec in registry.specs():
        fn = spec["function"]
        assert spec["type"] == "function" and fn["description"] and fn["parameters"]["type"] == "object"
        assert set(fn["parameters"]["required"]) <= set(fn["parameters"]["properties"])
        json.dumps(spec)  # serialisable as it is sent


def test_arguments_are_checked_before_a_tool_runs(ctx):
    assert "needs path" in registry.execute(ctx, "write", {"content": "x"}).result["error"]
    assert "has no colour" in registry.execute(ctx, "read", {"path": "a", "colour": 1}).result["error"]
    assert "must be a number" in registry.execute(ctx, "read", {"path": "a", "start": "two"}).result["error"]
    assert "weren't valid JSON" in registry.execute(ctx, "read", None).result["error"]
    assert "There is no tool 'finish'" in registry.execute(ctx, "finish", {"answer": "x", "caveats": []}).result["error"]
    assert "There is no tool 'ask_user'" in registry.execute(ctx, "ask_user", {"question": "q"}).result["error"]  # human


def test_a_tools_error_comes_back_as_a_result_the_model_can_act_on(ctx):
    out = registry.execute(ctx, "read", {"path": "missing.md"})
    assert out.status == "invalid" and "workspace is empty" in out.result["error"]


def test_the_same_failed_call_is_not_run_again(ctx):
    failed = {}
    first = permissions.run(ctx, "read", {"path": "nope.md"}, failed)
    again = permissions.run(ctx, "read", {"path": "nope.md"}, failed)
    assert not first.ok and "already failed" in again.result["error"]


def test_an_approved_action_is_carried_out_by_code_and_a_no_does_nothing(ctx):
    ctx.ws.put("old.txt", b"x")
    asked = permissions.run(ctx, "delete", {"path": "old.txt"}, {})
    assert asked.status == "needs_approval"
    assert "not done" in permissions.carry_out(ctx, asked.approval, approved=False).result["note"]
    assert ctx.ws.exists("old.txt")
    assert permissions.carry_out(ctx, asked.approval, approved=True).ok and not ctx.ws.exists("old.txt")


def test_changing_the_users_file_after_approval_keeps_it_theirs(ctx):
    ctx.ws.put("mine.md", b"one", by="user")
    asked = permissions.run(ctx, "edit", {"path": "mine.md", "old_text": "one", "new_text": "two"}, {})
    done = permissions.carry_out(ctx, asked.approval, approved=True)
    assert done.ok and ctx.ws.read_bytes("mine.md") == b"two" and ctx.ws.by_user("mine.md")


def test_what_a_tool_writes_is_searchable_at_once(ctx):
    permissions.run(ctx, "write", {"path": "notes.md", "content": "The kiwi harvest starts in March."}, {})
    found = permissions.run(ctx, "search_knowledge", {"query": "kiwi harvest"}, {})
    assert found.result["passages"][0]["source"].startswith("notes.md")
