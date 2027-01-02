# Copyright 2026 James Liebel
# Licensed under the Apache License, Version 2.0. See LICENSE.
"""The `ck` command. Thin: parse arguments, call core, print. Never prompts."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import SCHEMA, __version__, core, monitor, pushqueue, render, service
from . import kernels as kernels_mod
from .adapter import KaggleAdapter, OfflineAdapter
from .config import Config, check_slug, load, write_default
from .errors import EXIT_OK, CkError, UsageError
from .store import Store
from .userconf import user_config_path

DESCRIPTION = """\
compkeeper (ck): let your AI agent run your Kaggle competition without burning your submissions.

  Safe by default: ck never goes over the daily limit, never sends the same
  submission twice, checks your file first, and logs everything. `ck submit`
  and `ck fill` only show a plan until you add --yes.

Works with Kaggle (independent tool; not made or endorsed by Kaggle).
Add --json to any command for machine-readable output.
Exit codes: 0 ok, 1 unexpected bug, 2 bad usage, 3 not logged in / not joined, 4 daily limit reached, 5 Kaggle error.
"""


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # plain message + exit code 2, no wall of usage text
        raise UsageError(message, "Run: ck --help", id="usage")


def build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="ck", description=DESCRIPTION, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"compkeeper {__version__}")
    p.add_argument("--json", action="store_true", help="print machine-readable JSON (schema ck/1)")
    p.add_argument("--dir", default=None, help="project folder that holds ck.toml (default: current folder)")
    p.add_argument("--log", help=argparse.SUPPRESS)  # ck service: append output to this file (no console)
    p.add_argument("--tz", help='show times in this zone for this run, e.g. "America/Chicago" or "local"')
    sub = p.add_subparsers(dest="cmd", parser_class=_Parser, metavar="command")

    def add(name, help_, **kw):
        sp = sub.add_parser(name, help=help_, description=help_, **kw)
        sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="print JSON")
        sp.add_argument("--dir", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        sp.add_argument("--tz", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        return sp

    sp = add("submit", "Send ONE guarded submission (shows a plan unless --yes)")
    sp.add_argument("file", nargs="?", help="the file to submit (not needed for notebooks)")
    sp.add_argument("-m", "--message", required=True, help="short description of this submission")
    sp.add_argument("-k", "--kernel", help="code competitions: owner/notebook")
    sp.add_argument("-v", "--version", type=int, help="code competitions: notebook version number")
    sp.add_argument(
        "-f", "--output-file", help="code competitions: file the notebook writes (default: output_file in ck.toml)"
    )
    sp.add_argument("--by", default=os.environ.get("CK_BY", "cli"), help="who is sending this (logged); default 'cli'")
    sp.add_argument("--yes", action="store_true", help="really send it (without this, only a plan is shown)")
    sp.add_argument("--again", action="store_true", help="send even if this same file or notebook was sent before")
    sp.add_argument("--allow-outside", action="store_true", help="allow a file outside the project folder")

    sp = add("fill", "Use today's unused slots from your queue file (shows a plan unless --yes)")
    sp.add_argument("--yes", action="store_true", help="really send them")
    sp.add_argument("--by", default=os.environ.get("CK_BY", "fill"), help="who is sending (logged); default 'fill'")

    sp = add("check", "Check a file against the competition's sample submission (sends nothing)")
    sp.add_argument("file")
    sp.add_argument("--refresh", action="store_true", help="download the sample submission again (it is cached)")
    sp.add_argument("--allow-outside", action="store_true", help="allow a file outside the project folder")

    add("status", "Slots left today, reset time, pending scores, GPU/TPU quota")
    sp = add("profile", "This competition's rules as ck sees them, where each came from, and how to correct them")
    sp.add_argument("--refresh", action="store_true", help="read the rules from Kaggle again (read-only)")
    sp = add("watch", "Watch submissions, notebook runs, quota and deadlines; report each change (Ctrl-C stops)")
    sp.add_argument("--once", action="store_true", help="check one time and exit (for ck service, cron and agents)")
    sp.add_argument("--forever", action="store_true", help="keep checking even when nothing is pending")
    sp.add_argument("--only", help="check only some parts: subs, kernels, quota, deadlines (comma-separated)")
    sp.add_argument("--interval", type=int, help="seconds between checks (default 120, 300 for notebooks; min 60)")
    sp.add_argument("--quiet", action="store_true", help="no desktop or webhook message this time, only the terminal")
    sp.add_argument(
        "--state", action="store_true", help="print the saved state and new alerts (what MCP get_monitor_state gives)"
    )
    sp.add_argument("--since", type=int, help="--state: alerts after this cursor (from the last --state)")
    sp.add_argument("--max-age", type=int, help="--state: check Kaggle first if the state is older (default 900 s)")
    sp.add_argument("--refresh", action="store_true", help="--state: check Kaggle first, however fresh")
    sp.add_argument("--limit", type=int, default=20, help="--state: at most this many alerts (default 20)")
    sp = add("recap", "The day on one screen: slots, new results, best so far, rank change, deadlines")
    sp.add_argument("--no-snap", action="store_true", help="don't read the leaderboard; use the last saved one")
    add("picks", "Suggest your final picks (best by repeat reads, plus a hedge) and say what to click on Kaggle")
    sp = add("subs", "List your submissions and scores")
    sp.add_argument("--status", help="show only these statuses, e.g. pending,failed")
    sp.add_argument("--sort", choices=["date", "score"], default="date", help="newest first or best public score first")
    sp.add_argument("--sync", action="store_true", help="also record newly scored submissions in the history")
    sp.add_argument("--since", help="Only submissions on or after this UTC date (YYYY-MM-DD)")
    sp.add_argument("-n", type=int, default=20, help="how many to show (default 20)")

    lb = add("lb", "Leaderboard history that Kaggle does not keep: 'ck lb snap', 'ck lb history'")
    lb.add_argument("action", choices=["snap", "history"])
    lb.add_argument("--top", type=int, default=10, help="history: compare with the score at rank N (default 10)")
    lb.add_argument("--depth", type=int, default=100, help="snap: how many leaderboard rows to save (default 100)")

    sp = add("log", "Show who submitted what and when (audit trail)")
    sp.add_argument("-n", type=int, default=20)
    sp.add_argument("--by", help="Only rows sent with this --by name")
    sp.add_argument("--since", help="Only rows on or after this UTC date (YYYY-MM-DD)")
    sp = add("export", "Write your saved history to CSV or JSON files")
    sp.add_argument("--format", choices=["csv", "json"], default="csv")
    sp.add_argument("--since", help="Only rows on or after this UTC date (YYYY-MM-DD)")
    sp.add_argument("--out", default="ck-export", help="folder to write into (default ck-export)")
    sp = add("init", "Create ck.toml and the local history for a competition")
    sp.add_argument("competition", nargs="?", help="the competition name from its URL, e.g. titanic")
    sp.add_argument("--force", action="store_true", help="overwrite an existing ck.toml")
    sp.add_argument("--demo", action="store_true", help="a practice folder on invented data (no join, no login)")
    sp.add_argument("--agents", action="store_true", help="add a short note to AGENTS.md so agents here use ck")
    sp.add_argument("--no-agents", action="store_true", help="don't ask about AGENTS.md")
    sp.add_argument("--yes", action="store_true", help="with --agents: add the note to an AGENTS.md that exists")
    sp = add("kernels", "Your notebook runs: status, queue time; logs and outputs fetched when they end")
    sp.add_argument("action", nargs="?", default="list", choices=["list", "track", "untrack", "fetch", "history"])
    sp.add_argument("ref", nargs="?", help="owner/notebook, optionally /vN (track, untrack, fetch, history)")
    sp.add_argument("--no-check", action="store_true", help="list: show what ck saved, without asking Kaggle")
    sp.add_argument("--status", help="list: show only these statuses, e.g. queued,running")
    sp = add(
        "queue",
        "Push notebook folders one by one as GPU/TPU session slots free up; outputs fetched when each run ends",
        epilog=QUEUE_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sp.add_argument("action", nargs="?", default="list", choices=["list", "add", "remove", "run"])
    sp.add_argument("target", nargs="*", help="add: notebook folder(s) with kernel-metadata.json; remove: job id(s)")
    sp.add_argument("--priority", type=int, default=0, help="add: higher goes first (default 0)")
    sp.add_argument(
        "--accelerator",
        choices=["gpu", "tpu", "none"],
        help="add: the session cap it counts against (default: metadata)",
    )
    sp.add_argument("--by", default=os.environ.get("CK_BY", "cli"), help="add: who queued it (logged); default 'cli'")
    sp.add_argument("--allow-outside", action="store_true", help="add: allow a folder outside the project folder")
    sp.add_argument("--yes", action="store_true", help="run: really push (without it: one dry-run pass)")
    sp.add_argument("--once", action="store_true", help="run: one pass, then exit (for ck service, cron and agents)")
    sp.add_argument("--interval", type=int, help="run: seconds between passes (default 600, min 60)")
    sp.add_argument("--max-gpu", type=int, help="run: GPU sessions at once (default: learned cap or user.toml)")
    sp.add_argument("--max-tpu", type=int, help="run: TPU sessions at once (default: learned cap or user.toml)")
    sp.add_argument("--max-cpu", type=int, help="run: CPU sessions at once (default: no limit of ck's own)")
    sp.add_argument("--quiet", action="store_true", help="run: no desktop or webhook messages, only the terminal")
    sp.add_argument("-n", type=int, default=30, help="list: how many jobs to show (default 30)")
    sp = add("doctor", "Check the install, login, joined rules, settings, timer and clock; each with its fix")
    sp.add_argument("--save", action="store_true", help="create user.toml from the template if it doesn't exist")
    sp = add("service", "Run ck watch --once on a timer with your system's scheduler (user scope; plan first)")
    sp.add_argument("action", choices=["install", "uninstall", "status"])
    sp.add_argument("--yes", action="store_true", help="do it (without --yes: show the plan only)")
    sp.add_argument("--interval", type=int, help="seconds between checks (default [watch] interval, 600)")
    add("quota", "GPU and TPU hours left this week, what running sessions hold, your reserve, and the reset")
    add("config", "Every setting, its value and where it came from (ck.toml, user.toml or default)")
    add("demo", "Try compkeeper on invented sample data (no Kaggle account needed)")
    add("mcp", "Run the MCP server so an AI agent can use ck")
    return p


QUEUE_HELP = """\
examples:
  ck queue add notebooks/train-fold0 --priority 5     copy the folder's notebook into the queue
  ck queue add notebooks/tpu-run --accelerator tpu
  ck queue list                                       what waits, what runs, where outputs went
  ck queue run                                        one dry-run pass: shows what it would push
  ck queue run --yes                                  push as slots free up; Ctrl-C stops, state is saved
  ck queue run --yes --once                           one pass (for ck service or cron)
  ck queue remove 3

A queued run counts against the session cap of its accelerator (queued runs hold a slot too). Caps come from
--max-gpu/--max-tpu, else the number in Kaggle's "Maximum batch ... session count" message, else user.toml
([account] gpu_sessions, tpu_sessions). If Kaggle still refuses a push because sessions are full, the job waits
and is tried again later. When a run ends, its log and outputs ([kernels] fetch) land in
.ck/kernels/<owner>__<notebook>/v<N>/. ck never cancels or deletes a run and never submits from the queue.
"""


def _queue_run(ctx: core.Context, a) -> dict:
    """`ck queue run`: print each pass as it happens (with --yes); without --yes, one dry-run pass."""
    tz = ctx.cfg.display_tz

    def report(d: dict) -> None:
        if a.yes and not a.json:
            print(render.queue_pass(d, tz), flush=True)

    limits = pushqueue.caps(ctx, a.max_gpu, a.max_tpu, a.max_cpu)
    return pushqueue.run(ctx, a.yes, a.once, a.interval, limits, report, quiet=a.quiet)


def _queue_ids(a) -> list[int]:
    try:
        return [int(x) for x in a.target]
    except ValueError:
        raise UsageError("ck queue remove takes job numbers.", "See them with: ck queue list") from None


def _queue_add(ctx: core.Context, a) -> dict:
    jobs = [
        pushqueue.add(ctx, f, a.priority, a.accelerator, a.by, from_cli=True, allow_outside=a.allow_outside)
        for f in a.target
    ]
    return jobs[0] if len(jobs) == 1 else {"jobs": jobs}


_QUEUE_EXAMPLES = {"add": "ck queue add notebooks/train-fold0", "remove": "ck queue remove 3"}


def _out(args, command: str, data: dict, text: str, tz: str = "UTC") -> None:
    if args.json:
        print(json.dumps({"schema": SCHEMA, "ok": True, "command": command, **data}, indent=2))
    else:
        print(text)


def make_context(root: Path, adapter=None, flags: dict | None = None) -> core.Context:
    cfg: Config = load(root, flags)
    if adapter is None and cfg.demo:  # practice project: invented data, nothing reaches Kaggle
        from .demo import demo_adapter

        adapter = demo_adapter()
    if adapter is None:
        adapter = OfflineAdapter() if os.environ.get("CK_OFFLINE") == "1" else KaggleAdapter()
    return core.Context(cfg, adapter, Store(cfg.db_path))


def _watch(ctx: core.Context, a) -> dict:
    """`ck watch`: print each change as it comes in; notify per [watch] settings (quiet hours hold them)."""
    if a.state:
        return monitor.view(ctx, a.since, a.max_age, a.refresh, a.limit)
    tz = ctx.cfg.display_tz

    def report(d: dict) -> None:
        text = render.monitor_check(d, tz)
        if text and not a.json:
            print(text, flush=True)
        if (d.get("notified") or {}).get("webhook_ok") is False:
            print("Could not post to the webhook (check the address in your settings).", file=sys.stderr)

    only = monitor.parse_only(a.only)
    return monitor.run(ctx, a.once, a.forever, a.interval, only, report, quiet=a.quiet)


# Every command that works on a competition folder: how to call core with the parsed arguments, and how to
# print the result for people. `--json` prints the same dict instead. To add a command, add a core function,
# a render function, a row here and a subparser in build_parser() (see ARCHITECTURE.md).
COMMANDS = {
    "status": (lambda ctx, a: core.status(ctx), render.status),
    "profile": (lambda ctx, a: core.profile(ctx, a.refresh), render.profile),
    "watch": (_watch, lambda d, tz: render.watch_state(d, tz) if "allowed_now" in d else render.watch(d, tz)),
    "recap": (lambda ctx, a: core.recap(ctx, not a.no_snap), render.recap),
    "picks": (lambda ctx, a: core.picks(ctx), render.picks),
    "subs": (lambda ctx, a: core.subs(ctx, a.sync, a.n, a.since, a.sort, status=a.status), render.subs),
    "lb snap": (lambda ctx, a: core.lb_snap(ctx, a.depth), render.lb_snap),
    "lb history": (lambda ctx, a: core.lb_history(ctx, a.top), render.lb_history),
    "check": (lambda ctx, a: core.check_file(ctx, a.file, True, a.allow_outside, a.refresh), render.check),
    "submit": (
        lambda ctx, a: core.submit(
            ctx,
            a.file,
            a.message,
            a.kernel,
            a.version,
            a.output_file,
            a.by,
            a.yes,
            a.again,
            from_cli=True,
            allow_outside=a.allow_outside,
        ),
        render.submit,
    ),
    "fill": (lambda ctx, a: core.fill(ctx, a.yes, a.by), render.fill),
    "log": (lambda ctx, a: core.log(ctx, a.n, a.by, a.since), render.log),
    "export": (lambda ctx, a: core.export(ctx, a.format, str(Path(a.out)), a.since), render.export),
    "config": (lambda ctx, a: core.config_show(ctx), render.config),
    "quota": (lambda ctx, a: core.quota(ctx), render.quota),
    "service install": (lambda ctx, a: service.install(ctx, a.yes, a.interval), render.service),
    "service uninstall": (lambda ctx, a: service.uninstall(ctx, a.yes), render.service),
    "service status": (lambda ctx, a: service.status(ctx), render.service),
    "kernels": (lambda ctx, a: kernels_mod.listing(ctx, not a.no_check, status=a.status), render.kernels),
    "kernels track": (lambda ctx, a: kernels_mod.track(ctx, a.ref), render.kernels_track),
    "kernels untrack": (lambda ctx, a: kernels_mod.untrack(ctx, a.ref), render.kernels_untrack),
    "kernels fetch": (lambda ctx, a: kernels_mod.fetch(ctx, a.ref), render.kernels_fetch),
    "kernels history": (lambda ctx, a: kernels_mod.history(ctx, a.ref), render.kernels_history),
    "queue list": (lambda ctx, a: pushqueue.listing(ctx, a.n), render.queue_list),
    "queue add": (
        _queue_add,
        lambda d, tz: (
            "\n\n".join(render.queue_add(j, tz) for j in d["jobs"]) if "jobs" in d else render.queue_add(d, tz)
        ),
    ),
    "queue remove": (lambda ctx, a: pushqueue.remove(ctx, _queue_ids(a)), render.queue_remove),
    "queue run": (_queue_run, render.queue_run),
}


def run(args, adapter=None) -> int:
    cmd = args.cmd
    if getattr(args, "dir", None) is None:  # ck mcp started by Claude Code: the project it was opened in
        args.dir = (os.environ.get("CLAUDE_PROJECT_DIR") if cmd == "mcp" else None) or "."
    if cmd is None:
        build_parser().print_help()
        return EXIT_OK
    if cmd == "mcp":
        from .mcp_server import serve

        serve(Path(args.dir), adapter)
        return EXIT_OK
    if cmd == "demo":
        return _demo(args)
    if cmd == "init":
        return _init(args, adapter)
    if cmd == "doctor":
        return _doctor(args, adapter)

    name = f"{cmd} {args.action}" if cmd in ("lb", "service", "queue") else cmd
    if cmd == "queue" and args.action in ("add", "remove") and not args.target:
        what = "a notebook folder" if args.action == "add" else "a job number"
        raise UsageError(f"ck queue {args.action} needs {what}.", f"Example: {_QUEUE_EXAMPLES[args.action]}")
    if cmd == "queue" and args.action in ("list", "run") and args.target:
        raise UsageError(f"ck queue {args.action} takes no folder or job number.", "Run: ck queue --help")
    if cmd == "kernels" and args.action != "list":
        if args.status is not None:
            raise UsageError("--status is only for listing notebook runs.", "Try: ck kernels --status queued,running")
        if not args.ref:
            raise UsageError(
                f"ck kernels {args.action} needs a notebook.", f"Example: ck kernels {args.action} alice/my-notebook"
            )
        name = f"kernels {args.action}"
    call, show = COMMANDS[name]
    ctx = make_context(Path(args.dir), adapter, _flags(args))
    try:
        d = call(ctx, args)
        text = show(d, ctx.cfg.display_tz)
        if ctx.cfg.demo and name in ("submit", "fill"):  # nobody should think a real submit happened
            d["demo"] = True
            text = "DEMO folder: only the invented Kaggle is used, nothing reaches kaggle.com.\n" + text
        _out(args, name, d, text)
        if d.get("ok") is False:  # `ck check` found problems
            return UsageError.exit_code
        if d.get("error"):  # `ck fill` stopped part way
            return d["error"]["exit"]
        return EXIT_OK
    finally:
        ctx.store.close()


def _doctor(args, adapter) -> int:
    from . import doctor

    try:
        ctx = make_context(Path(args.dir), adapter, _flags(args))
    except UsageError as e:
        if e.id != "usage.no_config":
            raise
        ctx = None
    d = doctor.run(ctx, args.save)
    _out(args, "doctor", d, render.doctor(d, ctx.cfg.display_tz if ctx else "UTC"))
    return 1 if d["status"] == "fail" else EXIT_OK


def _flags(args) -> dict:
    """Settings given on the command line for this run (they win over ck.toml and user.toml)."""
    flags = {"display_tz": getattr(args, "tz", None)}
    if getattr(args, "interval", None):
        flags["watch.interval"] = max(60, args.interval)
    return flags


AGENTS_START, AGENTS_END = "<!-- compkeeper -->", "<!-- /compkeeper -->"
AGENTS_NOTE = f"""{AGENTS_START}
## Kaggle submissions (compkeeper)

This folder is a Kaggle competition set up with compkeeper (`ck`).

- Submit with `ck submit FILE -m "what changed"`. It shows a plan first. Add `--yes` only after the person says so.
  Don't use `kaggle competitions submit` here.
- Start with `ck recap`. `ck watch --state --json` says what changed and whether a submit or GPU run is OK now.
- Don't edit ck.toml. The reserve and allow_submit lines are the person's.
- Every ck error has a `fix` line. Do that.
{AGENTS_END}
"""


def agents_note(root: Path, append: bool) -> dict:
    """Add the note to AGENTS.md: create the file if missing; add to an existing one only when asked (append)."""
    path = root / "AGENTS.md"
    if not path.exists():
        path.write_text(AGENTS_NOTE, encoding="utf-8", newline="\n")
        return {"agents_md": str(path), "agents_note": "created"}
    text = path.read_text(encoding="utf-8", errors="replace")
    if AGENTS_START in text:
        return {"agents_md": str(path), "agents_note": "already there"}
    if not append:
        return {"agents_md": str(path), "agents_note": "not added (AGENTS.md exists): ck init --agents --yes adds it"}
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(("\n" if text.endswith("\n") else "\n\n") + AGENTS_NOTE)
    return {"agents_md": str(path), "agents_note": "added"}


def _ask_agents(args) -> bool:
    if args.agents:
        return True
    if args.no_agents or args.json or not sys.stdin.isatty():
        return False
    try:
        answer = input("Add a short note to AGENTS.md so coding agents in this folder submit through ck? [y/N] ")
    except EOFError:  # Windows reports NUL as a terminal, so isatty() can't rule out an empty stdin
        print()
        return False
    return answer.strip().lower() in ("y", "yes")


STAR_TIP = "Like ck? A star helps: https://github.com/James-Liebel/compkeeper"


def _stdout_is_tty() -> bool:
    return sys.stdout.isatty()


def _maybe_star_tip(args) -> None:
    """After the first successful ck init, once ever, print one line asking for a star. Never in JSON, when output
    isn't a terminal, in CI, or with CK_NO_TIPS=1. Remembered by a marker file next to user.toml."""
    if args.json or os.environ.get("CK_NO_TIPS") or os.environ.get("CI") or not _stdout_is_tty():
        return
    marker = user_config_path().parent / "star_tip_shown"
    if marker.exists():
        return
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("1\n", encoding="utf-8")
    except OSError:  # can't remember it, so don't show it
        return
    print(STAR_TIP)


def _init_demo(args, root: Path) -> int:
    from .config import TEMPLATE
    from .demo import build_demo

    cfg_path = root / "ck.toml"
    root.mkdir(parents=True, exist_ok=True)
    text = TEMPLATE.format(competition="example-comp", output_file="submission.csv")
    text = "demo = true  # practice project on invented data: nothing reaches Kaggle\n" + text
    cfg_path.write_text(text + "\n[kernels]\ndiscover = true\n", encoding="utf-8")
    build_demo(root).store.close()  # a few days of invented leaderboard history
    example = root / "preds_example.csv"  # matches the invented sample (id,label x 100), so check/submit can be tried
    if not example.exists():
        rows = "".join(f"{i},0.5\n" for i in range(1, 101))
        example.write_text("id,label\n" + rows, encoding="utf-8", newline="\n")
    extra = agents_note(root, args.yes) if _ask_agents(args) else {}
    out = {"config": str(cfg_path), "demo": True, "example_file": str(example), **extra}
    text = (
        f"Practice folder ready: {root} (invented competition 'example-comp', no Kaggle calls).\n"
        "Try: ck status, ck recap, ck kernels, ck quota, ck watch --state,\n"
        "     ck check preds_example.csv, ck submit preds_example.csv -m test   (plan only),\n"
        "     ck submit -k alice/demo-notebook -v 1 -m test   (plan only; --yes sends to the invented Kaggle)\n"
        "MCP: ck mcp --dir " + str(root) + (f"\nAGENTS.md: {extra['agents_note']}" if extra else "")
    )
    _out(args, "init", out, text)
    return EXIT_OK


def _init(args, adapter) -> int:
    root = Path(args.dir).resolve()
    cfg_path = root / "ck.toml"
    if not args.competition and not args.demo:
        raise UsageError(
            "ck init needs the competition name.", "Example: ck init titanic (or ck init --demo to practice)"
        )
    slug = "example-comp" if args.demo else check_slug(args.competition.rstrip("/").split("/")[-1], "ck init")
    if cfg_path.exists() and not args.force:
        raise UsageError(
            "ck.toml already exists here.", "Edit it, or run: ck init " + slug + " --force", id="usage.exists"
        )
    if args.demo:
        return _init_demo(args, root)
    cfg = Config(competition=slug, root=root)
    ctx = core.Context(cfg, adapter or KaggleAdapter(), Store(":memory:"))  # nothing on disk until it worked
    try:
        info = core.init_check(ctx)  # login + joined check happens before we write anything
        facts = ctx.store.get_facts(slug)
    finally:
        ctx.store.close()
    write_default(root, slug, info["output_file"])
    store = Store(cfg.db_path)
    try:
        if facts:
            taken = facts.pop("taken_utc")
            store.put_facts(slug, taken, facts)
    finally:
        store.close()
    p = info["profile"]
    text = (
        f"Ready: {info['title']} ({slug}). Daily limit: {info['daily_limit'] or 'unknown'}.\n"
        f"Kind: {render.KIND_LABELS.get(p['kind'], p['kind'])}. Scores: {render.DIRECTION_LABELS[p['direction']]}. "
        f"Final picks: {p['picks']}.\n"
        f"Wrote {cfg_path} and {cfg.db_path}"
        + (f" (notebook output file: {info['output_file']})" if info["code_competition"] else "")
        + ".\n"
        + "".join(f"Note: {n}\n" for n in p["notes"])
        + "Next: ck status   (ck profile shows every rule ck detected)"
    )
    extra = agents_note(root, args.yes) if _ask_agents(args) else {}
    if extra:
        text += f"\nAGENTS.md: {extra['agents_note']}"
    _out(args, "init", {**info, "config": str(cfg_path), "state_db": str(cfg.db_path), **extra}, text)
    _maybe_star_tip(args)
    return EXIT_OK


def _demo(args) -> int:
    from .demo import build_demo

    ctx = build_demo()
    try:
        tz = "UTC"
        s, h, p = core.status(ctx), core.lb_history(ctx, 5), core.submit(ctx, None, "demo", "alice/demo-notebook", 1)
        (ctx.cfg.root / "fill_queue.txt").write_text(
            "-k alice/demo-notebook -v 1 | sample baseline\n", encoding="utf-8"
        )
        f = core.fill(ctx)
        if args.json:
            print(
                json.dumps(
                    {
                        "schema": SCHEMA,
                        "ok": True,
                        "command": "demo",
                        "status": s,
                        "lb_history": h,
                        "submit_plan": p,
                        "fill_plan": f,
                    },
                    indent=2,
                )
            )
        else:
            print("DEMO: invented competition 'example-comp'. No Kaggle account is used.\n")
            print("$ ck status\n" + render.status(s, tz) + "\n")
            print("$ ck lb history --top 5\n" + render.lb_history(h, tz) + "\n")
            print(
                "$ ck submit -k alice/demo-notebook -v 1 -m demo     (no --yes: plan only)\n"
                + render.submit(p, tz)
                + "\n"
            )
            print("$ ck fill     (no --yes: plan only)\n" + render.fill(f, tz) + "\n")
            print("Next: ck init <your-competition>")
    finally:
        ctx.store.close()
    return EXIT_OK


def _safe_console() -> None:
    """Team names can be any language. On a console that can't show a character (Windows cp1252, a plain
    pipe), print a ? instead of crashing."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(errors="replace")
            except (OSError, ValueError):
                pass


LOG_MAX = 1_000_000


def _run_logged(args, adapter) -> int:
    """For the scheduler: no console, so output goes to a small log file (the old one is kept as .1)."""
    import contextlib
    from datetime import UTC, datetime

    log = Path(args.log)
    log.parent.mkdir(parents=True, exist_ok=True)
    if log.is_file() and log.stat().st_size > LOG_MAX:
        log.replace(log.with_name(log.name + ".1"))
    with open(log, "a", encoding="utf-8") as f, contextlib.redirect_stdout(f), contextlib.redirect_stderr(f):
        print(f"-- {datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S')} UTC", flush=True)
        try:
            return run(args, adapter)
        except CkError as e:
            print(f"Error: {e.message}\nFix: {e.fix}")
            return e.exit_code


def main(argv=None, adapter=None) -> int:
    args = None
    _safe_console()
    try:
        args = build_parser().parse_args(argv)
        if os.environ.get("CK_JSON") == "1":  # agents and CI: JSON without passing --json every time
            args.json = True
        if getattr(args, "log", None):
            return _run_logged(args, adapter)
        return run(args, adapter)
    except CkError as e:
        as_json = os.environ.get("CK_JSON") == "1" or "--json" in (argv or sys.argv[1:])
        if args is not None and getattr(args, "json", False) or as_json:
            print(json.dumps({"schema": SCHEMA, "ok": False, "error": e.to_dict()}, indent=2))
        else:
            print(f"Error: {e.message}", file=sys.stderr)
            if e.fix:
                print(f"Fix: {e.fix}", file=sys.stderr)
        return e.exit_code
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return 130
    except Exception as e:  # never show a traceback to a first-time user
        print(
            f"Unexpected problem: {e}\nFix: please report it at https://github.com/James-Liebel/compkeeper/issues "
            "(include the command you ran).",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
