# Copyright 2026 James Liebel
# Licensed under the Apache License, Version 2.0. See LICENSE.
"""MCP server (stdio): lets an AI agent use ck. Installed with compkeeper.

Same guards as the CLI. `submit_predictions` without confirm=true only returns the plan.
"""

# No `from __future__ import annotations` here: the MCP library reads the real parameter types.
import functools
import inspect
import json
import os
import sys
from pathlib import Path

from . import SCHEMA, core, pushqueue
from . import kernels as kernels_mod
from . import monitor as monitor_mod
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
# Tool names are snake_case verb_noun with no abbreviations: get_ reads one object, list_ reads many,
# check_ validates, and the rest say what they change. tests/test_mcp.py checks the pattern.
CLI_COMMAND = {
    "get_submission_budget": "status",
    "get_competition_profile": "profile",
    "list_submissions": "subs",
    "save_leaderboard_snapshot": "lb snap",
    "get_leaderboard_history": "lb history",
    "check_submission_file": "check",
    "preview_fill_queue": "fill",
    "submit_predictions": "submit",
    "list_submit_attempts": "log",
    "fetch_submission_results": "watch",  # `ck watch --once`: one live check of submissions, no waiting
    "get_daily_recap": "recap",
    "suggest_final_picks": "picks",
    "get_monitor_state": "watch",  # `ck watch --state`: the saved state and alerts after a cursor
    "get_accelerator_quota": "quota",
    "list_notebook_runs": "kernels",
    "list_push_queue": "queue list",
    "add_to_push_queue": "queue add",
    "check_setup": "doctor",
}

# The names up to 0.3.0. Listed only when CK_MCP_LEGACY_NAMES=1, so old agent prompts keep working.
# Tools added later have no old name.
LEGACY_NAMES = {
    "status": "get_submission_budget",
    "profile": "get_competition_profile",
    "subs": "list_submissions",
    "lb_snap": "save_leaderboard_snapshot",
    "lb_history": "get_leaderboard_history",
    "check_submission": "check_submission_file",
    "fill_plan": "preview_fill_queue",
    "submit": "submit_predictions",
    "log": "list_submit_attempts",
    "watch": "fetch_submission_results",
    "recap": "get_daily_recap",
    "picks": "suggest_final_picks",
    "monitor": "get_monitor_state",
    "quota": "get_accelerator_quota",
    "kernels": "list_notebook_runs",
    "doctor": "check_setup",
}
LEGACY_ENV = "CK_MCP_LEGACY_NAMES"

# Hints for MCP clients, per tool: (title, read_only, talks_to_kaggle).
# Only submit_predictions changes anything on Kaggle, and it is marked destructive because a sent
# submission uses a daily slot that can't be given back. The other writers only add to the local history in .ck/.
# add_to_push_queue only adds a local job: a person's `ck queue run --yes` does the pushing, never a tool.
# submit_predictions is idempotent: the same content is never sent twice unless again=true.
HINTS = {
    "get_submission_budget": ("Submission budget today", True, True),
    "get_competition_profile": ("Competition rules and settings", True, True),
    "list_submissions": ("List submissions and scores", True, True),
    "save_leaderboard_snapshot": ("Save a leaderboard snapshot", False, True),
    "get_leaderboard_history": ("Rank and score over time", True, False),
    "check_submission_file": ("Check a file before submitting", True, True),
    "preview_fill_queue": ("Preview the fill queue", True, True),
    "submit_predictions": ("Submit safely (plan, then confirm)", False, True),
    "list_submit_attempts": ("Audit log of submits", True, False),
    "fetch_submission_results": ("Check Kaggle now for new scores", False, True),
    "get_daily_recap": ("Daily summary", False, True),
    "suggest_final_picks": ("Suggest final picks", True, True),
    "get_monitor_state": ("What changed and what's allowed now", False, True),
    "get_accelerator_quota": ("GPU and TPU hours left", True, True),
    "list_notebook_runs": ("Notebook runs: status, logs, outputs", False, True),
    "list_push_queue": ("Notebook push queue", True, False),
    "add_to_push_queue": ("Queue a notebook folder to push", False, False),
    "check_setup": ("Check the setup", True, True),
}
DESTRUCTIVE = {"submit_predictions"}
NOT_IDEMPOTENT = {
    "save_leaderboard_snapshot",
    "fetch_submission_results",
    "get_daily_recap",
    "get_monitor_state",
    "list_notebook_runs",
    "add_to_push_queue",
}  # each call adds to the local history (and may report new things)

RETURNS = (
    'Returns JSON: {"schema": "ck/1", "ok": true, "command": ..., ...fields}. '
    'On a problem: {"ok": false, "error": {"code", "message", "fix"}}; "fix" says what to do next.'
)


# Shown to the model when a client connects, before it picks any tool.
INSTRUCTIONS = """compkeeper (ck) runs one Kaggle competition safely: the one in ck.toml in the --dir folder.
Start a session with get_daily_recap. Every competition differs: read get_competition_profile once.
submit_predictions is two steps: call it without confirm for the plan; confirm=true only after the person agrees.
After a submit or a notebook push, call get_monitor_state every few minutes with since=<last cursor>. While its
state is fresh it makes no Kaggle call; allowed_now says if a submit or GPU run is OK now.
Near the deadline, use suggest_final_picks.
Do not edit ck.toml (reserve, allow_submit, [profile]): those are the person's controls.
On a problem the result is an error with error.id, error.message and error.fix: do the fix (check_setup helps)."""


def _as_tool_result(fn):
    """Wrap a tool so a ck error comes back as an MCP tool error (isError true), with ck's JSON kept as the body."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        result = fn(*args, **kwargs)
        if result.get("ok") is not False:
            return result
        from mcp.types import CallToolResult, TextContent

        text = json.dumps(result, indent=2)
        return CallToolResult(content=[TextContent(type="text", text=text)], structuredContent=result, isError=True)

    return wrapper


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

    def get_submission_budget() -> dict:
        """Today's submission budget for the competition in ck.toml: slots used, usable and when they reset.
        Reads Kaggle only.

        Use it right before deciding whether to submit. For the whole day (new scores, rank, deadlines) use
        get_daily_recap; for cheap repeated polling use get_monitor_state.
        Fields: used_today, daily_limit, reserve (slots kept for the person), slots_usable_now
        (what submit/fill may still use), reset_utc and seconds_to_reset (Kaggle resets at 00:00 UTC),
        pending_scores, quota (GPU/TPU hours used/left, or null), last_lb_snapshot_utc, allow_submit.
        {RETURNS}
        Example: get_submission_budget() -> {"slots_usable_now": 2, "reset_utc": "2026-12-28T00:00:00Z", ...}"""
        return run("status", core.status)

    def get_competition_profile(
        refresh: Annotated[
            bool,
            Field(
                description="true: read the competition's details, pages, data file list and leaderboard from "
                "Kaggle again (read-only). false (default): use what ck saved at `ck init` (re-read weekly)."
            ),
        ] = False,
    ) -> dict:
        """What kind of competition this is and what its rules are, as ck detected them. Reads only.

        Use it once when you start working on a competition, before planning submissions, because every
        competition differs: file upload, notebook (code competition), simulation (agents ranked by
        rating) or no leaderboard; higher or lower scores better; how many final picks; which sample
        file and file types are accepted; the notebook output file and run-time limits; deadlines.
        Each value in profile.source says where it came from (ck.toml, api, page, leaderboard, default).
        A person corrects a wrong value in the [profile] table of ck.toml; agents should tell the person
        instead of editing ck.toml. profile.notes lists anything ck could not tell.
        Fields: profile (kind, direction, metric, daily_limit, lifetime_cap, picks, team_size, final_deadline,
        merger_deadline, entry_deadline, late_submissions, sample, file_types, output_file, inference_api,
        runtime_limit_min, internet, gpu, score_kind, source, notes), output_file_sent, overrides.
        {RETURNS}
        Example: get_competition_profile() -> {"profile": {"kind": "file", "direction": "lower", "picks": 2, ...}}"""
        return run("profile", lambda c: core.profile(c, refresh))

    def list_submissions(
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

        Use it to see every submission and its score, or with sync=true after a submit that timed out. To hear
        only about results that are new since you last asked, use fetch_submission_results instead.
        Each item: ref, date_utc, description, file, status (pending/complete/error), outcome (pending, scored,
        failed, replaced = replaced by the private rerun, done = finished with no score), public_score,
        private_score, error. Also: total, direction, best (best public score so far, by the competition's
        direction; null if the direction is unknown), new_events (scores recorded by sync), reconciled.
        {RETURNS}
        Example: list_submissions(limit=5)"""
        return run("subs", lambda c: core.subs(c, sync, limit))

    def save_leaderboard_snapshot(
        depth: Annotated[
            int, Field(description="How many leaderboard rows to save, from rank 1 (default 100).", ge=1)
        ] = 100,
    ) -> dict:
        """Save a snapshot of the public leaderboard now, in the local history (Kaggle keeps no history).

        Use it once a day (or after a submission scores) so get_leaderboard_history has points to compare.
        Changes nothing on Kaggle; it writes only to .ck/state.db. One snapshot per minute at most.
        Fields: new_snapshot, taken_utc, rows_saved, your_rank, your_score, top_score, note.
        {RETURNS}
        Example: save_leaderboard_snapshot(depth=200)"""
        return run("lb snap", lambda c: core.lb_snap(c, depth))

    def get_leaderboard_history(
        top: Annotated[
            int, Field(description="Compare with the score at this rank, e.g. 10 for the top-10 line.", ge=1)
        ] = 10,
    ) -> dict:
        """Your rank and score over time from saved snapshots, with the gap to rank 1 and to rank `top`.

        Use it to see whether you are gaining or losing ground. Reads only the local history, no Kaggle call
        (save snapshots with save_leaderboard_snapshot first). Each snapshot: taken_utc, your_rank, your_score,
        top1_score, topn_score, gap_to_top1, gap_to_topn (gap = top score minus yours; positive = they are ahead).
        {RETURNS}
        Example: get_leaderboard_history(top=10)"""
        return run("lb history", lambda c: core.lb_history(c, top))

    def check_submission_file(
        file: Annotated[
            str,
            Field(
                description="Path to the predictions file, relative to the competition folder (or absolute "
                "inside it). Example: preds/day1.csv"
            ),
        ],
        refresh: Annotated[
            bool,
            Field(description="true: download the sample submission again. false (default): use the saved copy."),
        ] = False,
    ) -> dict:
        """Check a predictions file against the competition's sample submission. Sends nothing.

        Use it before submit_predictions to catch a wrong file early (submit_predictions runs the same check
        itself). Not for notebooks: code competitions are checked by submit_predictions.
        Checks: the file exists, is not empty and is inside the competition folder; the file type matches
        the sample; for CSV samples, the same columns (any order and case) and row count. Kaggle
        credential files are always refused. Fields: ok, problems (list), notes, fix.
        {RETURNS}
        Example: check_submission_file(file="preds/day1.csv")"""
        return run("check", lambda c: core.check_file(c, file, refresh=refresh))

    def preview_fill_queue() -> dict:
        """Show what `ck fill` would send today from the person's queue file. Sends nothing.

        Use it to preview the queue (fill_queue.txt in the competition folder). Agents cannot run the
        fill itself; to send one entry, call submit_predictions. Fields: slots_usable_now, entries (line, target,
        message, and what would happen to it), error.
        {RETURNS}
        Example: preview_fill_queue()"""
        return run("fill plan", lambda c: core.fill(c, confirm=False))

    def submit_predictions(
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
            Field(
                description="Code competitions: the notebook as owner/notebook-name, e.g. alice/my-notebook. "
                "Leave empty (default) for file competitions."
            ),
        ] = "",
        version: Annotated[
            int | None, Field(description="Code competitions: the notebook version number, 1 or more. Omit for files.")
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
            str,
            Field(
                description="Who is sending, saved in the audit log (see list_submit_attempts). Default 'mcp-agent'."
            ),
        ] = "mcp-agent",
        again: Annotated[
            bool,
            Field(
                description="true: allow sending the same file contents or notebook version again (e.g. a "
                "notebook re-run). All other guards still apply."
            ),
        ] = False,
    ) -> dict:
        """Submit one predictions file or notebook version to the competition, safely. Two steps: plan, then
        confirm. The only tool that changes anything on Kaggle.

        Call it first without confirm to get the plan (slots used/left, file check, anything blocking).
        Then call again with confirm=true to send. Before sending ck re-reads the live daily count from
        Kaggle and refuses if it would use a reserved slot or go over the limit, if the file fails the
        check, if this exact content was already sent (unless again=true), if allow_submit = false in
        ck.toml, or if another ck is submitting. A timeout is kept as pending, never resent blindly.
        Fields: target, used_today, daily_limit, reserve, slots_left_after, check, result
        (dry_run, sent or skipped), ref, blocked (why it would not send), next.
        {RETURNS}
        Example: submit_predictions(message="baseline", file="preds/day1.csv") then the same with confirm=true.
        Code competition: submit_predictions(message="v3", kernel="alice/my-notebook", version=3, confirm=true)"""
        return run(
            "submit",
            lambda c: core.submit(
                c, file or None, message, kernel or None, version, output_file or None, by, confirm, again
            ),
        )

    def list_submit_attempts(
        limit: Annotated[int, Field(description="How many recent entries to return (default 20).", ge=1)] = 20,
    ) -> dict:
        """The audit trail: every submit ck sent, refused or could not confirm, with who and when.

        Use it to see what was already sent today and by whom, including refusals. Reads only the local history,
        no Kaggle call. For scores use list_submissions.
        Each event: time_utc, result (sent, failed, refused, unclear), by, message, target, ref, detail.
        {RETURNS}
        Example: list_submit_attempts(limit=10)"""
        return run("log", lambda c: core.log(c, limit))

    def fetch_submission_results() -> dict:
        """Ask Kaggle now whether any of your submissions finished since the last check, and what happened.
        Submissions only.

        Use it right after a submit when you want the score as soon as it lands: call it again later (every few
        minutes for files, every 10 to 30 minutes for notebooks) until pending is 0. Always calls Kaggle. For
        notebook runs, quota, deadlines and whether a submit is allowed, use get_monitor_state, which answers
        from saved state without calling Kaggle. It never waits and never notifies anyone;
        desktop and webhook messages are only for the `ck watch` command. Reads Kaggle; writes only the
        local history (so each result is reported once). The very first call only remembers what had
        already finished (first_check true, events empty).
        Fields: events (each: ref, description, outcome = scored / failed / replaced / done, public_score,
        private_score, error, new_best, text = one plain sentence to show the person), pending,
        pending_submissions, checks, first_check, stopped.
        {RETURNS}
        Example: fetch_submission_results() -> {"events": [{"outcome": "scored", "public_score": 0.81, "new_best": true,
        "text": "Scored: 'lgbm v3' public 0.81 (your new best; higher is better)"}], "pending": 0}"""
        return run("watch", lambda c: core.watch(c, once=True))

    def get_daily_recap(
        snap: Annotated[
            bool,
            Field(
                description="true (default): also save a leaderboard snapshot so the rank is current. false: use "
                "the last saved snapshot (no leaderboard read)."
            ),
        ] = True,
    ) -> dict:
        """The day on one screen: slots used and usable, new results since the last recap, best so far,
        rank change, and deadline countdown.

        Use it at the start of a session or once a day to decide what to do next. For just the slot numbers use
        get_submission_budget. Reads Kaggle; writes only
        the local history (a snapshot if snap=true, and a note of this recap so the next one shows only
        what is new). The first recap covers the last 24 hours.
        Fields: used_today, daily_limit, reserve, slots_usable_now, seconds_to_reset, pending, new_results
        (submissions like in list_submissions), direction, best, rank, rank_change (positive = moved up),
        rank_taken_utc, deadlines (name, utc, seconds_left), notes, first_recap, since_utc.
        {RETURNS}
        Example: get_daily_recap() -> {"slots_usable_now": 3, "new_results": [...], "rank": 41, "rank_change": 5,
        "deadlines": [{"name": "Final", "seconds_left": 604800}]}"""
        return run("recap", lambda c: core.recap(c, snap))

    def suggest_final_picks() -> dict:
        """Suggest which submissions to choose for the final (private leaderboard) score. Reads only.

        Use it in the last days of a competition. The best is judged by the mean of repeat reads (the same
        file or notebook version scored more than once), with the spread shown; the hedge is the
        near-best submission whose predictions disagree most with the best. Kaggle has no API to choose
        final submissions: give the person how_to_select and the suggested descriptions and dates; never
        claim the picks were made. Needs the score direction (see get_competition_profile); if it is unknown the
        error's fix says how the person sets it.
        Fields: picks_allowed, direction, suggested (each: ref, description, date_utc, mean, reads, spread,
        why, selected_now), noise_band, selected_now (refs chosen on Kaggle now), already_selected,
        groups (top 10 by mean), how_to_select, note.
        {RETURNS}
        Example: suggest_final_picks() -> {"suggested": [{"description": "blend v7", "mean": 0.912, "reads": 3,
        "why": "best mean score over 3 reads"}, {"description": "catboost v2", "why": "near the best and its
        predictions differ most (difference 0.041)"}], "how_to_select": "Open https://..."}"""
        return run("picks", lambda c: core.picks(c))

    def get_monitor_state(
        since: Annotated[
            int | None,
            Field(
                description="Alert cursor from your last get_monitor_state call; only newer alerts come back. "
                "Omit (default) on the first call."
            ),
        ] = None,
        max_age: Annotated[
            int | None,
            Field(description="Seconds the saved state counts as fresh (default 900). Older: one check first.", ge=0),
        ] = None,
        refresh: Annotated[
            bool,
            Field(description="true: check Kaggle now, however fresh the state is. false (default): use fresh state."),
        ] = False,
        limit: Annotated[int, Field(description="At most this many alerts (default 20, max 100).", ge=1)] = 20,
    ) -> dict:
        """What changed since your last call, and what you may do now, for this competition and your notebooks.

        Use it for repeated polling after a submit or a notebook push, instead of get_submission_budget,
        list_submissions, fetch_submission_results or list_notebook_runs: while the saved state is fresh (a
        `ck watch` or `ck service` keeps it fresh) it makes no Kaggle call at all. Pass since=<cursor> from the
        previous answer to get only new alerts. Alert types: submission.scored/failed/replaced/done,
        kernel.queued/running/complete/error/cancelled/queued_long/secret, quota.low, quota.reset, deadline.
        Fields: as_of, age_s, fresh, checked_now, phase, slots (used_today, daily_limit, usable_now, bound_by,
        reset_utc), pending_submissions, kernels_active, quota, deadlines, allowed_now (submit: ok, usable,
        why_not, id; push: cpu/gpu/tpu each ok, hours_usable, sessions_free, why_not; final_picks_open),
        alerts (id, time_utc, type, text, ...), cursor, more (true: call again with since=cursor).
        {RETURNS}
        Example: get_monitor_state(since=41) -> {"allowed_now": {"submit": {"ok": true, ...}}, "alerts": [...],
        "cursor": 44}"""
        return run("monitor", lambda c: monitor_mod.view(c, since, max_age, refresh, limit))

    def get_accelerator_quota() -> dict:
        """GPU and TPU hours left this week for the Kaggle account, after what running sessions hold and the
        person's reserve. Reads Kaggle once.

        Use it before pushing a notebook that needs a GPU or TPU. (get_monitor_state has the same numbers from
        saved state, without a Kaggle call.) Per accelerator: total_hours, used_hours,
        held_hours (running or queued sessions), left_hours, reserve_hours, usable_hours, low, lasts_hours_at_this_pace,
        runs_out_before_reset, by_notebook (this week's hours per notebook ck saw). Also refresh_utc and
        seconds_to_refresh (the weekly reset). available is false when Kaggle gave no numbers.
        {RETURNS}
        Example: get_accelerator_quota() -> {"gpu": {"usable_hours": 12.5, "low": false, ...}, "refresh_utc": "..."}"""
        return run("quota", core.quota)

    def list_notebook_runs(
        track: Annotated[
            str,
            Field(
                description="Start watching this notebook first: owner/notebook or owner/notebook/vN. "
                "Empty (default): just list."
            ),
        ] = "",
        check: Annotated[
            bool, Field(description="true (default): ask Kaggle about runs still queued or running. false: saved only.")
        ] = True,
    ) -> dict:
        """Your notebook runs: tracked versions, queued or running or ended, with logs and outputs fetched.

        Use it after you push a notebook version (pass track="owner/notebook") and to see why a run failed.
        For submissions use list_submissions; for alerts across everything use get_monitor_state.
        When a run ends, ck saves its log (with secrets masked) and the outputs matching [kernels] fetch under
        .ck/kernels/<owner>__<notebook>/v<N>/. ck never cancels, deletes or pushes a notebook.
        Each kernel: ref, version, status (unknown, queued, running, complete, error, cancelled, missing),
        accelerator, queued_for_s, running_for_s, runtime_s, failure, fetched_dir, errors, secrets, url.
        Also: alerts (what changed in this check), discovered (your recent runs ck started watching), total.
        {RETURNS}
        Example: list_notebook_runs(track="alice/my-notebook") -> {"kernels": [{"status": "queued", ...}], ...}"""

        def go(c):
            out = kernels_mod.track(c, track) if track else None
            listing = kernels_mod.listing(c, check)
            return {**listing, "tracked_now": out}

        return run("kernels", go)

    def list_push_queue(
        limit: Annotated[
            int, Field(description="How many jobs to return (default 30), waiting ones first.", ge=1)
        ] = 30,
    ) -> dict:
        """The notebook push queue (`ck queue`): folders waiting to be pushed, runs on Kaggle, and where each
        finished run's log and outputs were saved. Reads the local queue only; makes no Kaggle call.

        Use it to see what a person's `ck queue run --yes` will push next and what it already did. For live run
        status use list_notebook_runs. Each job: id, ref, state (waiting, pushing, pushed, ended, failed),
        accelerator (gpu, tpu, cpu), priority, version, kaggle_status, result (complete, error, cancelled, missing),
        fetched_dir, note (why it waits or failed), folder, copy. Also: counts per state, holds (accelerators Kaggle
        said were full, with until), runner_last_pass_utc (null: no runner has pushed yet).
        {RETURNS}
        Example: list_push_queue() -> {"jobs": [{"id": 3, "ref": "alice/train", "state": "waiting", ...}], ...}"""
        return run("queue list", lambda c: pushqueue.listing(c, limit))

    def add_to_push_queue(
        folder: Annotated[
            str,
            Field(
                description="Notebook folder with kernel-metadata.json (id, code_file, language, kernel_type), "
                "inside the project folder; relative paths start there."
            ),
        ],
        priority: Annotated[int, Field(description="Higher is pushed first among waiting jobs (default 0).")] = 0,
        accelerator: Annotated[
            str,
            Field(
                description="gpu, tpu or none: the session cap the run counts against. Empty (default): read it "
                "from kernel-metadata.json. It must agree with the metadata."
            ),
        ] = "",
        by: Annotated[str, Field(description="Your name for the log, e.g. 'agent-1' (default 'agent').")] = "agent",
    ) -> dict:
        """Add a notebook folder to the push queue. Changes nothing on Kaggle: ck checks the folder and copies
        kernel-metadata.json and the code file into .ck/queue/<id>/, and the person's `ck queue run --yes` pushes
        that copy when a session slot for its accelerator is free, then fetches the outputs when the run ends.

        Use it instead of `kaggle kernels push` when GPU or TPU sessions are busy. Tell the person to start (or keep)
        `ck queue run --yes` running; there is no tool that pushes. Later edits to the folder don't change a queued
        job. Folders outside the project or inside ~/.kaggle are refused.
        Fields: job (id, ref, state, accelerator, priority, folder, copy, ...), ahead (waiting jobs for the same
        accelerator that go first).
        {RETURNS}
        Example: add_to_push_queue(folder="notebooks/train-fold0", priority=5) -> {"job": {"id": 4, ...}, "ahead": 1}"""
        return run("queue add", lambda c: pushqueue.add(c, folder, priority, accelerator or None, by, from_cli=False))

    def check_setup() -> dict:
        """Check the setup: packages, ck.toml, Kaggle login, joined and rules accepted, user.toml, the timer
        (ck service), the state folder and the clock. Reads Kaggle at most once. Changes nothing.

        Use it when a tool keeps failing or before a person's first session. Fields: status (ok, warn, fail),
        checks (each: check, status, detail, fix). Do the fix lines, or tell the person what they say.
        {RETURNS}
        Example: check_setup() -> {"status": "warn", "checks": [{"check": "service", "status": "warn", ...}]}"""
        from . import doctor as doctor_mod

        try:
            ctx = make_context(root, adapter)
        except CkError:
            ctx = None
        try:
            return {"schema": SCHEMA, "ok": True, "command": "doctor", **doctor_mod.run(ctx)}
        finally:
            if ctx is not None:
                ctx.store.close()

    tools = (
        get_submission_budget,
        get_competition_profile,
        list_submissions,
        save_leaderboard_snapshot,
        get_leaderboard_history,
        check_submission_file,
        preview_fill_queue,
        submit_predictions,
        list_submit_attempts,
        fetch_submission_results,
        get_daily_recap,
        suggest_final_picks,
        get_monitor_state,
        get_accelerator_quota,
        list_notebook_runs,
        list_push_queue,
        add_to_push_queue,
        check_setup,
    )
    for fn in tools:
        fn.__doc__ = inspect.cleandoc(fn.__doc__).replace("{RETURNS}", RETURNS)
    return {f.__name__: f for f in tools}


def build_server(root: Path, adapter=None):
    """The MCP server with every tool registered (not started)."""
    from mcp.types import ToolAnnotations

    server = _server_class()("compkeeper", instructions=INSTRUCTIONS)
    tools = build_tools(root, adapter)
    names = [(name, name) for name in tools]
    if legacy_names_on():
        names += list(LEGACY_NAMES.items())
    for listed, name in names:
        title, read_only, kaggle = HINTS[name]
        hints = ToolAnnotations(
            title=title,
            readOnlyHint=read_only,
            destructiveHint=name in DESTRUCTIVE,
            idempotentHint=name not in NOT_IDEMPOTENT,
            openWorldHint=kaggle,
        )
        doc = tools[name].__doc__
        if listed != name:
            doc = f"Old name for {name}, listed because {LEGACY_ENV}=1. Use {name}.\n\n{doc}"
        server.tool(name=listed, title=title, description=doc, annotations=hints)(_as_tool_result(tools[name]))
    return server


def legacy_names_on() -> bool:
    """True when CK_MCP_LEGACY_NAMES=1: the tool names up to 0.3.0 are listed too, next to the new ones."""
    return os.environ.get("CK_MCP_LEGACY_NAMES", "").strip() == "1"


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
