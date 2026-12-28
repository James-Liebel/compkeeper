# Copyright 2026 James Liebel
# Licensed under the Apache License, Version 2.0. See LICENSE.
"""The `ck` command. Thin: parse arguments, call core, print. Never prompts."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import SCHEMA, __version__, core, notify, render
from .adapter import KaggleAdapter, post_webhook
from .config import Config, load, write_default
from .errors import EXIT_OK, CkError, UsageError
from .store import Store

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
        raise UsageError(message, "Run: ck --help")


def build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="ck", description=DESCRIPTION, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"compkeeper {__version__}")
    p.add_argument("--json", action="store_true", help="print machine-readable JSON (schema ck/1)")
    p.add_argument("--dir", default=".", help="project folder that holds ck.toml (default: current folder)")
    sub = p.add_subparsers(dest="cmd", parser_class=_Parser, metavar="command")

    def add(name, help_, **kw):
        sp = sub.add_parser(name, help=help_, description=help_, **kw)
        sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="print JSON")
        sp.add_argument("--dir", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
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
    sp = add("watch", "Wait for pending submissions to score, then report each result (Ctrl-C stops)")
    sp.add_argument("--once", action="store_true", help="check one time and exit (for cron jobs and agents)")
    sp.add_argument("--interval", type=int, help="seconds between checks (default 120, 300 for notebooks; min 60)")
    sp.add_argument("--quiet", action="store_true", help="no desktop or webhook message this time, only the terminal")
    sp = add("recap", "The day on one screen: slots, new results, best so far, rank change, deadlines")
    sp.add_argument("--no-snap", action="store_true", help="don't read the leaderboard; use the last saved one")
    add("picks", "Suggest your final picks (best by repeat reads, plus a hedge) and say what to click on Kaggle")
    sp = add("subs", "List your submissions and scores")
    sp.add_argument("--sync", action="store_true", help="also record newly scored submissions in the history")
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
    sp.add_argument("--out", default="ck-export", help="folder to write into (default ck-export)")
    sp = add("init", "Create ck.toml and the local history for a competition")
    sp.add_argument("competition", help="the competition name from its URL, e.g. titanic")
    sp.add_argument("--force", action="store_true", help="overwrite an existing ck.toml")
    add("demo", "Try compkeeper on invented sample data (no Kaggle account needed)")
    add("mcp", "Run the MCP server so an AI agent can use ck")
    return p


def _out(args, command: str, data: dict, text: str, tz: str = "UTC") -> None:
    if args.json:
        print(json.dumps({"schema": SCHEMA, "ok": True, "command": command, **data}, indent=2))
    else:
        print(text)


def make_context(root: Path, adapter=None) -> core.Context:
    cfg: Config = load(root)
    return core.Context(cfg, adapter or KaggleAdapter(), Store(cfg.db_path))


def _watch(ctx: core.Context, a) -> dict:
    """`ck watch`: print each result as it comes in, and pass it on to the desktop and webhook if ck.toml says so."""
    tz = ctx.cfg.display_tz

    def report(d: dict) -> None:
        text = render.watch_check(d, tz)
        if text and not a.json:
            print(text, flush=True)
        events = d.get("events") or []
        if events and not a.quiet:
            message = "\n".join(f"{ctx.cfg.competition}: {e['text']}" for e in events)
            if ctx.cfg.watch_desktop:
                notify.desktop(message)
            if ctx.cfg.watch_webhook and not post_webhook(ctx.cfg.watch_webhook, message):
                print("Could not post to the webhook in ck.toml (check the address).", file=sys.stderr)

    return core.watch(ctx, a.once, a.interval, report)


# Every command that works on a competition folder: how to call core with the parsed arguments, and how to
# print the result for people. `--json` prints the same dict instead. To add a command, add a core function,
# a render function, a row here and a subparser in build_parser() (see ARCHITECTURE.md).
COMMANDS = {
    "status": (lambda ctx, a: core.status(ctx), render.status),
    "profile": (lambda ctx, a: core.profile(ctx, a.refresh), render.profile),
    "watch": (_watch, render.watch),
    "recap": (lambda ctx, a: core.recap(ctx, not a.no_snap), render.recap),
    "picks": (lambda ctx, a: core.picks(ctx), render.picks),
    "subs": (lambda ctx, a: core.subs(ctx, a.sync, a.n), render.subs),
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
    "export": (lambda ctx, a: core.export(ctx, a.format, str(Path(a.out))), render.export),
}


def run(args, adapter=None) -> int:
    cmd = args.cmd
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

    name = f"lb {args.action}" if cmd == "lb" else cmd
    call, show = COMMANDS[name]
    ctx = make_context(Path(args.dir), adapter)
    try:
        d = call(ctx, args)
        _out(args, name, d, show(d, ctx.cfg.display_tz))
        if d.get("ok") is False:  # `ck check` found problems
            return UsageError.exit_code
        if d.get("error"):  # `ck fill` stopped part way
            return d["error"]["exit"]
        return EXIT_OK
    finally:
        ctx.store.close()


def _init(args, adapter) -> int:
    slug = args.competition.rstrip("/").split("/")[-1].lower()  # Kaggle names are lowercase
    root = Path(args.dir).resolve()
    cfg_path = root / "ck.toml"
    if cfg_path.exists() and not args.force:
        raise UsageError("ck.toml already exists here.", "Edit it, or run: ck init " + slug + " --force")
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
    _out(args, "init", {**info, "config": str(cfg_path), "state_db": str(cfg.db_path)}, text)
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


def main(argv=None, adapter=None) -> int:
    args = None
    _safe_console()
    try:
        args = build_parser().parse_args(argv)
        return run(args, adapter)
    except CkError as e:
        if args is not None and getattr(args, "json", False) or "--json" in (argv or sys.argv[1:]):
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
