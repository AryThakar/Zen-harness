# SPDX-License-Identifier: Apache-2.0
"""The permission layer: the one place between the agent and every tool.

    approvals  delete, download and changing a file the user brought return "needs approval"; the agent's human
               step asks the user with a card; on a yes the action is carried out here, by code - the model never
               does it itself, and anything but a yes is a no
    loops      the same call with the same arguments, already failed in this turn, is refused with the
               earlier error (loop detection) - until something it may depend on changes: a file, or a word from
               the user (agents/main.py)

Human in the loop (approvals and questions) and sandboxing are guardrails by architecture, not by prompt.
"""

from __future__ import annotations

import json

from harness.rag import ingest
from harness.rag.indexer import indexer_for
from harness.tools import files, registry, web
from harness.tools.core import ToolError, ToolResult, failed, ok


def guard(ctx: registry.Context, name: str, arguments: dict | None, failed_before: dict[str, str]) -> ToolResult | None:
    """Why this call is refused before it runs, or None. ``failed_before``: call key -> its error, this turn's."""
    key = call_key(name, arguments)
    if key in failed_before:
        return failed(f"This exact call already failed: {failed_before[key]} Try another way, or tell the user what "
                      "didn't work.", invalid=True)
    return None


def run(ctx: registry.Context, name: str, arguments: dict | None, failed_before: dict[str, str]) -> ToolResult:
    """A tool call through the layer: guarded, run, its failure remembered, the index kept in step with files."""
    refused = guard(ctx, name, arguments, failed_before)
    if refused is not None:
        return refused
    result = registry.execute(ctx, name, arguments)
    if result.ok and result.files:  # a file changed: what failed may work now (2026-12-22: a script that failed and was
        failed_before.clear()  # then fixed with edit couldn't be run again - "this exact call already failed")
    if result.status in ("failed", "invalid"):
        failed_before[call_key(name, arguments)] = str(result.result.get("error", ""))[:300]
    if result.files and ctx.index is not None:
        indexer_for(ctx.ws, ctx.index).sync_now()  # searchable at the next step
    return result


def carry_out(ctx: registry.Context, approval: dict, approved: bool) -> ToolResult:
    """The action the user approved (or not). Only "yes" carries it out; one that can't be done is told to the model
    as any tool's failure is, and the turn goes on (2026-12-22: a download the site refused, or a file open in Excel,
    ended the whole reply)."""
    if not approved:
        return ok({"done": "nothing", "note": f"The user said no: {approval['summary']} was not done."})
    try:
        return _carry_out(ctx, approval)
    except ToolError as exc:
        return failed(f"The user approved it, but it couldn't be done: {exc.message}")
    except Exception as exc:  # noqa: BLE001 - told, not crashed (registry.execute's rule)
        return failed(f"The user approved it, but it failed unexpectedly: {type(exc).__name__}: {exc}")


def _carry_out(ctx: registry.Context, approval: dict) -> ToolResult:
    action = approval["action"]
    if action == "write":
        path = approval["path"]
        result = files.save(ctx.ws, path, files.render(ctx.ws, path, approval["content"], approval.get("encoding", "utf-8")),
                            approval["content"], "changed with the user's approval")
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
        indexer_for(ctx.ws, ctx.index).sync_now()
    return result


def call_key(name: str, arguments) -> str:
    return name + ":" + json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)


