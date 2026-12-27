# Copyright 2026 James Liebel
# Licensed under the Apache License, Version 2.0. See LICENSE.
"""MCP server (stdio): lets an AI agent use ck. Installed with compkeeper.

Same guards as the CLI. `submit` without confirm=true only returns the plan.
"""

# No `from __future__ import annotations` here: the MCP library reads the real parameter types.
import inspect
import sys
from pathlib import Path

from . import SCHEMA, core
from .cli import make_context
from .config import find_root
from .errors import CkError, UsageError


def _server_class():
    try:  # mcp 2.x
        from mcp.server.mcpserver import MCPServer

        return MCPServer
    except ImportError:
        pass
    try:  # mcp 1.x
        from mcp.server.fastmcp import FastMCP

        return FastMCP
    except ImportError as e:
        raise UsageError(
            f"The MCP server needs the 'mcp' package, and it could not be loaded ({e}).",
            'Run: pip install -U compkeeper "mcp>=1.22". The other ck commands work without it.',
        ) from e


# Each MCP tool and the `ck` command it matches. Same core function, same guards, same JSON.
CLI_COMMAND = {
    "status": "status",
    "subs": "subs",
    "lb_snap": "lb snap",
    "lb_history": "lb history",
    "check_submission": "check",
    "fill_plan": "fill",
    "submit": "submit",
    "log": "log",
}

# Hints for MCP clients, per tool: (title, read_only, talks_to_kaggle).
# Only submit changes anything on Kaggle; lb_snap writes only to the local history in .ck/.
# No tool deletes anything, and submit is idempotent: the same content is never sent twice.
HINTS = {
    "status": ("Submission budget today", True, True),
    "subs": ("List submissions and scores", True, True),
    "lb_snap": ("Save a leaderboard snapshot", False, True),
    "lb_history": ("Rank and score over time", True, False),
    "check_submission": ("Check a file before submitting", True, True),
    "fill_plan": ("Preview the fill queue", True, True),
    "submit": ("Submit safely (plan, then confirm)", False, True),
    "log": ("Audit log of submits", True, False),
}

RETURNS = (
    'Returns JSON: {"schema": "ck/1", "ok": true, "command": ..., ...fields}. '
    'On a problem: {"ok": false, "error": {"code", "message", "fix"}}; "fix" says what to do next.'
)


def build_tools(root: Path, adapter=None) -> dict:
    """The tool functions, as plain callables (also used by the tests)."""
    from typing import Annotated

    from pydantic import Field

    def run(command: str, fn):
        try:
            ctx = make_context(root, adapter)
        except CkError as e:  # no ck.toml, or a broken one: say where the server looked
            error = e.to_dict()
            if find_root(root) is None:
                error["fix"] = (
                    f"The MCP server looked in {root} and the folders above it. Start it with --dir set to your "
                    "competition folder (the one with ck.toml), or create one there with: ck init <competition-name>"
                )
            return {"schema": SCHEMA, "ok": False, "command": command, "error": error}
        try:
            return {"schema": SCHEMA, "ok": True, "command": command, **fn(ctx)}
        except CkError as e:  # tell the agent the fix instead of crashing the server
            return {"schema": SCHEMA, "ok": False, "command": command, "error": e.to_dict()}
        finally:
            ctx.store.close()

    def status() -> dict:
        """Show today's submission budget for the competition in ck.toml. Reads only.

        Use it first, before deciding whether to submit, and to see when the daily count resets.
        Fields: used_today, daily_limit, reserve (slots kept for the person), slots_usable_now
        (what submit/fill may still use), reset_utc and seconds_to_reset (Kaggle resets at 00:00 UTC),
        pending_scores, quota (GPU/TPU hours used/left, or null), last_lb_snapshot_utc, allow_submit.
        {RETURNS}
        Example: status() -> {"slots_usable_now": 2, "reset_utc": "2026-12-28T00:00:00Z", ...}"""
        return run("status", core.status)

    def subs(
        sync: Annotated[
            bool,
            Field(
                description="true: also record newly scored submissions in the local history and settle "
                "submits whose outcome was unclear. false (default): just list."
            ),
        ] = False,
        limit: Annotated[int, Field(description="How many recent submissions to return (default 20).", ge=1)] = 20,
    ) -> dict:
        """List your recent Kaggle submissions with their status and scores, newest first. Reads Kaggle only.

        Use it to see how a submission scored, or with sync=true after a submit that timed out.
        Each item: ref, date_utc, description, file, status (pending/complete/error), public_score,
        private_score, error. Also: total, new_events (scores recorded by sync), reconciled.
        {RETURNS}
        Example: subs(limit=5)"""
        return run("subs", lambda c: core.subs(c, sync, limit))

    def lb_snap(
        depth: Annotated[
            int, Field(description="How many leaderboard rows to save, from rank 1 (default 100).", ge=1)
        ] = 100,
    ) -> dict:
        """Save a snapshot of the public leaderboard now, in the local history (Kaggle keeps no history).

        Use it once a day (or after a submission scores) so lb_history has points to compare.
        Changes nothing on Kaggle; it writes only to .ck/state.db. One snapshot per minute at most.
        Fields: new_snapshot, taken_utc, rows_saved, your_rank, your_score, top_score, note.
        {RETURNS}
        Example: lb_snap(depth=200)"""
        return run("lb snap", lambda c: core.lb_snap(c, depth))

    def lb_history(
        top: Annotated[
            int, Field(description="Compare with the score at this rank, e.g. 10 for the top-10 line.", ge=1)
        ] = 10,
    ) -> dict:
        """Your rank and score over time from saved snapshots, with the gap to rank 1 and to rank `top`.

        Use it to see whether you are gaining or losing ground. Reads only the local history (save
        snapshots with lb_snap first). Each snapshot: taken_utc, your_rank, your_score, top1_score,
        topn_score, gap_to_top1, gap_to_topn (gap = top score minus yours; positive = they are ahead).
        {RETURNS}
        Example: lb_history(top=10)"""
        return run("lb history", lambda c: core.lb_history(c, top))

    def check_submission(
        file: Annotated[
            str,
            Field(
                description="Path to the predictions file, relative to the competition folder (or absolute "
                "inside it). Example: preds/day1.csv"
            ),
        ],
        refresh: Annotated[
            bool, Field(description="true: download the sample submission again instead of using the cache.")
        ] = False,
    ) -> dict:
        """Check a predictions file against the competition's sample submission. Sends nothing.

        Use it before submit to catch a wrong file early (submit runs the same check itself).
        Checks: the file exists, is not empty and is inside the competition folder; the file type matches
        the sample; for CSV samples, the same columns (any order and case) and row count. Kaggle
        credential files are always refused. Fields: ok, problems (list), notes, fix.
        {RETURNS}
        Example: check_submission(file="preds/day1.csv")"""
        return run("check", lambda c: core.check_file(c, file, refresh=refresh))

    def fill_plan() -> dict:
        """Show what `ck fill` would send today from the person's queue file. Sends nothing.

        Use it to preview the queue (fill_queue.txt in the competition folder). Agents cannot run the
        fill itself; to send one entry, call submit. Fields: slots_usable_now, entries (line, target,
        message, and what would happen to it), error.
        {RETURNS}
        Example: fill_plan()"""
        return run("fill plan", lambda c: core.fill(c, confirm=False))

    def submit(
        message: Annotated[
            str, Field(description="Short description saved with the submission on Kaggle, e.g. 'lgbm v3 seed 2'.")
        ],
        file: Annotated[
            str,
            Field(
                description="File competitions: path to the predictions file, relative to the competition "
                "folder. Leave empty for code competitions."
            ),
        ] = "",
        kernel: Annotated[
            str,
            Field(description="Code competitions: the notebook as owner/notebook-name, e.g. alice/my-notebook."),
        ] = "",
        version: Annotated[
            int | None, Field(description="Code competitions: the notebook version number, 1 or more.")
        ] = None,
        output_file: Annotated[
            str,
            Field(
                description="Code competitions: the file the notebook writes. Empty = output_file in ck.toml "
                "(usually submission.csv)."
            ),
        ] = "",
        confirm: Annotated[
            bool,
            Field(
                description="false (default): return the plan only, nothing is sent. true: really submit, "
                "after every guard passes."
            ),
        ] = False,
        by: Annotated[
            str, Field(description="Who is sending, saved in the audit log (see log). Default 'mcp-agent'.")
        ] = "mcp-agent",
        again: Annotated[
            bool,
            Field(
                description="true: allow sending the same file contents or notebook version again (e.g. a "
                "notebook re-run). All other guards still apply."
            ),
        ] = False,
    ) -> dict:
        """Submit one file or notebook version to the competition, safely. Two steps: plan, then confirm.

        Call it first without confirm to get the plan (slots used/left, file check, anything blocking).
        Then call again with confirm=true to send. Before sending ck re-reads the live daily count from
        Kaggle and refuses if it would use a reserved slot or go over the limit, if the file fails the
        check, if this exact content was already sent (unless again=true), if allow_submit = false in
        ck.toml, or if another ck is submitting. A timeout is kept as pending, never resent blindly.
        Fields: target, used_today, daily_limit, reserve, slots_left_after, check, result
        (dry_run, sent or skipped), ref, blocked (why it would not send), next.
        {RETURNS}
        Example: submit(message="baseline", file="preds/day1.csv") then the same with confirm=true.
        Code competition: submit(message="v3", kernel="alice/my-notebook", version=3, confirm=true)"""
        return run(
            "submit",
            lambda c: core.submit(
                c, file or None, message, kernel or None, version, output_file or None, by, confirm, again
            ),
        )

    def log(
        limit: Annotated[int, Field(description="How many recent entries to return (default 20).", ge=1)] = 20,
    ) -> dict:
        """The audit trail: every submit ck sent, refused or could not confirm, with who and when.

        Use it to see what was already sent today and by whom. Reads only the local history.
        Each event: time_utc, result (sent, failed, refused, unclear), by, message, target, ref, detail.
        {RETURNS}
        Example: log(limit=10)"""
        return run("log", lambda c: core.log(c, limit))

    tools = (status, subs, lb_snap, lb_history, check_submission, fill_plan, submit, log)
    for fn in tools:
        fn.__doc__ = inspect.cleandoc(fn.__doc__).replace("{RETURNS}", RETURNS)
    return {f.__name__: f for f in tools}


def build_server(root: Path, adapter=None):
    """The MCP server with every tool registered (not started)."""
    from mcp.types import ToolAnnotations

    server = _server_class()("compkeeper")
    for name, fn in build_tools(root, adapter).items():
        title, read_only, kaggle = HINTS[name]
        hints = ToolAnnotations(
            title=title,
            readOnlyHint=read_only,
            destructiveHint=False,
            idempotentHint=name != "lb_snap",
            openWorldHint=kaggle,
        )
        server.tool(title=title, annotations=hints)(fn)
    return server


def serve(root: Path, adapter=None) -> None:
    """Run the stdio server until the client closes it. Only MCP messages go to stdout; notes go to stderr."""
    root = root.resolve()
    server = build_server(root, adapter)
    if find_root(root) is None:
        print(
            f"compkeeper: no ck.toml in {root} or above it. Tools will answer with an error until the server "
            "is started with --dir <your competition folder>.",
            file=sys.stderr,
        )
    server.run()
