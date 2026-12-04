# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The permission layer: the one place between every agent and every tool.

    lanes      each lane gets its own tools (registry: main 13, the worker 9)
    locks      files the running task holds are read-only to main until the task ends: main's write, edit and
               delete are refused with the way out, and main's scripts can't change them (the sandbox's hook)
    approvals  delete, download and changing a file the user brought return "needs approval"; the agent's human
               step asks the user with a card; on a yes the action is carried out here, by code - the model never
               does it itself, and anything but a yes is a no
    loops      the same call with the same arguments, already failed in this turn or task, is refused with the
               earlier error (loop detection)

Human in the loop (approvals and questions) and sandboxing are guardrails by architecture, not by prompt.
"""

from __future__ import annotations

import json

from harness.rag import ingest
from harness.tools import files, registry, web
from harness.tools.core import ToolResult, failed, ok

WRITES = {"write", "edit", "delete"}


def guard(ctx: registry.Context, name: str, arguments: dict | None, failed_before: dict[str, str]) -> ToolResult | None:
    """Why this call is refused before it runs, or None. ``failed_before``: call key -> its error, this turn's or
    task's."""
    key = call_key(name, arguments)
    if key in failed_before:
        return failed(f"This exact call already failed: {failed_before[key]} Try another way, or tell the user what "
                      "didn't work.", invalid=True)
    if ctx.lane == registry.MAIN and name in WRITES and arguments:
        path = str(arguments.get("path") or "")
        held = _held(ctx, path)
        if held:
            return failed(f"{held} is in use by the running task: it is read-only until the task ends. To change it, "
                          "pass the request to the task (message_task), or wait for it to finish.", invalid=True)
    return None


def run(ctx: registry.Context, name: str, arguments: dict | None, failed_before: dict[str, str]) -> ToolResult:
    """A tool call through the layer: guarded, run, its failure remembered, the index kept in step with files."""
    refused = guard(ctx, name, arguments, failed_before)
    if refused is not None:
        return refused
    result = registry.execute(ctx, name, arguments)
    if result.status in ("failed", "invalid"):
        failed_before[call_key(name, arguments)] = str(result.result.get("error", ""))[:300]
    if result.files and ctx.index is not None:
        ingest.sync(ctx.ws, ctx.index)
    return result


def carry_out(ctx: registry.Context, approval: dict, approved: bool) -> ToolResult:
    """The action the user approved (or not). Only "yes" carries it out."""
    if not approved:
        return ok({"done": "nothing", "note": f"The user said no: {approval['summary']} was not done."})
    action = approval["action"]
    if action == "write":
        path = approval["path"]
        result = files.save(ctx.ws, path, files.render(ctx.ws, path, approval["content"]), approval["content"],
                            "changed with the user's approval")
    elif action == "delete":
        ctx.ws.delete(approval["path"])
        if ctx.index is not None:
            ingest.remove(ctx.index, approval["path"])
        return ok({"done": f"deleted {approval['path']}"})
    elif action == "download":
        result = web.carry_out_download(ctx.ws, approval)
    else:
        return failed(f"Unknown action {action}.")
    if result.files and ctx.index is not None:
        ingest.sync(ctx.ws, ctx.index)
    return result


def call_key(name: str, arguments) -> str:
    return name + ":" + json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)


def _held(ctx: registry.Context, path: str) -> str | None:
    want = path.replace("\\", "/").strip().strip("/").casefold()
    return next((p for p in ctx.locked if p.casefold() == want), None)
