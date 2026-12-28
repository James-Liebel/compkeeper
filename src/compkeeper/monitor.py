# Copyright 2026 James Liebel
# Licensed under the Apache License, Version 2.0. See LICENSE.
"""The monitor behind `ck watch`, `ck service` and the MCP `get_monitor_state` tool.

One check reads Kaggle once for each part (submissions and slots, notebook runs, quota every 30 minutes, deadlines
from what's already known), logs each new thing as an alert event exactly once, and caches the state in .ck. Agents
read that cache (monitor_view) without any Kaggle call while it's fresh, and page through alerts with a cursor.

Notifications go out only for the alert types in [watch] notify, and are held during quiet hours, then sent as
one digest. Reads Kaggle only; never submits, pushes, cancels or deletes.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta

from . import kernels as kernels_mod
from . import notify, userconf
from .adapter import post_webhook
from .core import (
    ALERT_KIND,
    WATCH_DEFAULT_INTERVAL,
    WATCH_MAX_INTERVAL,
    WATCH_MIN_INTERVAL,
    WATCH_NOTEBOOK_INTERVAL,
    Context,
    live_state,
    record_alert,
    watch_check,
)
from .errors import ApiError, UsageError
from .lock import try_lock
from .timeutil import human_delta, in_zone, iso, parse_iso

PARTS = ("subs", "kernels", "quota", "deadlines")
QUOTA_EVERY = timedelta(minutes=30)
DEADLINE_WINDOWS_H = (48, 24, 3)
DEFAULT_MAX_AGE = 900  # seconds a cached state counts as fresh for monitor_view
HELD_MAX = 50


def _since(ctx: Context, key: str) -> float | None:
    last = ctx.store.get_state(key)
    return (ctx.now() - parse_iso(last)).total_seconds() if last else None


def parse_only(text: str | None) -> tuple[str, ...]:
    if not text:
        return PARTS
    parts = tuple(p.strip() for p in text.split(",") if p.strip())
    bad = [p for p in parts if p not in PARTS]
    if bad:
        raise UsageError(f"--only doesn't know {', '.join(bad)}.", f"Use any of: {', '.join(PARTS)}")
    return parts


# ---------------------------------------------------------------------------
# one check
# ---------------------------------------------------------------------------
def check(ctx: Context, only: tuple[str, ...] = PARTS) -> dict:
    """One pass. Returns the new alerts (already logged), what's still pending, and the cached state."""
    now = ctx.now()
    alerts: list[dict] = []
    since_quota = _since(ctx, "quota_checked_utc")
    quota_due = "quota" in only and (since_quota is None or since_quota >= QUOTA_EVERY.total_seconds())
    pending = 0
    if {"subs", "deadlines"} & set(only) or quota_due:
        st, items = live_state(ctx, with_quota=quota_due)
        pending = len(st["pending_submissions"])
        if "subs" in only:
            for e in watch_check(ctx, items)["events"]:
                kind = {"scored": "scored", "failed": "failed", "replaced": "replaced"}.get(e["outcome"], "done")
                data = {"ref": e["ref"], "new_best": e["new_best"], "public_score": e["public_score"]}
                alerts.append(record_alert(ctx, f"submission.{kind}", f"{e['ref']}:{e['outcome']}", e["text"], data))
    if quota_due:
        ctx.store.put_state("quota_checked_utc", iso(now), iso(now))
    if "kernels" in only:
        alerts += kernels_mod.check(ctx)["alerts"]
    st = ctx.store.get_state("state") or {}
    if "quota" in only:
        alerts += _quota_alerts(ctx, st.get("quota"))
    if "deadlines" in only:
        alerts += _deadline_alerts(ctx, st)
    active = kernels_mod.active_sessions(ctx)
    ctx.store.put_state("monitor_last_check_utc", iso(now), iso(now))
    return {
        "competition": ctx.cfg.competition,
        "checked_utc": iso(now),
        "alerts": [a for a in alerts if a],
        "pending": pending,
        "pending_submissions": st.get("pending_submissions", []),
        "active_kernels": sum(active.values()),
        "only": list(only),
    }


def _reserve(ctx: Context, acc: str) -> float:
    return float(ctx.cfg.get(f"quota.reserve_{acc}_h"))


def _quota_alerts(ctx: Context, q: dict | None) -> list[dict]:
    if not q:
        return []
    out = []
    week = q.get("refresh_utc") or "?"
    last_week = ctx.store.get_state("quota_week")
    if last_week and last_week != week and q.get("refresh_utc"):
        out.append(record_alert(ctx, "quota.reset", week, "The weekly GPU and TPU quota reset."))
    ctx.store.put_state("quota_week", week, iso(ctx.now()))
    margin = float(ctx.cfg.get("quota.alert_margin_h"))
    for acc in ("gpu", "tpu"):
        total = q.get(f"{acc}_total_hours") or 0
        usable = max(0.0, (q.get(f"{acc}_left_hours") or 0) - _reserve(ctx, acc))
        if total and usable < margin:
            text = f"{acc.upper()} quota low: {usable:.1f}h usable this week"
            if _reserve(ctx, acc):
                text += f" after your {_reserve(ctx, acc):g}h reserve"
            out.append(record_alert(ctx, "quota.low", f"{acc}:{week}", text + ".", {"accelerator": acc}))
    return out


def _deadline_alerts(ctx: Context, st: dict) -> list[dict]:
    out = []
    for d in st.get("deadlines") or []:
        left = d["seconds_left"] - int((ctx.now() - parse_iso(st["checked_utc"])).total_seconds())
        crossed = [h for h in DEADLINE_WINDOWS_H if 0 < left <= h * 3600]
        if not crossed:
            continue
        h = min(crossed)
        text = f"{d['name']} deadline in {human_delta(left)} ({d['utc']} UTC)."
        if d["name"] == "Final":
            text += " Pick your final submissions on Kaggle's Submissions page; ck picks suggests two."
        elif d["name"] == "Entry":
            text += " Join and accept the rules before then, or you can't submit at all."
        out.append(record_alert(ctx, "deadline", f"{d['name']}:{d['utc']}:{h}", text, {"deadline": d["name"]}))
    return out


# ---------------------------------------------------------------------------
# notifications
# ---------------------------------------------------------------------------
def _undelivered(ctx: Context, first: list[dict]) -> list[dict]:
    """Every alert logged since the last delivery, whichever command logged it (ck kernels, ck watch --state and
    the MCP tools log alerts too, but only ck watch and ck service notify). Kept apart from "seen": an alert is
    seen once when it is logged, and delivered once here."""
    cursor = ctx.store.get_state("notified_cursor")
    if cursor is None:  # first delivery in this folder: start from this check's alerts, not from old history
        ids = [a["id"] for a in first if a.get("id")]
        cursor = min(ids) - 1 if ids else ctx.store.last_event_id()
    rows = ctx.store.events_after(int(cursor), (ALERT_KIND,), ctx.cfg.competition, 500)
    if rows:
        ctx.store.put_state("notified_cursor", rows[-1]["id"], iso(ctx.now()))
    elif ctx.store.get_state("notified_cursor") is None:
        ctx.store.put_state("notified_cursor", int(cursor), iso(ctx.now()))
    return [{"id": r["id"], **r["data"]} for r in rows]


def deliver(
    ctx: Context,
    alerts: list[dict] | None = None,
    desktop: Callable[[str], bool] | None = None,
    webhook: Callable[[str, str], bool] | None = None,
    skip: bool = False,
) -> dict:
    """Send the alerts [watch] notify asks for, unless it's quiet hours: then hold them for one digest later.
    Sends every alert not delivered yet (`alerts` only seeds the very first cursor). skip: mark them delivered."""
    desktop = desktop or notify.desktop
    webhook = webhook or post_webhook
    pending = _undelivered(ctx, alerts or [])
    if skip:
        return {"sent": 0, "held": 0, "quiet": False, "skipped": len(pending)}
    notify_list = list(ctx.cfg.get("watch.notify"))
    wanted = [a for a in pending if userconf.wants(notify_list, a["type"])]
    held = ctx.store.get_state("held_alerts") or []
    local = in_zone(ctx.now(), "local")  # quiet hours are about your night, so the computer's own clock
    quiet = userconf.in_quiet_hours(ctx.cfg.get("watch.quiet_hours"), local.hour * 60 + local.minute)
    now = iso(ctx.now())
    if quiet:
        if wanted:
            held = (held + [a["text"] for a in wanted])[-HELD_MAX:]
            ctx.store.put_state("held_alerts", held, now)
        return {"sent": 0, "held": len(held), "quiet": True}
    lines = [a["text"] for a in wanted]
    if held:
        lines = [f"While quiet hours were on ({len(held)}):", *held, *(["Since then:", *lines] if lines else [])]
        ctx.store.put_state("held_alerts", [], now)
    if not lines:
        return {"sent": 0, "held": 0, "quiet": False}
    message = f"{ctx.cfg.competition}: " + ("\n".join(lines) if len(lines) > 1 else lines[0])
    ok_webhook = None
    if ctx.cfg.watch_desktop:
        desktop(message)
    if ctx.cfg.watch_webhook:
        ok_webhook = webhook(ctx.cfg.watch_webhook, message)
    return {"sent": len(lines), "held": 0, "quiet": False, "webhook_ok": ok_webhook}


# ---------------------------------------------------------------------------
# the loop
# ---------------------------------------------------------------------------
def run(
    ctx: Context,
    once: bool = False,
    forever: bool = False,
    interval: int | None = None,
    only: tuple[str, ...] = PARTS,
    report: Callable[[dict], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    max_checks: int | None = None,
    quiet: bool = False,
    send: dict | None = None,
) -> dict:
    """Check until nothing is pending (no submission scoring, no tracked run queued or running), or once, or
    forever. One watcher per project: a second one exits at once (with --once) or says another is running."""
    report = report or (lambda d: None)
    send = send or {}
    with try_lock(ctx.cfg.state_dir / "watch.lock") as got:
        if not got:
            if once:
                return {**_summary(ctx, 0, [], None, False), "skipped": "another ck watch is running for this folder"}
            raise UsageError(
                "Another ck watch is already running for this folder.",
                "Let that one report, or stop it first (Ctrl-C in its window, or ck service uninstall).",
                id="usage.watch_running",
            )
        if interval is None:
            if forever:
                interval = int(ctx.cfg.get("watch.interval"))
            else:
                notebook = ctx.profile().kind == "notebook"
                interval = WATCH_NOTEBOOK_INTERVAL if notebook else WATCH_DEFAULT_INTERVAL
        base = max(WATCH_MIN_INTERVAL, interval)
        wait, checks, alerts, last, stopped = base, 0, [], None, False
        try:
            while True:
                try:
                    last = check(ctx, only)
                except ApiError as e:
                    if once or (e.definite and e.status != 429):
                        raise
                    wait = min(wait * 2, max(WATCH_MAX_INTERVAL, base))
                    report({"error": e.to_dict(), "next_check_s": wait})
                    sleep(wait)
                    continue
                checks += 1
                alerts += last["alerts"]
                last["notified"] = deliver(ctx, last["alerts"], skip=quiet, **send)
                idle = last["pending"] == 0 and last["active_kernels"] == 0
                done = once or (idle and not forever) or (max_checks is not None and checks >= max_checks)
                if forever:
                    wait = base
                else:
                    wait = base if last["alerts"] else min(int(wait * 1.5), WATCH_MAX_INTERVAL)
                last["next_check_s"] = None if done else wait
                report(last)
                if done:
                    break
                sleep(wait)
        except KeyboardInterrupt:
            stopped = True
        return _summary(ctx, checks, alerts, last, stopped)


def _summary(ctx: Context, checks: int, alerts: list[dict], last: dict | None, stopped: bool) -> dict:
    events = [a for a in alerts if a["type"].startswith("submission.")]
    return {
        "competition": ctx.cfg.competition,
        "checks": checks,
        "alerts": alerts,
        "events": events,
        "pending": last["pending"] if last else None,
        "pending_submissions": last["pending_submissions"] if last else [],
        "active_kernels": last["active_kernels"] if last else None,
        "first_check": False,
        "stopped": stopped,
    }


# ---------------------------------------------------------------------------
# what agents read: cached state, alerts since a cursor, what's allowed now
# ---------------------------------------------------------------------------
def allowed_now(ctx: Context, st: dict) -> dict:
    """Can I submit? Can I start a GPU/TPU run? From the cached state; no Kaggle call."""
    slots = st.get("slots") or {}
    submit = {
        "ok": False,
        "usable": slots.get("usable_now", 0),
        "next_reset_utc": slots.get("reset_utc"),
        "why_not": None,
        "id": None,
    }
    if not ctx.cfg.allow_submit:
        submit.update(why_not="allow_submit = false in ck.toml (read-only project).", id="submit.off")
    elif st.get("phase") == "closed":
        submit.update(why_not="The competition no longer takes submissions.", id="submit.closed")
    elif submit["usable"] <= 0:
        bound = slots.get("bound_by", "team")
        ids = {"reserve": "limit.reserve", "you": "limit.yours", "lifetime": "limit.lifetime"}
        submit.update(
            why_not=f"No usable slot until {slots.get('reset_utc')} (bound by: {bound}).",
            id=ids.get(bound, "limit.daily"),
        )
    else:
        submit["ok"] = True
    q = st.get("quota") or {}
    active = kernels_mod.active_sessions(ctx)
    push = {"cpu": {"ok": True}}
    for acc in ("gpu", "tpu"):
        learned = ctx.store.get_state(f"learned.{acc}_sessions")
        cap = int(learned if learned is not None else ctx.cfg.get(f"account.{acc}_sessions"))
        free = max(0, cap - active.get(acc, 0))
        hours = max(0.0, (q.get(f"{acc}_left_hours") or 0) - _reserve(ctx, acc)) if q else None
        why = None
        if hours is not None and hours <= 0:
            why = f"No usable {acc.upper()} hours left this week (after your reserve)."
        elif free <= 0:
            why = f"All {cap} {acc.upper()} session(s) busy (queued runs count)."
        push[acc] = {
            "ok": why is None,
            "hours_usable": None if hours is None else round(hours, 2),
            "sessions_free": free,
            "session_cap": cap,
            "cap_from": "Kaggle's message" if learned is not None else "user.toml or default",
            "why_not": why,
        }
    final = st.get("final_deadline_utc")
    return {
        "submit": submit,
        "push": push,
        "final_deadline_utc": final,
        "final_picks_open": bool(final and st.get("phase") == "open"),
        "as_of": st.get("checked_utc"),
    }


def view(ctx: Context, since: int | None = None, max_age: int | None = None, refresh: bool = False, limit: int = 20):
    """`ck watch --state` and the MCP get_monitor_state tool. Fresh cache: no Kaggle call. Otherwise one check."""
    limit = max(1, min(int(limit), 100))
    max_age = DEFAULT_MAX_AGE if max_age is None else max(0, int(max_age))
    st = ctx.store.get_state("state")
    age = int((ctx.now() - parse_iso(st["checked_utc"])).total_seconds()) if st else None
    checked_now = False
    if refresh or st is None or age is None or age > max_age or st.get("stale"):
        check(ctx)
        st, age, checked_now = ctx.store.get_state("state"), 0, True
    cursor = int(since or 0)
    if since is None:  # first call: the newest alerts, then page forward with the cursor
        newest = ctx.store.db.execute(
            "SELECT id FROM events WHERE kind=? AND competition=? ORDER BY id DESC LIMIT 1 OFFSET ?",
            (ALERT_KIND, ctx.cfg.competition, limit),
        ).fetchone()
        cursor = newest["id"] if newest else 0
    rows = ctx.store.events_after(cursor, (ALERT_KIND,), ctx.cfg.competition, limit + 1)
    more = len(rows) > limit
    rows = rows[:limit]
    alerts = [{"id": r["id"], "time_utc": r["ts_utc"], **r["data"]} for r in rows]
    for a in alerts:  # keep the payload small: last log lines and secret lists stay in `ck kernels`
        a.pop("last_lines", None)
        a.pop("secrets", None)
    active = ctx.store.db.execute(
        "SELECT ref, version, status, accelerator FROM kernels WHERE tracked=1 AND status IN ('queued','running')"
        " ORDER BY first_seen_utc LIMIT 10"
    ).fetchall()
    slots = st.get("slots") or {}
    return {
        "competition": ctx.cfg.competition,
        "as_of": st.get("checked_utc"),
        "age_s": age,
        "fresh": age is not None and age <= max_age,
        "checked_now": checked_now,
        "phase": st.get("phase"),
        "slots": {k: slots.get(k) for k in ("used_today", "daily_limit", "usable_now", "bound_by", "reset_utc")},
        "pending_submissions": len(st.get("pending_submissions") or []),
        "kernels_active": [dict(r) for r in active],
        "quota": st.get("quota"),
        "deadlines": (st.get("deadlines") or [])[:3],
        "allowed_now": allowed_now(ctx, st),
        "alerts": alerts,
        "cursor": alerts[-1]["id"] if alerts else max(cursor, 0),
        "more": more,
        "watcher_last_check_utc": ctx.store.get_state("monitor_last_check_utc"),
    }
