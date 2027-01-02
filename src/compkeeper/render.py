# Copyright 2026 James Liebel
# Licensed under the Apache License, Version 2.0. See LICENSE.
"""Plain-text output for people. One small function per command."""

from __future__ import annotations

from .timeutil import countdown, human_delta, parse_iso, show


def _score(x) -> str:
    return "-" if x is None else f"{x:.5f}".rstrip("0").rstrip(".")


def status(d: dict, tz: str) -> str:
    lines = [f"Competition: {d['competition']}"]
    if d["phase"] == "late":
        lines.append("The competition has ended. Kaggle still scores late submissions, but they are not ranked.")
    elif d["phase"] == "closed":
        lines.append("The competition has closed: it takes no more submissions.")
    if d["lifetime_cap_reached"]:
        lines.append(f"Lifetime cap reached: {d['total_submissions']} submissions in total, and Kaggle allows no more.")
    lines += [
        f"Submissions today: {d['used_today']} of {d['daily_limit']} used (reserve {d['reserve']})",
        f"Slots ck can use now: {d['slots_usable_now']}",
        f"Daily count resets at 00:00 UTC ({show(parse_iso(d['reset_utc']), tz)}), "
        f"in {human_delta(d['seconds_to_reset'])}",
        f"Scores still pending: {d['pending_scores']}",
    ]
    if d["slots_usable_now"] == 0 and d["reserve"] >= d["daily_limit"]:
        lines.append(
            f"Reserve {d['reserve']} covers the whole daily limit ({d['daily_limit']}), "
            "so ck won't send. Lower reserve in ck.toml to use a slot."
        )
    q = d["quota"]
    if q:
        lines.append(
            f"GPU quota left: {q['gpu_left_hours']}h of {q['gpu_total_hours']}h"
            f"   TPU: {q['tpu_left_hours']}h of {q['tpu_total_hours']}h"
            + (f"   (refreshes {show(parse_iso(q['refresh_utc']), tz)})" if q["refresh_utc"] else "")
        )
    else:
        lines.append("GPU/TPU quota: not available")
    if d["last_lb_snapshot_utc"]:
        lines.append(f"Last leaderboard snapshot: {human_delta(d['last_lb_snapshot_age_seconds'])} ago")
    else:
        lines.append("Last leaderboard snapshot: none yet. Run: ck lb snap")
    if not d["allow_submit"]:
        lines.append("Submitting is OFF (allow_submit = false in ck.toml): read-only mode.")
    return "\n".join(lines)


def subs(d: dict, tz: str) -> str:
    if not d["submissions"]:
        return "No submissions yet."
    lines = [f"{'time (' + tz + ')':<22}{'status':<10}{'public':<10}{'private':<10}message"]
    for s in d["submissions"]:
        why = f"  [{s['error'].splitlines()[0][:80]}]" if s["outcome"] in ("failed", "replaced") and s["error"] else ""
        lines.append(
            f"{show(parse_iso(s['date_utc']), tz):<22}{s['outcome']:<10}{_score(s['public_score']):<10}"
            f"{_score(s['private_score']):<10}{s['description']}{why}"
        )
    lines.append(f"({len(d['submissions'])} of {d['total']} shown)")
    if d["best"]:
        b = d["best"]
        lines.append(
            f"Best public score: {_score(b['public_score'])} ({b['description']}, "
            f"{show(parse_iso(b['date_utc']), tz)}); {DIRECTION_LABELS[d['direction']]}"
        )
    if d["synced"]:
        lines.append(f"Recorded {d['new_events']} new scored submission(s).")
        for r in d["reconciled"]:
            lines.append(f"Earlier interrupted submit '{r['message']}': {r['result']}")
    return "\n".join(lines)


def lb_snap(d: dict, tz: str) -> str:
    if not d["rows_saved"]:
        return d["note"]
    if not d["new_snapshot"]:
        return "A snapshot for this minute already exists; nothing new saved."
    out = f"Saved leaderboard snapshot ({d['rows_saved']} rows). Top score {_score(d['top_score'])}."
    if d["your_rank"]:
        out += f" You: rank {d['your_rank']}, score {_score(d['your_score'])}."
    if d["benchmark_rows_skipped"]:
        out += f"\nSkipped {d['benchmark_rows_skipped']} host benchmark row(s) (named like a file); they are not teams."
    if d["note"]:
        out += "\n" + d["note"]
    return out


def lb_history(d: dict, tz: str) -> str:
    if not d["snapshots"]:
        return "No snapshots yet. Run: ck lb snap   (run it daily; Kaggle keeps no leaderboard history)"
    n = d["top_n"]
    lines = [f"{'time (' + tz + ')':<22}{'rank':<6}{'you':<10}{'top 1':<10}{'gap':<10}{'top ' + str(n):<10}gap"]
    for s in d["snapshots"]:
        lines.append(
            f"{show(parse_iso(s['taken_utc']), tz):<22}{s['your_rank'] or '-':<6}{_score(s['your_score']):<10}"
            f"{_score(s['top1_score']):<10}{_score(s['gap_to_top1']):<10}{_score(s['topn_score']):<10}"
            f"{_score(s['gap_to_topn'])}"
        )
    lines.append(d["gap_note"])
    return "\n".join(lines)


def check(d: dict, tz: str) -> str:
    if d["ok"]:
        return f"OK: {d['file']} looks like a valid submission." + "".join(f"\n  Note: {n}" for n in d["notes"])
    return f"PROBLEM with {d['file']}:" + "".join(f"\n  - {p}" for p in d["problems"]) + f"\n  Fix: {d['fix']}"


def submit(d: dict, tz: str) -> str:
    head = (
        f"{d['target']}  ->  {d['competition']}\n  message: {d['message']}\n"
        f"  slots today: {d['used_today']} of {d['daily_limit']} used, reserve {d['reserve']}, "
        f"{d['slots_left_after']} left after this one"
    )
    if d.get("late_note"):
        head += f"\n  {d['late_note']}"
    for n in d["check"]["notes"]:
        head += f"\n  note: {n}"
    r = d["result"]
    if r == "dry_run":
        blocked = d.get("blocked")
        extra = (
            f"\n  BLOCKED: {blocked['message']}" + (f"\n  Fix: {blocked['fix']}" if blocked.get("fix") else "")
            if blocked
            else ""
        )
        return head + "\nDRY RUN: nothing was sent." + extra + f"\n{d['next']}"
    if r == "sent":
        return head + f"\nSENT (ref {d['ref']}). Check the score later with: ck subs --sync"
    return head + f"\nSKIPPED: already sent earlier ({d['reason']}). Nothing new was sent."


def fill(d: dict, tz: str) -> str:
    mode = "DRY RUN (nothing is sent without --yes)" if d["dry_run"] else "LIVE"
    lines = [
        f"ck fill: {mode}. Slots usable now: {d['slots_usable_now']} "
        f"({d['used_today']} of {d['daily_limit']} used, reserve {d['reserve']})"
    ]
    if d.get("late_note"):
        lines.append("  " + d["late_note"])
    for e in d["entries"]:
        what = {
            "send": "would send" if d["dry_run"] else (e.get("result") or "send"),
            "skip": "skip",
            "failed": "FAILED",
        }[e["action"]]
        reason = f"  ({e['reason']})" if e.get("reason") else ""
        lines.append(f"  line {e['line']:<3}{what:<11}{e['target']} | {e['message']}{reason}")
    if not d["entries"]:
        lines.append("  The queue is empty. Add lines like: preds/day1.csv | day 1 baseline")
    lines.append(f"Sent {d['sent']}." if not d["dry_run"] else f"{d['planned']} would be sent. Run: ck fill --yes")
    if d["error"]:
        lines.append(f"Stopped: {d['error']['message']}\n  Fix: {d['error']['fix']}")
    return "\n".join(lines)


def log(d: dict, tz: str) -> str:
    if not d["events"]:
        filters = d.get("filters")
        if filters:
            shown = " ".join(f"--{k} {v}" for k, v in filters.items() if v is not None)
            if filters.get("since") and filters.get("by"):
                return f"No submissions match {shown}. Try without one of the filters, or widen --since."
            if filters.get("since"):
                return f"No submissions match {shown}. Try an earlier date."
            return f"No submissions match {shown}. Try another name, or drop --by."
        return "No submissions recorded by ck yet."
    lines = [f"{'time (' + tz + ')':<22}{'result':<9}{'by':<12}what"]
    for e in d["events"]:
        what = f"{e['target'] or ''} | {e['message']}" + (f"  [{e['detail']}]" if e["detail"] else "")
        lines.append(f"{show(parse_iso(e['time_utc']), tz):<22}{e['result']:<9}{(e['by'] or '-'):<12}{what}")
    return "\n".join(lines)


def export(d: dict, tz: str) -> str:
    return (
        "Wrote:\n"
        + "\n".join("  " + f for f in d["files"])
        + "\nRows: "
        + ", ".join(f"{k}={v}" for k, v in d["rows"].items())
    )


KIND_LABELS = {
    "file": "file upload",
    "notebook": "notebook (code competition)",
    "simulation": "simulation (agents play games, ranked by rating)",
    "no_leaderboard": "no leaderboard (judged, or a write-up)",
}
DIRECTION_LABELS = {"higher": "higher is better", "lower": "lower is better", "unknown": "unknown"}
SOURCES_NOTE = (
    "Sources: ck.toml = your setting, api = Kaggle's competition details, page = the competition's pages, "
    "leaderboard = the order of the leaderboard, default = ck's default."
)


def _when(text: str | None, tz: str) -> str:
    return show(parse_iso(text), tz) if text else "-"


def profile(d: dict, tz: str) -> str:
    p = d["profile"]
    src = p["source"]
    late = {None: "not closed yet", True: "yes (scored, not ranked)", False: "no"}[p["late_submissions"]]
    rows = [
        ("kind", KIND_LABELS.get(p["kind"], p["kind"]), "kind"),
        (
            "scores",
            DIRECTION_LABELS[p["direction"]] + (" (ratings)" if p["score_kind"] == "rating" else ""),
            "direction",
        ),
        ("metric", p["metric"] or "-", "metric"),
        ("daily limit", p["daily_limit"] or "unknown", "daily_limit"),
        ("lifetime cap", p["lifetime_cap"] or "-", "lifetime_cap"),
        ("final picks", p["picks"], "picks"),
        ("team size", p["team_size"] or "unknown", "team_size"),
        ("final deadline", _when(p["final_deadline"], tz), "final_deadline"),
        ("merger deadline", _when(p["merger_deadline"], tz), "merger_deadline"),
        ("entry deadline", _when(p["entry_deadline"], tz), "entry_deadline"),
        ("late submissions", late, "late_submissions"),
    ]
    if p["kind"] == "notebook":
        out = p["output_file"] + (" (written by Kaggle's API)" if p["inference_api"] else "")
        limits = ", ".join(
            f"{k.upper()} {v // 60}h" if v % 60 == 0 else f"{k.upper()} {v}m" for k, v in p["runtime_limit_min"].items()
        )
        rows += [
            ("output file", f"{out}; ck sends {d['output_file_sent']}", "output_file"),
            ("run-time limit", limits or "-", "runtime_limit_min"),
            ("internet", {None: "-", False: "must be off", True: "allowed"}[p["internet"]], "internet"),
        ]
    else:
        rows += [
            ("sample file", p["sample"] or "none", "sample"),
            ("file types", "any" if "*" in p["file_types"] else " ".join(p["file_types"]), "file_types"),
        ]
    lines = [f"{d['competition']}: {p['title']}"]
    for label, value, key in rows:
        lines.append(f"  {label:<17}{str(value):<50} ({src.get(key, 'default')})")
    if p["notes"]:
        lines.append("Notes:")
        lines += [f"  - {n}" for n in p["notes"]]
    lines.append(SOURCES_NOTE)
    lines.append('To correct a value, add it under [profile] in ck.toml, for example: direction = "lower"')
    lines.append("Settings you can put there: " + ", ".join(d["overrides"]) + ".")
    lines.append("Read the competition's rules again: ck profile --refresh")
    return "\n".join(lines)


def watch_check(d: dict, tz: str) -> str:
    """One check of `ck watch`, as it happens."""
    if "error" in d:
        return f"Kaggle did not answer ({d['error']['message']}). Trying again in {d['next_check_s']}s."
    lines = [f"{show(parse_iso(d['checked_utc']), tz)}  {e['text']}" for e in d["events"]]
    if d["first_check"]:
        lines.append("First check: ck noted the results you already have and will report new ones.")
    if d.get("next_check_s"):
        lines.append(f"{d['pending']} still pending. Next check in {human_delta(d['next_check_s'])}. Ctrl-C stops.")
    return "\n".join(lines)


def watch(d: dict, tz: str) -> str:
    """The summary when `ck watch` ends (each result was already printed as it came in)."""
    if d["stopped"]:
        head = "Stopped."
    elif d["pending"] == 0:
        head = "Nothing is pending."
    else:
        head = f"{d['pending']} still pending."
    found = len(d["events"])
    tail = f" {found} new result(s) in {d['checks']} check(s)." if d["checks"] else ""
    if not found and d["checks"] == 1 and d["pending"] == 0 and not d["first_check"]:
        tail = " No new results since the last check."
    return head + tail


def recap(d: dict, tz: str) -> str:
    """`ck recap`: the day on one screen."""
    since = (
        "in the last 24 hours" if d["first_recap"] else f"since your last recap ({show(parse_iso(d['since_utc']), tz)})"
    )
    lines = [
        f"{d['competition']}: recap {show(parse_iso(d['taken_utc']), tz)}",
        f"Slots today: {d['used_today']} of {d['daily_limit']} used, {d['slots_usable_now']} usable now"
        f" (reserve {d['reserve']}); reset in {human_delta(d['seconds_to_reset'])}",
        f"New results {since}: {len(d['new_results']) or 'none'}",
    ]
    for s in d["new_results"]:
        if s["outcome"] == "scored":
            what = f"{_score(s['public_score'])}"
        else:
            what = s["outcome"] + (f" ({s['error'].splitlines()[0][:60]})" if s["error"] else "")
        lines.append(f"  {show(parse_iso(s['date_utc']), tz):<22}{what:<14}{s['description']}")
    if d["pending"]:
        lines.append(f"Still scoring: {d['pending']}   (ck watch waits for them)")
    if d["best"]:
        b = d["best"]
        lines.append(
            f"Best so far: {_score(b['public_score'])} ({b['description']}); {DIRECTION_LABELS[d['direction']]}"
        )
    elif d["direction"] == "unknown" and d["kind"] != "no_leaderboard":
        lines.append("Best so far: unknown, because ck can't tell if higher or lower is better (see ck profile).")
    if d["rank"] is not None:
        move = ""
        if d["rank_change"]:
            move = f", up {d['rank_change']}" if d["rank_change"] > 0 else f", down {-d['rank_change']}"
        elif d["rank_change"] == 0:
            move = ", no change"
        lines.append(f"Rank: {d['rank']}{move} (leaderboard of {show(parse_iso(d['rank_taken_utc']), tz)})")
    same: dict[str, list[dict]] = {}  # deadlines at the same moment share a line
    for dl in d["deadlines"]:
        same.setdefault(dl["utc"][:16], []).append(dl)
    for group in same.values():
        names = [dl["name"] for dl in group]
        names = (", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else names[0]).capitalize()
        when = f"{show(parse_iso(group[0]['utc']), tz)}, in {countdown(group[0]['seconds_left'])}"
        lines.append(f"{names} deadline{'s' if len(group) > 1 else ''}: {when}")
    lines += d["notes"]
    return "\n".join(lines)


def picks(d: dict, tz: str) -> str:
    """`ck picks`: what to choose for the final score, and how."""
    if not d["suggested"]:
        return d["note"]
    lines = [
        f"Final picks for {d['competition']}: Kaggle lets you choose {d['picks_allowed']}. "
        f"Scores: {DIRECTION_LABELS[d['direction']]}."
    ]
    for i, s in enumerate(d["suggested"], 1):
        reads = f"mean of {s['reads']} reads, spread {_score(s['spread'])}" if s["reads"] > 1 else "1 read"
        mark = "  (already selected)" if s["selected_now"] else ""
        lines.append(
            f"{i}. '{s['description']}' {show(parse_iso(s['date_utc']), tz)}: {_score(s['mean'])} ({reads}){mark}"
        )
        lines.append(f"   why: {s['why']}")
    if d["noise_band"]:
        lines.append(
            f"Score noise seen in repeat reads: up to {_score(d['noise_band'])}. Gaps smaller than that may be luck."
        )
    if d["note"]:
        lines.append(d["note"])
    if d["ended"]:
        lines.append("The competition has ended, so Kaggle no longer lets you change the final picks.")
    elif d["already_selected"]:
        lines.append("These are already your selected submissions. Nothing to do.")
    else:
        lines.append(d["how_to_select"])
    return "\n".join(lines)


def config(d: dict, tz: str) -> str:
    """`ck config`: every setting with its value and source."""
    user = d["user_toml"] + ("" if d["user_toml_exists"] else "  (not created yet: ck doctor --save)")
    lines = [f"ck.toml:   {d['ck_toml']}", f"user.toml: {user}", f"state:     {d['state_dir']}", ""]
    width = max(len(r["key"]) for r in d["settings"]) + 2
    for r in d["settings"]:
        value = r["value"]
        if value is None:
            value = "unknown" if r["key"] in d["unknown"] else "none"
        if isinstance(value, list):
            value = ", ".join(value)
        lines.append(f"{r['key']:<{width}}{str(value):<34} ({r['source']})")
    if d["unknown"]:
        lines.append("")
        lines.append("ck can't read these from Kaggle, so they show as unknown: " + ", ".join(d["unknown"]) + ".")
        lines.append("Set them once in user.toml (ck doctor says how).")
    lines.append(
        "Sources: flag > ck.toml > user.toml > default. Quota reserves and daily_submissions take the strictest."
    )
    return "\n".join(lines)


def _h(x) -> str:
    return f"{x:.1f}".rstrip("0").rstrip(".") + "h"


def quota(d: dict, tz: str) -> str:
    """`ck quota`."""
    if not d["available"]:
        return d["note"]
    lines = []
    for acc in ("gpu", "tpu"):
        a = d[acc]
        if not a["total_hours"]:
            lines.append(f"{acc.upper()}: none this week")
            continue
        held = f", {_h(a['held_hours'])} held by running or queued sessions" if a["held_hours"] else ""
        lines.append(
            f"{acc.upper()}: {_h(a['used_hours'])} used{held}, {_h(a['left_hours'])} left of {_h(a['total_hours'])}"
        )
        if a["reserve_hours"]:
            lines.append(f"     your reserve is {_h(a['reserve_hours'])}, so {_h(a['usable_hours'])} usable")
        if a["low"]:
            lines.append(f"     LOW: under {_h(d['alert_margin_hours'])} usable")
        if a["runs_out_before_reset"]:
            lines.append(
                f"     at this week's pace it runs out in about {_h(a['lasts_hours_at_this_pace'])}, before the reset"
            )
        if a["by_notebook"]:
            lines.append("     this week: " + ", ".join(f"{r['ref']} {_h(r['hours'])}" for r in a["by_notebook"][:5]))
    if d["refresh_utc"]:
        when = parse_iso(d["refresh_utc"])
        lines.append(
            f"Resets {show(when, 'UTC')}"
            + (f" ({show(when, tz)})" if tz.upper() != "UTC" else "")
            + f", in {countdown(d['seconds_to_refresh'])}"
        )
    return "\n".join(lines)


def _kernel_time(k: dict) -> str:
    if k["queued_for_s"] is not None:
        return f"queued about {human_delta(k['queued_for_s'])}"
    if k["running_for_s"] is not None:
        return f"running about {human_delta(k['running_for_s'])}"
    if k["runtime_s"]:
        return f"ran {human_delta(k['runtime_s'])}"
    return "-"


def _kernel_line(k: dict) -> str:
    extra = []
    if k["errors"]:
        extra.append(f"{k['errors']} error line(s)")
    if k["secrets"]:
        extra.append(f"{k['secrets']} secret(s) masked")
    tail = f"  [{', '.join(extra)}]" if extra else ""
    name = f"{k['ref']} v{k['version']}"
    return (
        f"{name:<44}{k['status']:<10}{(k['accelerator'] or '-'):<5}{_kernel_time(k):<24}{k['fetched_dir'] or '-'}{tail}"
    )


def kernels(d: dict, tz: str) -> str:
    """`ck kernels`."""
    lines = [show_alert(a, tz) for a in d["alerts"]]
    if d["discovered"]:
        lines.append("Found recent runs of yours: " + ", ".join(d["discovered"]))
    if not d["kernels"]:
        lines.append("No matching notebook runs. Track one with: ck kernels track owner/notebook")
        return "\n".join(lines)
    lines.append(f"{'notebook':<44}{'status':<10}{'acc':<5}{'time':<24}fetched")
    lines += [_kernel_line(k) for k in d["kernels"]]
    if d["total"] > len(d["kernels"]):
        lines.append(f"({len(d['kernels'])} of {d['total']} shown)")
    lines.append(d["note"])
    return "\n".join(lines)


def kernels_track(d: dict, tz: str) -> str:
    return d["note"] or f"Tracking {d['ref']} v{d['version']}. ck kernels shows it; ck watch tells you when it ends."


def kernels_untrack(d: dict, tz: str) -> str:
    return (
        f"Stopped tracking {d['ref']} ({d['untracked']} version(s)). Its history stays: ck kernels history {d['ref']}"
    )


def kernels_fetch(d: dict, tz: str) -> str:
    k = d["kernel"]
    lines = [show_alert(a, tz) for a in d["alerts"]]
    lines.append(f"Fetched {k['ref']} v{k['version']} ({k['status']}) into {k['fetched_dir']}")
    if k["errors"]:
        lines.append(f"{k['errors']} error line(s) in the log; see log.txt there.")
    return "\n".join(lines)


def kernels_history(d: dict, tz: str) -> str:
    if not d["versions"]:
        return f"ck hasn't seen any version of {d['ref']} yet. Track it with: ck kernels track {d['ref']}"
    lines = [f"{d['ref']}: {len(d['versions'])} version(s) ck has seen (Kaggle keeps no list)"]
    for k in d["versions"]:
        ended = show(parse_iso(k["ended_utc"]), tz) if k["ended_utc"] else "-"
        lines.append(f"  v{k['version']:<5}{k['status']:<10}{_kernel_time(k):<24}ended {ended}")
    return "\n".join(lines)


def show_alert(a: dict, tz: str) -> str:
    return f"{show(parse_iso(a['time_utc']), tz)}  {a['text']}"


def monitor_check(d: dict, tz: str) -> str:
    """One `ck watch` check: each new alert, then what's still going (only when something is)."""
    if "error" in d:
        e = d["error"]
        return f"{e['message']} Next check in {human_delta(d['next_check_s'])}."
    lines = [show_alert(a, tz) for a in d["alerts"]]
    going = []
    if d["pending"]:
        going.append(f"{d['pending']} submission(s) scoring")
    if d["active_kernels"]:
        going.append(f"{d['active_kernels']} notebook run(s) queued or running")
    if going and d.get("next_check_s"):
        lines.append(f"{', '.join(going)}; next check in {human_delta(d['next_check_s'])}")
    held = (d.get("notified") or {}).get("held")
    if held and (d.get("notified") or {}).get("quiet"):
        lines.append(f"(quiet hours: {held} notification(s) held for later)")
    return "\n".join(lines)


def watch_state(d: dict, tz: str) -> str:
    """`ck watch --state`: the saved state, what's allowed now, and alerts after the cursor."""
    age = "checked just now" if d["checked_now"] else f"saved {human_delta(d['age_s'])} ago"
    s, al = d["slots"], d["allowed_now"]
    lines = [f"{d['competition']}: state as of {show(parse_iso(d['as_of']), tz)} ({age})"]
    sub = "yes" if al["submit"]["ok"] else f"no ({al['submit']['why_not']})"
    lines.append(f"Submit now: {sub}  slots {s['used_today']}/{s['daily_limit']} used, {s['usable_now']} usable")
    for acc in ("gpu", "tpu"):
        p = al["push"][acc]
        hours = "?" if p["hours_usable"] is None else f"{p['hours_usable']:g}h"
        ok = "yes" if p["ok"] else f"no ({p['why_not']})"
        lines.append(
            f"{acc.upper()} run now: {ok}  {hours} usable, {p['sessions_free']}/{p['session_cap']} sessions free"
        )
    if d["pending_submissions"]:
        lines.append(f"Scoring: {d['pending_submissions']}")
    for k in d["kernels_active"]:
        lines.append(f"Notebook: {k['ref']} v{k['version']} {k['status']}")
    lines += [show_alert(a, tz) for a in d["alerts"]]
    lines.append(
        f"cursor {d['cursor']}" + (" (more: ck watch --state --since " + str(d["cursor"]) + ")" if d["more"] else "")
    )
    return "\n".join(lines)


def service(d: dict, tz: str) -> str:
    """`ck service install|uninstall|status`."""
    every = f"every {d['interval_s'] // 60} min"
    if d.get("cron"):
        return "\n".join(
            [
                "No systemd user session here, so add this line to your crontab yourself (crontab -e):",
                "  " + d["cron"],
            ]
        )
    if d["action"] == "status":
        lines = [f"{d['name']}: {'installed' if d['installed'] else 'not installed'} ({d['where']})"]
        if d["last_check_utc"]:
            lines.append(f"Last check: {show(parse_iso(d['last_check_utc']), tz)}")
        if d["log_tail"]:
            lines.append(f"Log ({d['log']}):")
            lines += ["  " + ln for ln in d["log_tail"]]
        if not d["installed"]:
            lines.append("Install with: ck service install --yes")
        return "\n".join(lines)
    verb = d["action"]
    if not d["done"]:
        lines = [f"Plan ({d['platform']}, your user only, nothing system-wide):"]
        if verb == "install":
            lines.append(f"  run: {' '.join(d['command'])}")
            lines.append(f"  {every}")
        for f in d["files"]:
            lines.append(f"  {'write' if verb == 'install' else 'remove'} {f['path']}  (sha256 {f['sha256'][:12]})")
            if verb == "install":
                lines += ["    | " + ln for ln in f["content"].rstrip("\n").splitlines()]
        for c in d[verb]:
            lines.append("  then: " + " ".join(c))
        lines.append(f"Nothing changed yet. To do it: ck service {verb} --yes")
        return "\n".join(lines)
    if verb == "install":
        return (
            f"Installed {d['name']}: ck watch --once {every}. Alerts follow your [watch] settings.\n"
            "See it: ck service status. Remove it: ck service uninstall --yes"
        )
    return f"Removed {d['name']}." + (f" Deleted {', '.join(d['removed'])}." if d.get("removed") else "")


def doctor(d: dict, tz: str) -> str:
    """`ck doctor`: one line per check, the fix under anything that isn't ok."""
    mark = {"ok": "ok  ", "warn": "warn", "fail": "FAIL"}
    lines = []
    for c in d["checks"]:
        lines.append(f"{mark[c['status']]}  {c['check']}: {c['detail']}")
        if c["status"] != "ok" and c["fix"]:
            lines.append(f"      fix: {c['fix']}")
    summary = {"ok": "All good.", "warn": "Works, with the warnings above.", "fail": "Fix the FAIL lines first."}
    lines.append(summary[d["status"]])
    return "\n".join(lines)


def _queue_line(j: dict) -> str:
    state = j["state"]
    if state == "pushed" and j.get("kaggle_status"):
        state = j["kaggle_status"]
    elif state == "ended":
        state = j["result"] or "ended"
    name = f"{j['ref']}" + (f" v{j['version']}" if j["version"] else "")
    prio = str(j["priority"]) if j["priority"] else "-"
    tail = j.get("fetched_dir") or j.get("note") or ""
    return f"{j['id']:<5}{name:<40}{state:<10}{j['accelerator']:<5}{prio:<6}{tail}"


def queue_list(d: dict, tz: str) -> str:
    """`ck queue list`."""
    if not d["jobs"]:
        return "The push queue is empty. Add a notebook folder with: ck queue add <folder>"
    lines = [f"{'id':<5}{'notebook':<40}{'state':<10}{'acc':<5}{'prio':<6}outputs / note"]
    lines += [_queue_line(j) for j in d["jobs"]]
    c = d["counts"]
    lines.append(
        f"{c['waiting']} waiting, {c['pushing'] + c['pushed']} on Kaggle, {c['ended']} ended, {c['failed']} failed."
    )
    if len(d["jobs"]) < d["total"]:
        lines.append(f"({len(d['jobs'])} of {d['total']} shown)")
    for acc, h in d["holds"].items():
        lines.append(f"{acc.upper()} on hold until {show(parse_iso(h['until']), tz)}: {h['why']}")
    if d["runner_last_pass_utc"]:
        lines.append(f"Last push pass: {show(parse_iso(d['runner_last_pass_utc']), tz)}")
    elif d["counts"]["waiting"]:
        lines.append("Start pushing with: ck queue run --yes   (without --yes it only shows the plan)")
    return "\n".join(lines)


def queue_add(d: dict, tz: str) -> str:
    j = d["job"]
    where = "first in line" if not d["ahead"] else f"{d['ahead']} {j['accelerator'].upper()} job(s) ahead"
    return (
        f"Queued job {j['id']}: {j['ref']} ({j['accelerator'].upper()}, priority {j['priority']}, {where}).\n"
        f"ck pushes its copy in {j['copy']}; later edits to {j['folder']} don't change it.\n"
        "Push with: ck queue run --yes"
    )


def queue_remove(d: dict, tz: str) -> str:
    lines = [f"Removed job {r['id']} ({r['ref']}, was {r['state']})." for r in d["removed"]]
    return "\n".join(lines + d["notes"])


def queue_pass(d: dict, tz: str) -> str:
    """One `ck queue run` pass."""
    if "error" in d:
        return f"{d['error']['message']} Next pass in {human_delta(d['next_pass_s'])}."
    lines = [show_alert(a, tz) for a in d["alerts"]]
    for e in d["ended"]:
        if e["result"] == "held":
            lines.append(f"Job {e['id']} ({e['ref']}): Kaggle didn't start it (sessions full); it waits again.")
    for s in d["settled"]:
        lines.append(f"Job {s['id']} ({s['ref']}): unclear push settled, now {s['result']}.")
    for p in d["pushed"]:
        lines.append(f"Pushed job {p['id']}: {p['ref']} v{p['version']} ({p['accelerator'].upper()}).")
    for p in d["would_push"]:
        lines.append(f"Would push job {p['id']}: {p['ref']} ({p['accelerator'].upper()}).")
    for f in d["failed"]:
        lines.append(f"Job {f['id']} ({f['ref']}) failed: {f['why']}")
    seen = set()
    for h in d["held"]:
        if h["accelerator"] not in seen:
            seen.add(h["accelerator"])
            n = sum(1 for x in d["held"] if x["accelerator"] == h["accelerator"])
            lines.append(f"Waiting ({n} {h['accelerator'].upper()}): {h['why']}")
    busy = [
        f"{acc.upper()} {s['active']}/{s['cap']}" if s["cap"] is not None else f"{acc.upper()} {s['active']}"
        for acc, s in d["sessions"].items()
        if s["active"] or acc != "cpu"
    ]
    status = f"Sessions: {', '.join(busy)}. Queue: {d['waiting']} waiting, {d['active']} on Kaggle."
    if d["dry_run"]:
        status += " Dry run: nothing was pushed. Add --yes to push."
    elif d.get("next_pass_s"):
        status += f" Next pass in {human_delta(d['next_pass_s'])}."
    lines.append(f"{show(parse_iso(d['checked_utc']), tz)}  {status}")
    return "\n".join(lines)


def queue_run(d: dict, tz: str) -> str:
    """The summary when `ck queue run` ends (each pass was already printed)."""
    if d["dry_run"]:
        return queue_pass(d["last"], tz) if d["last"] else ""
    ended = [e for e in d["ended"] if e["result"] != "held"]
    head = "Stopped. The queue is saved; run ck queue run --yes again to carry on." if d["stopped"] else "Queue done."
    if not d["stopped"] and (d["waiting"] or d["active"]):
        head = f"After {d['passes']} pass(es): {d['waiting']} waiting, {d['active']} on Kaggle."
    return f"{head} Pushed {len(d['pushed'])}, ended {len(ended)}, failed {len(d['failed'])}."
