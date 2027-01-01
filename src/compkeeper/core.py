# Copyright 2026 James Liebel
# Licensed under the Apache License, Version 2.0. See LICENSE.
"""The commands as plain functions: they take a Context and return a dict.

The CLI and the MCP server both call these, so they behave identically.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import time
import uuid
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import profile as profile_mod
from . import queue as queue_mod
from .adapter import Adapter, CompInfo, Sample, Submission, rank_rows
from .config import Config
from .errors import ApiError, AuthError, CkError, LimitError, UsageError
from .fileshape import disagreement, read_shape
from .lock import file_lock
from .profile import Profile
from .store import Store
from .timeutil import iso, next_reset, parse_iso, utc_day, utcnow

PROFILE_MAX_AGE = timedelta(days=7)  # the cached competition facts are read again after this


@dataclass
class Context:
    cfg: Config
    adapter: Adapter
    store: Store
    now: Callable = utcnow
    cache: dict = field(default_factory=dict)

    def info(self) -> CompInfo:
        """Competition info, fetched once per command."""
        if "info" not in self.cache:
            self.cache["info"] = self.adapter.comp_info(self.cfg.competition)
        return self.cache["info"]

    def profile(self, refresh: bool = False, fetch: bool = True) -> Profile:
        """The competition profile: cached facts + the [profile] table of ck.toml.

        The facts are read from Kaggle at `ck init`, with refresh=True, or when they are a week old.
        fetch=False never touches the network (commands that only read the local history use it).
        """
        if "profile" in self.cache and not refresh:
            return self.cache["profile"]
        facts = self.store.get_facts(self.cfg.competition)
        old = facts is None or self.now() - parse_iso(facts["taken_utc"]) > PROFILE_MAX_AGE
        if fetch and (refresh or old):
            try:
                facts = _gather_facts(self)
            except CkError:
                if facts is None or refresh:
                    raise
                # keep using the older facts; the guards read live counts anyway
        p = profile_mod.build(self.cfg.competition, facts or {}, self.cfg.profile, iso(self.now()))
        if facts is not None:
            self.cache["profile"] = p
        return p


def _info_dict(info: CompInfo) -> dict:
    def when(x):
        return iso(x) if x else None

    return {
        "title": info.title,
        "deadline": when(info.deadline),
        "merger_deadline": when(info.merger_deadline),
        "entry_deadline": when(info.entry_deadline),
        "max_daily": info.max_daily,
        "team_size": info.team_size,
        "metric": info.metric,
        "code_only": info.code_only,
        "submissions_disabled": info.submissions_disabled,
        "tags": list(info.tags),
    }


def _gather_facts(ctx: Context) -> dict:
    """Read what the profile needs from Kaggle (read-only) and cache it. Only the competition details are required."""
    slug = ctx.cfg.competition
    info = ctx.info()
    problems: list[str] = []

    def soft(what: str, fn, default):
        try:
            return fn()
        except CkError as e:
            problems.append(f"Could not read the {what} ({e.message}); ck used defaults for what depends on it.")
            return default

    files = soft("data file list", lambda: ctx.adapter.data_files(slug), None)
    pages = soft("competition pages", lambda: ctx.adapter.pages(slug), {})
    board = soft("leaderboard", lambda: [(r.team_name, r.score) for r in ctx.adapter.leaderboard(slug, 100)], None)
    facts = profile_mod.facts_from(_info_dict(info), files, pages, board)
    facts["problems"] = problems
    now = iso(ctx.now())
    ctx.store.put_facts(slug, now, facts)
    return {**facts, "taken_utc": now}


def _short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()[:16]


# ---------------------------------------------------------------------------
# init / status / subs
# ---------------------------------------------------------------------------
def init_check(ctx: Context) -> dict:
    """Used by `ck init`: confirm login, that the competition exists and that you joined it, then read its rules."""
    info = ctx.info()
    if not info.joined:
        raise AuthError(
            f"You have not joined '{info.slug}' yet.",
            f"Open https://www.kaggle.com/competitions/{info.slug}, click 'Join Competition', "
            f"then run: ck init {info.slug}",
            id="auth.not_joined",
        )
    p = ctx.profile(refresh=True)
    return {
        "competition": info.slug,
        "title": info.title,
        "daily_limit": info.max_daily,
        "code_competition": info.code_only,
        "output_file": p.output_file,
        "profile": p.to_dict(),
    }


def profile(ctx: Context, refresh: bool = False) -> dict:
    """`ck profile`: what ck knows about this competition's rules, where each value came from, how to change it."""
    p = ctx.profile(refresh=refresh).to_dict()
    if p["kind"] == "notebook" and ctx.cfg.output_file != p["output_file"]:
        p["notes"].append(
            f'ck.toml sends output_file = "{ctx.cfg.output_file}", but the competition asks for {p["output_file"]}. '
            "Change output_file in ck.toml if your notebook writes the file the competition asks for."
        )
    return {
        "competition": ctx.cfg.competition,
        "profile": p,
        "output_file_sent": ctx.cfg.output_file,
        "overrides": dict(profile_mod.OVERRIDES),
        "refreshed": refresh,
    }


# ---------------------------------------------------------------------------
# one state: status, recap, watch and the MCP get_monitor_state all read it, so their numbers can't disagree
# ---------------------------------------------------------------------------
def usable_slots(limit: int, used: int, remaining_now: int, reserve: int, own_cap, lifetime: bool) -> tuple[int, str]:
    """What ck may still send today, and what bounds it: the strictest of the team's daily limit, your own cap
    (daily_submissions in user.toml), what Kaggle allows right now, and the reserve."""
    caps = [(limit - used - reserve, "reserve" if reserve else "team")]
    if own_cap is not None:
        caps.append((own_cap - used - reserve, "you"))
    caps.append((remaining_now, "lifetime" if lifetime else "team"))
    n, bound = min(caps, key=lambda c: c[0])
    return max(0, n), bound


ALERT_KIND = "alert"  # events of this kind are the monitor's feed; their id is the `since` cursor


def record_alert(ctx: Context, type_: str, key: str, text: str, data: dict | None = None) -> dict | None:
    """Log one alert, once per key (two runs or two machines never report the same thing twice).
    Returns the alert, or None if it was already logged."""
    alert = {"type": type_, "text": text, **(data or {})}
    now = iso(ctx.now())
    event_id = ctx.store.add_event(now, ALERT_KIND, ctx.cfg.competition, alert, f"{type_}:{key}")
    if not event_id:
        return None
    return {"id": event_id, "time_utc": now, **alert}  # this insert's own id, even with two writers


def slots_view(lim, reserve: int, now, own_cap=None) -> dict:
    """Today's slots from Kaggle's live numbers, after the reserve and your own cap."""
    reset = next_reset(now)
    usable, bound = usable_slots(lim.limit, lim.used_today, lim.remaining_now, reserve, own_cap, lim.limited_by_total)
    return {
        "used_today": lim.used_today,
        "daily_limit": lim.limit,
        "reserve": reserve,
        "own_daily_cap": own_cap,
        "usable_now": usable,
        "bound_by": bound,
        "remaining_now": lim.remaining_now,
        "total": lim.total,
        "lifetime_cap_reached": lim.limited_by_total,
        "reset_utc": iso(reset),
        "seconds_to_reset": int((reset - now).total_seconds()),
    }


def deadlines_view(info: CompInfo, now) -> list[dict]:
    """The deadlines still ahead, soonest first."""
    out = []
    for label, when in (
        ("Entry", info.entry_deadline),
        ("Team merger", info.merger_deadline),
        ("Final", info.deadline),
    ):
        if when and when > now:
            out.append({"name": label, "utc": iso(when), "seconds_left": int((when - now).total_seconds())})
    return sorted(out, key=lambda d: d["seconds_left"])


def save_quota(ctx: Context, quota) -> None:
    """Keep one quota snapshot per minute in the history."""
    now = ctx.now()
    with ctx.store.db:
        ctx.store.db.execute(
            "INSERT OR IGNORE INTO quota_snapshot (taken_utc, taken_minute, gpu_used_h, gpu_total_h,"
            " tpu_used_h, tpu_total_h, refresh_utc, gpu_reserved_h, tpu_reserved_h) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                iso(now),
                iso(now)[:16],
                quota.gpu_used_h,
                quota.gpu_total_h,
                quota.tpu_used_h,
                quota.tpu_total_h,
                iso(quota.refresh) if quota.refresh else None,
                quota.gpu_reserved_h,
                quota.tpu_reserved_h,
            ),
        )


def quota_view(quota) -> dict | None:
    """GPU/TPU hours as numbers. "left" already takes off the hours running or queued sessions hold."""
    if quota is None:
        return None

    def left(total, used, reserved):
        return round(max(0.0, total - used - reserved), 2)

    return {
        "gpu_used_hours": round(quota.gpu_used_h, 2),
        "gpu_reserved_hours": round(quota.gpu_reserved_h, 2),
        "gpu_total_hours": round(quota.gpu_total_h, 2),
        "gpu_left_hours": left(quota.gpu_total_h, quota.gpu_used_h, quota.gpu_reserved_h),
        "tpu_used_hours": round(quota.tpu_used_h, 2),
        "tpu_reserved_hours": round(quota.tpu_reserved_h, 2),
        "tpu_total_hours": round(quota.tpu_total_h, 2),
        "tpu_left_hours": left(quota.tpu_total_h, quota.tpu_used_h, quota.tpu_reserved_h),
        "refresh_utc": iso(quota.refresh) if quota.refresh else None,
    }


WEEK = timedelta(days=7)


def quota_detail(ctx: Context, quota) -> dict:
    """Per accelerator: used, held by running sessions, left, your reserve, usable, plus this week's burn and pace.

    left = total - used - held. usable = left - your reserve (quota.reserve_*_h in user.toml or ck.toml)."""
    now = ctx.now()
    refresh = quota.refresh
    week_start = refresh - WEEK if refresh else now - WEEK
    margin = float(ctx.cfg.get("quota.alert_margin_h"))
    out = {"refresh_utc": iso(refresh) if refresh else None, "pay_to_scale": quota.pay_to_scale}
    out["seconds_to_refresh"] = int((refresh - now).total_seconds()) if refresh else None
    burn_rows = ctx.store.db.execute(
        "SELECT ref, accelerator, SUM(runtime_s) AS s FROM kernels WHERE ended_utc >= ? AND runtime_s IS NOT NULL"
        " GROUP BY ref, accelerator ORDER BY s DESC",
        (iso(week_start),),
    ).fetchall()
    for acc, total, used, held, minimum in (
        ("gpu", quota.gpu_total_h, quota.gpu_used_h, quota.gpu_reserved_h, quota.gpu_min_h),
        ("tpu", quota.tpu_total_h, quota.tpu_used_h, quota.tpu_reserved_h, quota.tpu_min_h),
    ):
        reserve = float(ctx.cfg.get(f"quota.reserve_{acc}_h"))
        left = max(0.0, total - used - held)
        usable = max(0.0, left - reserve)
        elapsed_h = max(1.0, (now - week_start).total_seconds() / 3600)
        pace = used / elapsed_h  # hours used per hour so far this week
        lasts_h = round(left / pace, 1) if pace > 0 else None
        out[acc] = {
            "total_hours": round(total, 2),
            "used_hours": round(used, 2),
            "held_hours": round(held, 2),
            "left_hours": round(left, 2),
            "reserve_hours": reserve,
            "usable_hours": round(usable, 2),
            "minimum_hours": round(minimum, 2),
            "low": total > 0 and usable < margin,
            "lasts_hours_at_this_pace": lasts_h,
            "runs_out_before_reset": bool(
                lasts_h is not None and out["seconds_to_refresh"] and lasts_h * 3600 < out["seconds_to_refresh"]
            ),
            "by_notebook": [
                {"ref": r["ref"], "hours": round(r["s"] / 3600, 2)} for r in burn_rows if r["accelerator"] == acc
            ][:10],
        }
    out["alert_margin_hours"] = margin
    return out


def quota(ctx: Context) -> dict:
    """`ck quota`: GPU and TPU hours left this week, what running sessions hold, your reserve, and the reset."""
    q = ctx.adapter.quota()
    if q is None:
        return {
            "available": False,
            "note": "Kaggle didn't return quota numbers (it sometimes doesn't). Try again later.",
        }
    save_quota(ctx, q)
    d = {"available": True, **quota_detail(ctx, q)}
    ctx.store.put_state("last_quota", quota_view(q), iso(ctx.now()))
    st = ctx.store.get_state("state")
    if st is not None:  # keep the cached state's quota current for the monitor
        st["quota"] = quota_view(q)
        ctx.store.put_state("state", st, st["checked_utc"])
    ctx.store.put_state("quota_checked_utc", iso(ctx.now()), iso(ctx.now()))
    return d


def build_state(ctx: Context, info: CompInfo, lim, items: list[Submission], quota) -> dict:
    """The one picture of where things stand. Pure: everything it needs is passed in or in the local store."""
    now = ctx.now()
    ended = bool(info.deadline and info.deadline < now)
    last = ctx.store.db.execute(
        "SELECT taken_utc FROM lb_snapshot WHERE competition=? ORDER BY id DESC LIMIT 1", (ctx.cfg.competition,)
    ).fetchone()
    return {
        "competition": ctx.cfg.competition,
        "checked_utc": iso(now),
        "phase": "closed" if info.submissions_disabled else ("late" if ended else "open"),
        "final_deadline_utc": iso(info.deadline) if info.deadline else None,
        "slots": slots_view(lim, ctx.cfg.reserve, now, ctx.cfg.get("account.daily_submissions")),
        "pending_submissions": [_sub_dict(s) for s in items if outcome(s) == "pending"],
        "quota": quota_view(quota),
        "deadlines": deadlines_view(info, now),
        "last_lb_snapshot_utc": last["taken_utc"] if last else None,
        "allow_submit": ctx.cfg.allow_submit,
    }


def live_state(ctx: Context, all_subs: bool = False, with_quota: bool = True) -> tuple[dict, list[Submission]]:
    """Read Kaggle (competition, limits, submissions, quota), build the state and cache it for the monitor."""
    info = ctx.info()
    lim = ctx.adapter.limits(ctx.cfg.competition)
    items = ctx.adapter.submissions(ctx.cfg.competition, all_pages=all_subs)
    quota = ctx.adapter.quota() if with_quota else None
    if quota is not None:
        save_quota(ctx, quota)
    st = build_state(ctx, info, lim, items, quota)
    if quota is None and with_quota is False:  # keep the last quota we saw instead of forgetting it
        st["quota"] = ctx.store.get_state("last_quota") or (ctx.store.get_state("state") or {}).get("quota")
    if st["quota"]:
        ctx.store.put_state("last_quota", st["quota"], st["checked_utc"])
    ctx.store.put_state("state", st, st["checked_utc"])
    return st, items


def status(ctx: Context) -> dict:
    """`ck status`: one live look at slots, pending scores and quota."""
    now = ctx.now()
    st, _ = live_state(ctx)
    sl = st["slots"]
    last = st["last_lb_snapshot_utc"]
    return {
        "competition": st["competition"],
        "phase": st["phase"],
        "final_deadline_utc": st["final_deadline_utc"],
        "total_submissions": sl["total"],
        "lifetime_cap_reached": sl["lifetime_cap_reached"],
        "used_today": sl["used_today"],
        "daily_limit": sl["daily_limit"],
        "reserve": sl["reserve"],
        "slots_usable_now": sl["usable_now"],
        "reset_utc": sl["reset_utc"],
        "seconds_to_reset": sl["seconds_to_reset"],
        "pending_scores": len(st["pending_submissions"]),
        "quota": st["quota"],
        "last_lb_snapshot_utc": last,
        "last_lb_snapshot_age_seconds": int((now - _parse(last)).total_seconds()) if last else None,
        "allow_submit": st["allow_submit"],
    }


def _parse(text: str):
    return parse_iso(text)


def outcome(s: Submission) -> str:
    """What happened to a submission, in Kaggle's many shapes:

    pending   still scoring
    scored    has a score (Kaggle sometimes marks these ERROR and still scores them)
    failed    finished without a score and with an error, e.g. a notebook that crashed on the hidden data
    replaced  "Replaced by Private Rerun": the private rerun took its place; not your error
    done      finished without a score or an error (competitions without a leaderboard)
    """
    if s.status == "pending":
        return "pending"
    if "replaced by private rerun" in (s.error or "").lower():
        return "replaced"
    if s.public_score is not None or s.private_score is not None:
        return "scored"
    return "failed" if (s.status == "error" or s.error) else "done"


def better(a: float, b: float, direction: str) -> bool:
    """Is score a better than score b? Never claims better when the direction is unknown."""
    return (a > b) if direction == "higher" else (a < b) if direction == "lower" else False


def best_of(items: list[Submission], direction: str) -> Submission | None:
    """The submission with the best public score (None when the direction is unknown or nothing scored)."""
    best = None
    for s in items:
        if outcome(s) == "scored" and s.public_score is not None:
            if best is None or better(s.public_score, best.public_score, direction):
                best = s
    return best if direction != "unknown" else None


def _sub_dict(s: Submission) -> dict:
    return {
        "ref": s.ref,
        "date_utc": iso(s.date),
        "description": s.description,
        "file": s.file_name,
        "status": s.status,
        "outcome": outcome(s),
        "public_score": s.public_score,
        "private_score": s.private_score,
        "error": s.error or None,
    }


def _record_scores(ctx: Context, items: list[Submission]) -> int:
    """Log each finished submission once in the history. Returns how many were new.

    Ratings in simulation competitions move after every game, so those are logged once per submission
    (with the first rating), not once per change.
    """
    rating = ctx.profile().score_kind == "rating"
    new = 0
    for s in items:
        if outcome(s) == "pending":
            continue
        key = f"{s.ref}:{outcome(s)}" if rating else f"{s.ref}:{s.status}:{s.public_score}:{s.private_score}"
        if ctx.store.add_event(iso(ctx.now()), "score_seen", ctx.cfg.competition, _sub_dict(s), key):
            new += 1
    return new


def _since_date(since: str | None, command: str) -> datetime | None:
    """Parse a `--since YYYY-MM-DD` UTC date, with the same error for every command that has it."""
    if since is None:
        return None
    try:
        return datetime.strptime(since, "%Y-%m-%d").replace(tzinfo=UTC)
    except (TypeError, ValueError):
        raise UsageError(
            f"--since must be a UTC date like 2027-01-01, got {since!r}.",
            f"Example: ck {command} --since 2027-01-01",
        ) from None


def subs(
    ctx: Context,
    sync: bool = False,
    limit: int = 20,
    since: str | None = None,
    sort: str = "date",
    *,
    status: str | None = None,
) -> dict:
    since_dt = _since_date(since, "subs")
    statuses = []
    if status is not None:
        valid = ("pending", "failed", "done", "scored", "replaced")
        statuses = [s.strip().lower() for s in status.split(",")]
        for name in statuses:
            if name not in valid:
                raise UsageError(f"Unknown submission status '{name}'.", f"Choose from: {', '.join(valid)}")
    direction = ctx.profile().direction
    if sort == "score" and direction == "unknown":
        raise UsageError(
            "ck can't sort by score because it doesn't know if higher or lower scores are better.",
            'Add direction = "higher" (or "lower") to the [profile] table of ck.toml. See: ck profile',
        )
    all_pages = sync or limit > 100 or sort == "score" or status is not None
    items = ctx.adapter.submissions(ctx.cfg.competition, all_pages=all_pages)
    new_events = 0
    reconciled: list[dict] = []
    if sync:
        pending = ctx.store.db.execute(
            "SELECT key, message FROM submit_keys WHERE competition=? AND state='pending'", (ctx.cfg.competition,)
        ).fetchall()
        for row in pending:  # settle submits that were interrupted before Kaggle confirmed them
            reconciled.append({"message": row["message"], "result": _settle(ctx, row["key"], items)})
        new_events = _record_scores(ctx, items)
    if since_dt is not None:
        items = [s for s in items if s.date >= since_dt]
    if statuses:
        items = [s for s in items if outcome(s) in statuses]
    best = best_of(items, direction)
    if sort == "score":
        # Keep date order for ties and for submissions without a public score.
        def score_order(s: Submission) -> tuple[bool, float]:
            if s.public_score is None or outcome(s) != "scored":
                return True, 0.0
            return False, -s.public_score if direction == "higher" else s.public_score

        items = sorted(items, key=score_order)
    return {
        "competition": ctx.cfg.competition,
        "submissions": [_sub_dict(s) for s in items[:limit]],
        "total": len(items),
        "direction": direction,
        "best": _sub_dict(best) if best else None,
        "synced": sync,
        "new_events": new_events,
        "reconciled": reconciled,
    }


# ---------------------------------------------------------------------------
# watch: wait for submissions to score
# ---------------------------------------------------------------------------
WATCH_DEFAULT_INTERVAL = 120  # seconds between checks
WATCH_NOTEBOOK_INTERVAL = 300  # notebook reruns take hours: check less often
WATCH_MIN_INTERVAL = 60  # never check Kaggle more often than this
WATCH_MAX_INTERVAL = 900  # quiet stretches back off up to this


def _watch_event(s: Submission, new_best: bool, direction: str, rating: bool) -> dict:
    kind = outcome(s)
    reason = (s.error or "").strip().splitlines()[0][:200] if s.error else ""
    if kind == "scored":
        what = "Rated" if rating else "Scored"
        text = f"{what}: '{s.description}' public {s.public_score}"
        if s.private_score is not None and s.private_score != s.public_score:
            text += f", private {s.private_score}"
        if new_best:
            text += f" (your new best; {DIRECTION_WORDS[direction]})"
    elif kind == "failed":
        text = f"Failed: '{s.description}': {reason or 'Kaggle gave no reason'}"
    elif kind == "replaced":
        text = f"Replaced by the private rerun: '{s.description}' (not an error on your side)"
    else:
        text = f"Finished: '{s.description}' (this competition shows no score)"
    return {**_sub_dict(s), "new_best": new_best, "text": text}


DIRECTION_WORDS = {"higher": "higher is better", "lower": "lower is better", "unknown": "direction unknown"}


def watch_check(ctx: Context, items: list[Submission] | None = None) -> dict:
    """One check: which of your submissions finished since the last check. Reads Kaggle; writes only .ck/."""
    prof = ctx.profile()
    if items is None:
        items = ctx.adapter.submissions(ctx.cfg.competition)  # the newest 100: anything still pending is among them
    _record_scores(ctx, items)
    seen = {
        r["dedupe_key"]
        for r in ctx.store.db.execute(
            "SELECT dedupe_key FROM events WHERE kind='watch_seen' AND competition=?", (ctx.cfg.competition,)
        )
    }
    finished = [s for s in sorted(items, key=lambda x: x.date) if outcome(s) != "pending"]
    # The very first check only remembers what had already finished, so old results are not reported as news.
    first_check = ctx.store.add_event(iso(ctx.now()), "watch_started", ctx.cfg.competition, {}, ctx.cfg.competition)
    best = best_of([s for s in finished if f"{s.ref}:{outcome(s)}" in seen], prof.direction)
    events = []
    for s in finished:
        key = f"{s.ref}:{outcome(s)}"
        if key in seen:
            continue
        ctx.store.add_event(iso(ctx.now()), "watch_seen", ctx.cfg.competition, {"ref": s.ref}, key)
        if first_check:
            continue
        new_best = (
            outcome(s) == "scored"
            and s.public_score is not None
            and prof.direction != "unknown"
            and (best is None or better(s.public_score, best.public_score, prof.direction))
        )
        if new_best:
            best = s
        events.append(_watch_event(s, new_best, prof.direction, prof.score_kind == "rating"))
    pending = [s for s in items if outcome(s) == "pending"]
    return {
        "competition": ctx.cfg.competition,
        "checked_utc": iso(ctx.now()),
        "first_check": first_check,
        "events": events,
        "pending": len(pending),
        "pending_submissions": [_sub_dict(s) for s in pending],
    }


def watch(
    ctx: Context,
    once: bool = False,
    interval: int | None = None,
    report: Callable[[dict], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    max_checks: int | None = None,
) -> dict:
    """Check until nothing is pending (or once). report(d) gets each check as it happens.

    Quiet checks back off (x1.5 up to 15 minutes); a check with news goes back to the base interval.
    Too many requests (HTTP 429) or a dropped connection doubles the wait and keeps going. Ctrl-C stops cleanly:
    everything seen so far is already saved.
    """
    report = report or (lambda d: None)
    if interval is None:
        interval = WATCH_NOTEBOOK_INTERVAL if ctx.profile().kind == "notebook" else WATCH_DEFAULT_INTERVAL
    base = max(WATCH_MIN_INTERVAL, interval)
    wait, checks, events, last, stopped = base, 0, [], None, False
    try:
        while True:
            try:
                last = watch_check(ctx)
            except ApiError as e:
                if once or (e.definite and e.status != 429):
                    raise
                wait = min(wait * 2, WATCH_MAX_INTERVAL)
                report({"error": e.to_dict(), "next_check_s": wait})
                sleep(wait)
                continue
            checks += 1
            events += last["events"]
            done = once or last["pending"] == 0 or (max_checks is not None and checks >= max_checks)
            wait = base if last["events"] else min(int(wait * 1.5), WATCH_MAX_INTERVAL)
            last["next_check_s"] = None if done else wait
            report(last)
            if done:
                break
            sleep(wait)
    except KeyboardInterrupt:
        stopped = True
    return {
        "competition": ctx.cfg.competition,
        "checks": checks,
        "events": events,
        "pending": last["pending"] if last else None,
        "pending_submissions": last["pending_submissions"] if last else [],
        "first_check": bool(last and last["first_check"] and checks == 1),
        "stopped": stopped,
    }


# ---------------------------------------------------------------------------
# recap: one screen for the day
# ---------------------------------------------------------------------------
def _last_recap(ctx: Context) -> dict | None:
    row = ctx.store.db.execute(
        "SELECT ts_utc, data FROM events WHERE kind='recap' AND competition=? ORDER BY id DESC LIMIT 1",
        (ctx.cfg.competition,),
    ).fetchone()
    return {"ts_utc": row["ts_utc"], **json.loads(row["data"])} if row else None


def _rank_at(ctx: Context, before_iso: str | None) -> dict | None:
    """Your rank in the newest saved snapshot (taken before `before_iso` if given)."""
    sql = "SELECT taken_utc, your_rank, your_score FROM lb_snapshot WHERE competition=? AND your_rank IS NOT NULL"
    args: tuple = (ctx.cfg.competition,)
    if before_iso:
        sql, args = sql + " AND taken_utc <= ?", (*args, before_iso)
    row = ctx.store.db.execute(sql + " ORDER BY taken_utc DESC, id DESC LIMIT 1", args).fetchone()
    return dict(row) if row else None


def recap(ctx: Context, snap: bool = True) -> dict:
    """The day on one screen: slots, new results since the last recap, best so far, rank change, deadlines.

    Reads Kaggle. Writes only .ck/ (a leaderboard snapshot unless snap=False, and a note of this recap)."""
    now = ctx.now()
    prof = ctx.profile()
    last = _last_recap(ctx)
    since = parse_iso(last["ts_utc"]) if last else now - timedelta(days=1)
    was_pending = set(last.get("pending_refs", [])) if last else set()

    st, items = live_state(ctx, all_subs=True, with_quota=False)
    sl = st["slots"]
    _record_scores(ctx, items)
    new = [
        s
        for s in sorted(items, key=lambda x: x.date)
        if outcome(s) != "pending" and (s.ref in was_pending or s.date > since)
    ]
    best = best_of(items, prof.direction)

    notes = []
    if snap and prof.kind != "no_leaderboard":
        try:
            lb_snap(ctx)
        except CkError as e:
            notes.append(f"The leaderboard could not be read ({e.message}); the rank is from the last saved one.")
    rank_now, rank_then = _rank_at(ctx, None), _rank_at(ctx, iso(since))
    change = None
    if rank_now and rank_then and rank_now["taken_utc"] != rank_then["taken_utc"]:
        change = rank_then["your_rank"] - rank_now["your_rank"]  # positive = you moved up

    info = ctx.info()  # deadlines read fresh: hosts do move them
    deadlines = st["deadlines"]
    if info.deadline and info.deadline <= now:
        notes.append(
            "The competition has ended."
            + (" Late submissions are still scored, but not ranked." if prof.late_submissions else "")
        )

    pending = [s for s in items if outcome(s) == "pending"]
    ctx.store.add_event(iso(now), "recap", ctx.cfg.competition, {"pending_refs": [s.ref for s in pending]})
    return {
        "competition": ctx.cfg.competition,
        "taken_utc": iso(now),
        "since_utc": iso(since),
        "first_recap": last is None,
        "used_today": sl["used_today"],
        "daily_limit": sl["daily_limit"],
        "reserve": sl["reserve"],
        "slots_usable_now": sl["usable_now"],
        "seconds_to_reset": sl["seconds_to_reset"],
        "pending": len(pending),
        "new_results": [_sub_dict(s) for s in new],
        "kind": prof.kind,
        "direction": prof.direction,
        "score_kind": prof.score_kind,
        "best": _sub_dict(best) if best else None,
        "rank": rank_now["your_rank"] if rank_now else None,
        "rank_change": change,
        "rank_taken_utc": rank_now["taken_utc"] if rank_now else None,
        "deadlines": deadlines,
        "notes": notes,
    }


# ---------------------------------------------------------------------------
# picks: which submissions to choose for the final score
# ---------------------------------------------------------------------------
KAGGLE_NOTEBOOK_DESCRIPTION = re.compile(r"^Notebook .+ \| Version \d+$")  # Kaggle's default for notebook submits
NEAR_BEST_WITHOUT_REPEATS = 5  # with no repeat reads to measure noise, the hedge comes from the next 5 groups


def _content_of(key: str) -> str:
    """The idempotency key without the parts that mark a repeat (--again, a daily queue line's date)."""
    key = re.sub(r":again-[0-9a-f]{8}$", "", key)
    return re.sub(r":\d{4}-\d{2}-\d{2}$", "", key)


def _local_file(ctx: Context, key: str, target: str | None) -> Path | None:
    """The file that was sent, if it is still on disk unchanged (its hash is in the key)."""
    m = re.search(r":file:([0-9a-f]{16})", key)
    if not m or not target or target.startswith("notebook "):
        return None
    path = Path(target) if Path(target).is_absolute() else ctx.cfg.root / target
    try:
        return path if path.is_file() and _file_hash(path) == m.group(1) else None
    except OSError:
        return None


def picks(ctx: Context) -> dict:
    """Suggest the final picks: the best by the mean of repeat reads, plus a hedge that disagrees with it.

    Read-only. Kaggle has no API to choose final submissions, so this says exactly what to click."""
    prof = ctx.profile()
    slug = ctx.cfg.competition
    base = {"competition": slug, "picks_allowed": prof.picks, "direction": prof.direction}
    url = f"https://www.kaggle.com/competitions/{slug}/submissions"
    if prof.picks == 0:
        return {**base, "suggested": [], "groups": [], "note": "This competition has no final selection to make."}
    if prof.direction == "unknown":
        raise UsageError(
            "ck can't suggest picks because it doesn't know if higher or lower scores are better.",
            'Add direction = "higher" (or "lower") to the [profile] table of ck.toml. See: ck profile',
        )
    items = [
        s
        for s in ctx.adapter.submissions(slug, all_pages=True)
        if outcome(s) == "scored" and s.public_score is not None
    ]
    if not items:
        return {**base, "suggested": [], "groups": [], "note": "No scored submissions yet."}

    keys = {
        r["ref"]: (r["key"], r["target"])
        for r in ctx.store.db.execute(
            "SELECT ref, key, target FROM submit_keys WHERE competition=? AND ref IS NOT NULL", (slug,)
        )
    }
    groups: dict[str, list[Submission]] = {}
    for s in items:
        if s.ref in keys:
            content = _content_of(keys[s.ref][0])
        elif KAGGLE_NOTEBOOK_DESCRIPTION.match(s.description):  # sent from the website: same version, same text
            content = "kaggle:" + s.description
        else:
            content = f"ref:{s.ref}"
        groups.setdefault(content, []).append(s)

    sign = 1 if prof.direction == "higher" else -1
    rows = []
    for content, subs_ in groups.items():
        scores = [s.public_score for s in subs_]
        newest = max(subs_, key=lambda s: s.date)
        key, target = keys.get(newest.ref, (content, None))
        rows.append(
            {
                "content": content,
                "mean": round(sum(scores) / len(scores), 6),
                "reads": len(scores),
                "spread": round(max(scores) - min(scores), 6),
                "click": _sub_dict(newest),
                "target": target,
                "file": _local_file(ctx, key, target),
            }
        )
    rows.sort(key=lambda r: -sign * r["mean"])
    band = max((r["spread"] for r in rows if r["reads"] > 1), default=0.0)

    chosen = [rows[0]]
    rows[0]["why"] = "best mean score" + (f" over {rows[0]['reads']} reads" if rows[0]["reads"] > 1 else "")
    if prof.picks >= 2 and len(rows) > 1:
        near = [r for r in rows[1:] if abs(r["mean"] - rows[0]["mean"]) <= band] if band else []
        near = near or rows[1 : 1 + NEAR_BEST_WITHOUT_REPEATS]
        for r in near:
            r["disagreement"] = disagreement(rows[0]["file"], r["file"]) if rows[0]["file"] and r["file"] else None
        measured = [r for r in near if r["disagreement"] is not None]
        notebooks = [r for r in near if (r["target"] or "").split(" v")[0] != (rows[0]["target"] or "").split(" v")[0]]
        if measured:
            hedge = max(measured, key=lambda r: r["disagreement"])
            hedge["why"] = f"near the best and its predictions differ most (difference {hedge['disagreement']:.4g})"
        elif rows[0]["target"] and rows[0]["target"].startswith("notebook ") and notebooks:
            hedge = notebooks[0]
            hedge["why"] = "near the best and made by a different notebook"
        else:
            hedge = near[0]
            hedge["why"] = "the next best (ck could not compare the predictions)"
        chosen.append(hedge)
        for r in rows[1:]:
            if len(chosen) >= prof.picks:
                break
            if r not in chosen:
                r["why"] = "next best mean score"
                chosen.append(r)

    selected = set(ctx.adapter.selected(slug))
    info = ctx.info()
    ended = bool(info.deadline and info.deadline < ctx.now())
    out_groups = []
    for r in rows:
        refs = [s.ref for s in groups[r["content"]]]
        out_groups.append(
            {
                "mean": r["mean"],
                "reads": r["reads"],
                "spread": r["spread"],
                "description": r["click"]["description"],
                "click_ref": r["click"]["ref"],
                "refs": refs,
                "selected_now": bool(selected & set(refs)),
            }
        )
    suggested = [
        {
            **r["click"],
            "mean": r["mean"],
            "reads": r["reads"],
            "spread": r["spread"],
            "why": r["why"],
            "selected_now": bool(selected & {s.ref for s in groups[r["content"]]}),
        }
        for r in chosen
    ]
    done = all(s["selected_now"] for s in suggested)
    return {
        **base,
        "noise_band": band,
        "suggested": suggested,
        "selected_now": sorted(selected),
        "already_selected": done,
        "groups": out_groups[:10],
        "how_to_select": (
            f"Open {url}, find each suggested submission by its description and date, and turn on "
            "'Use for Final Score' for it (turn it off for any others). Kaggle has no API for this."
        ),
        "ended": ended,
        "note": None
        if band
        else "No submission was scored more than once, so ck can't measure score noise; small gaps may be luck.",
    }


# ---------------------------------------------------------------------------
# leaderboard snapshots and history
# ---------------------------------------------------------------------------
def _my_team(ctx: Context) -> str:
    if ctx.cfg.team:
        return ctx.cfg.team
    for s in ctx.adapter.submissions(ctx.cfg.competition):
        if s.team_name:
            return s.team_name
    return ""


def lb_snap(ctx: Context, depth: int = 100) -> dict:
    now = ctx.now()
    raw = ctx.adapter.leaderboard(ctx.cfg.competition, depth)
    # Host benchmark rows (named like 'reference.csv') are not teams: rank only the teams, like Kaggle shows them.
    rows = rank_rows([(r.team_name, r.score) for r in raw if not profile_mod.is_benchmark(r.team_name)])
    benchmarks = len(raw) - len(rows)
    if not rows:
        no_board = not ctx.info().metric
        return {
            "competition": ctx.cfg.competition,
            "new_snapshot": False,
            "taken_utc": iso(now),
            "rows_saved": 0,
            "benchmark_rows_skipped": benchmarks,
            "your_rank": None,
            "your_score": None,
            "top_score": None,
            "note": "This competition has no leaderboard (it is judged, or a write-up), so there is nothing to save."
            if no_board
            else "The leaderboard is empty: nobody has a score yet. Nothing was saved; try again later.",
        }
    team = _my_team(ctx)
    mine = next((r for r in rows if team and r.team_name == team), None)
    with ctx.store.db:
        cur = ctx.store.db.execute(
            "INSERT OR IGNORE INTO lb_snapshot"
            " (competition, taken_utc, taken_minute, team, your_rank, your_score, n_rows)"
            " VALUES (?,?,?,?,?,?,?)",
            (
                ctx.cfg.competition,
                iso(now),
                iso(now)[:16],
                team or None,
                mine.rank if mine else None,
                mine.score if mine else None,
                len(rows),
            ),
        )
        new = cur.rowcount == 1
        if new:
            ctx.store.db.executemany(
                "INSERT INTO lb_row (snapshot_id, rank, team_name, score) VALUES (?,?,?,?)",
                [(cur.lastrowid, r.rank, r.team_name, r.score) for r in rows],
            )
    note = None
    if not team:
        note = 'Your team name is unknown (no submissions yet). Add team = "Your Name" to ck.toml.'
    elif mine is None:
        note = f"Your team '{team}' is not in the top {len(rows)}. Try: ck lb snap --depth {depth * 2}"
    return {
        "competition": ctx.cfg.competition,
        "new_snapshot": new,
        "taken_utc": iso(now),
        "rows_saved": len(rows),
        "benchmark_rows_skipped": benchmarks,
        "your_rank": mine.rank if mine else None,
        "your_score": mine.score if mine else None,
        "top_score": rows[0].score,
        "note": note,
    }


def behind(top: float, mine: float, direction: str) -> float:
    """How far your score is behind a better one, always positive when they are ahead.

    Unknown direction: the plain distance between the two scores."""
    gap = top - mine if direction == "higher" else mine - top if direction == "lower" else abs(top - mine)
    return round(gap, 6)


GAP_NOTES = {
    "higher": "gap = how far you are behind (higher is better); positive means they are ahead",
    "lower": "gap = how far you are behind (lower is better); positive means they are ahead",
    "unknown": "gap = distance between the two scores (ck doesn't know if higher or lower is better; see ck profile)",
}


def _history_direction(ctx: Context, snaps) -> str:
    """The profile's direction; if unknown, the order of the last saved leaderboard (best is listed first)."""
    direction = ctx.profile(fetch=False).direction
    if direction == "unknown" and snaps:
        scores = [
            r["score"]
            for r in ctx.store.db.execute(
                "SELECT score FROM lb_row WHERE snapshot_id=? ORDER BY rank, rowid", (snaps[-1]["id"],)
            )
        ]
        direction = profile_mod.board_direction(scores) or "unknown"
    return direction


def lb_history(ctx: Context, top: int = 10) -> dict:
    if top < 1:
        raise UsageError("--top must be 1 or more.", "Example: ck lb history --top 10")
    snaps = ctx.store.db.execute(
        "SELECT * FROM lb_snapshot WHERE competition=? ORDER BY taken_utc, id", (ctx.cfg.competition,)
    ).fetchall()
    direction = _history_direction(ctx, snaps)
    out = []
    for s in snaps:
        first = ctx.store.db.execute(
            "SELECT score FROM lb_row WHERE snapshot_id=? ORDER BY rank, rowid LIMIT 1", (s["id"],)
        ).fetchone()
        nth = ctx.store.db.execute(
            "SELECT score FROM lb_row WHERE snapshot_id=? ORDER BY rank, rowid LIMIT 1 OFFSET ?", (s["id"], top - 1)
        ).fetchone()
        top1 = first["score"] if first else None
        topn = nth["score"] if nth else None
        mine = s["your_score"]
        out.append(
            {
                "taken_utc": s["taken_utc"],
                "your_rank": s["your_rank"],
                "your_score": mine,
                "top1_score": top1,
                "topn_score": topn,
                "gap_to_top1": None if mine is None or top1 is None else behind(top1, mine, direction),
                "gap_to_topn": None if mine is None or topn is None else behind(topn, mine, direction),
            }
        )
    return {
        "competition": ctx.cfg.competition,
        "top_n": top,
        "direction": direction,
        "snapshots": out,
        "gap_note": GAP_NOTES[direction],
    }


# ---------------------------------------------------------------------------
# pre-submit file check
# ---------------------------------------------------------------------------
CREDENTIAL_NAMES = {"kaggle.json", "access_token"}
PENDING_TOLERANCE = timedelta(minutes=10)  # PC-clock difference allowed when matching Kaggle's list
PENDING_RELEASE_AFTER = timedelta(minutes=30)  # a pending submit Kaggle never listed is released after this


def _sample(ctx: Context, name: str, refresh: bool = False) -> Sample | None:
    """The shape of the sample file `name`, downloaded once (read-only) and cached in .ck/."""
    cache = ctx.cfg.state_dir / f"sample_{ctx.cfg.competition}.json"
    if cache.is_file() and not refresh:
        try:
            d = json.loads(cache.read_text(encoding="utf-8"))
            if d and d.get("name", name) == name:  # a cache from ck 0.1 has no name: it was the same file
                return Sample(d["columns"], d["n_rows"], d.get("ext", ".csv"), name)
        except (ValueError, KeyError):
            pass
    sample = ctx.adapter.sample(ctx.cfg.competition, name)
    ctx.cfg.state_dir.mkdir(parents=True, exist_ok=True)
    data = {"name": name, "columns": sample.columns, "n_rows": sample.n_rows, "ext": sample.ext} if sample else None
    cache.write_text(json.dumps(data), encoding="utf-8")
    return sample


def _locate(ctx: Context, file: str, from_cli: bool, allow_outside: bool) -> tuple[Path, str | None]:
    """Find the file and say if it must not be used. Queue and MCP paths are relative to the project folder."""
    p = Path(file).expanduser()
    if not p.is_absolute():
        in_cwd = Path.cwd() / p
        p = in_cwd if (from_cli and in_cwd.exists()) else ctx.cfg.root / p
    p = p.resolve()
    kaggle_dir = (Path.home() / ".kaggle").resolve()
    if p.name.lower() in CREDENTIAL_NAMES or p == kaggle_dir or kaggle_dir in p.parents:
        return p, "Refusing to submit a Kaggle credentials file."
    root = ctx.cfg.root.resolve()
    if not allow_outside and p != root and root not in p.parents:
        return p, f"The file is outside the project folder ({root})."
    return p, None


def check_file(
    ctx: Context, file: str, from_cli: bool = False, allow_outside: bool = False, refresh: bool = False
) -> dict:
    """Does this file look like a valid submission? Never raises for a bad file; reports problems."""
    path, bad = _locate(ctx, file, from_cli, allow_outside)
    problems: list[str] = []
    notes: list[str] = []
    fix = None
    if bad:
        problems.append(bad)
        fix = (
            "Copy the file into the project folder."
            if not from_cli
            else "Copy the file into the project folder, or (people only) add --allow-outside."
        )
        if bad.startswith("Refusing"):
            fix = "Submit a predictions file instead."
    elif not path.is_file():
        problems.append(f"File not found: {file}")
        fix = f"Check the path. Relative paths are looked up in {ctx.cfg.root}"
    elif path.stat().st_size == 0:
        problems.append(f"File is empty: {file}")
        fix = "Write your predictions into the file, then run: ck check " + file
    elif ctx.info().code_only:
        problems.append("This is a code competition: it takes a notebook, not a file.")
        fix = "Submit a notebook version instead: ck submit -k owner/notebook -v <version> -m MESSAGE"
    else:
        prof = ctx.profile(refresh=refresh)
        types = prof.file_types
        if not profile_mod.type_ok(path.name, types):
            problems.append(f"File type {path.suffix or '(none)'} is not allowed here; use {' or '.join(types)}.")
            fix = (
                "Save your predictions in the right file type, then run: ck check " + file + ". If this competition "
                "takes other types, list them as file_types in the [profile] table of ck.toml."
            )
        elif prof.sample is None:
            notes.append(
                "There is no sample submission ck can compare with (none, or several), so only 'exists, not empty, "
                "right type' was checked."
            )
        elif prof.sample.endswith("/"):
            notes.append(
                f"The sample submission is a folder ({prof.sample}), so only 'exists, not empty, right type' "
                "was checked."
            )
        else:
            sample = _sample(ctx, prof.sample, refresh)
            if sample is None or not sample.columns:
                notes.append(f"ck can't read the sample file {prof.sample}, so columns and rows were not compared.")
            else:
                got, why_not = read_shape(path)
                if got is None and why_not.startswith(("ck can't read", "The zip does not")):
                    notes.append(why_not)
                elif got is None:
                    problems.append(why_not)
                else:
                    if {c.lower() for c in got.columns} != {c.lower() for c in sample.columns}:
                        problems.append(f"Columns differ. Expected {sample.columns}, got {got.columns}.")
                    if got.n_rows != sample.n_rows:
                        problems.append(f"Row count differs. Expected {sample.n_rows}, got {got.n_rows}.")
                if problems:
                    fix = (
                        f"Make the file match the competition's sample file ({prof.sample}), then run: ck check "
                        + file
                        + ". If the competition changed its sample file, add --refresh."
                    )
    return {"file": file, "path": str(path), "ok": not problems, "problems": problems, "notes": notes, "fix": fix}


# ---------------------------------------------------------------------------
# guarded submit (used by `ck submit`, `ck fill` and MCP)
# ---------------------------------------------------------------------------
LATE_NOTE = (
    "Late submission: the competition has ended. Kaggle still scores it, but it does not count on the leaderboard."
)


@dataclass
class Slots:
    used: int
    limit: int
    usable: int  # what ck may still send now, after the reserve
    late: bool = False  # after the final deadline, while Kaggle still takes submissions
    capped: bool = False  # Kaggle's lifetime cap (not the daily limit) is what stops you
    bound_by: str = "team"  # team | reserve | you (daily_submissions in user.toml) | lifetime


def _live_slots(ctx: Context) -> Slots:
    """The slot count read live from Kaggle. usable respects the reserve. Raises when nothing may be sent."""
    info = ctx.info()
    if not info.joined:
        raise AuthError(
            f"You have not joined '{info.slug}'.",
            f"Open https://www.kaggle.com/competitions/{info.slug}, click 'Join Competition', accept the rules.",
            id="auth.not_joined",
        )
    closed = UsageError(
        "This competition has closed, so it takes no more submissions.",
        "Check the deadline on its page.",
        id="submit.closed",
    )
    if info.submissions_disabled:
        raise closed
    late = bool(info.deadline and info.deadline < ctx.now())
    lim = ctx.adapter.limits(ctx.cfg.competition)
    if lim.remaining_now <= 0 and lim.used_today == 0:
        if lim.limited_by_total:
            raise _cap_error(lim.total)
        if late:
            raise closed
        raise UsageError(
            "Kaggle says you may send 0 submissions right now, and none are used today.",
            f"Check that you accepted the rules and are on a team: https://www.kaggle.com/competitions/{info.slug}",
        )
    limit = lim.limit
    if late:  # after the deadline Kaggle may allow more than the daily limit; it says how many
        limit = max(limit, lim.used_today + lim.remaining_now)
    own = None if late else ctx.cfg.get("account.daily_submissions")
    usable, bound = usable_slots(limit, lim.used_today, lim.remaining_now, ctx.cfg.reserve, own, lim.limited_by_total)
    return Slots(lim.used_today, limit, usable, late, lim.limited_by_total, bound)


def _cap_error(total: int) -> LimitError:
    return LimitError(
        f"Lifetime cap reached: Kaggle allows this team no more submissions in this competition ({total} so far).",
        "Nothing to wait for: the cap does not reset. Choose your final picks with: ck picks",
        id="limit.lifetime",
    )


def _limit_error(ctx: Context, slots: Slots) -> LimitError:
    used, limit = slots.used, slots.limit
    if slots.capped:
        return _cap_error(used)
    left = int((next_reset(ctx.now()) - ctx.now()).total_seconds())
    h, m = left // 3600, left % 3600 // 60
    own = ctx.cfg.get("account.daily_submissions")
    if slots.bound_by == "you" and used < limit:
        return LimitError(
            f"Your own daily cap is reached: {used} used today, daily_submissions = {own} in user.toml "
            f"(the team's limit is {limit}).",
            f"Raise daily_submissions in {ctx.cfg.user_path or 'user.toml'}, or wait for the reset at 00:00 UTC "
            f"(in {h}h {m:02d}m).",
            id="limit.yours",
            retry_after_s=left,
        )
    if used >= limit:
        return LimitError(
            f"Daily limit reached: {used} of {limit} submissions used today.",
            f"Wait for the reset at 00:00 UTC (in {h}h {m:02d}m). Check with: ck status",
            id="limit.daily",
            retry_after_s=left,
        )
    if ctx.cfg.reserve >= limit:
        return LimitError(
            f"Daily limit is {limit} and reserve is {ctx.cfg.reserve}, so ck has no slot it may use today.",
            "Lower 'reserve' in ck.toml to let ck send (0 keeps every slot available). Check with: ck status",
        )
    return LimitError(
        f"Only the reserved slots are left: {used} of {limit} used, reserve is {ctx.cfg.reserve}.",
        "Lower 'reserve' in ck.toml to use them, or wait for the reset at 00:00 UTC. Check with: ck status",
        id="limit.reserve",
        retry_after_s=left,
    )


def _settle(ctx: Context, key: str, listed: list[Submission] | None = None) -> str:
    """Resolve a pending key against Kaggle's list.

    Returns: none, sent, failed (Kaggle never took it), waiting (too early to tell), or check (a human must look).
    """
    row = ctx.store.key_state(key)
    if row is None:
        return "none"
    if row["state"] != "pending":
        return row["state"]
    created = _parse(row["created_utc"])
    if listed is None:
        listed = ctx.adapter.submissions(ctx.cfg.competition)
    message = (row["message"] or "").strip()
    taken = {r["ref"] for r in ctx.store.db.execute("SELECT ref FROM submit_keys WHERE ref IS NOT NULL")}
    near = [s for s in listed if created - PENDING_TOLERANCE <= s.date <= created + PENDING_RELEASE_AFTER]
    same = [s for s in near if s.description.strip() == message]
    free = [s for s in same if s.ref not in taken]
    if free:
        ctx.store.set_key(key, "sent", iso(ctx.now()), free[-1].ref)  # oldest match is the earliest attempt
        return "sent"
    if same:  # Kaggle lists it, but another pending key with the same message already claimed that submission
        ctx.store.add_event(
            iso(ctx.now()),
            "submit_ambiguous",
            ctx.cfg.competition,
            {
                "message": message,
                "target": row["target"],
                "key": key,
                "ref": same[0].ref,
                "error": "two attempts share one Kaggle submission",
            },
            key,
        )
        return "check"
    if ctx.now() - created <= PENDING_RELEASE_AFTER:
        return "waiting"
    if [s for s in near if s.ref not in taken]:  # some other new submission appeared: it might be this one
        return "check"
    ctx.store.set_key(key, "failed", iso(ctx.now()))  # Kaggle lists nothing new: it did not go through
    ctx.store.add_event(
        iso(ctx.now()), "submit_unconfirmed", ctx.cfg.competition, {"message": message, "key": key}, key
    )
    return "failed"


def _waiting_error(state: str) -> UsageError:
    if state == "check":
        return UsageError(
            "An earlier run of this submission was interrupted, and Kaggle lists a submission around that time "
            "that ck cannot match to it.",
            "Run: ck subs --sync and look at the submissions near that time. If one is yours, nothing more to do. "
            "If not, retry with --again.",
            id="submit.unclear",
            settle_with="ck subs --sync",
        )
    return UsageError(
        "An earlier run of this submission stopped before Kaggle confirmed it, and Kaggle does not list it yet.",
        "Run: ck subs --sync. If Kaggle still lists nothing new after 30 minutes, ck lets you retry by itself "
        "(or add --again to retry right now).",
        id="submit.unclear",
        settle_with="ck subs --sync",
    )


def _send(ctx: Context, entry: queue_mod.Entry, key: str, by: str) -> dict:
    """Send one submission. Every guard that must be live runs here, right before the call."""
    st = ctx.store
    state = _settle(ctx, key)
    if state == "sent":
        return {"result": "skipped", "reason": "already_sent", "ref": st.key_state(key)["ref"]}
    if state in ("waiting", "check"):
        raise _waiting_error(state)
    if state == "failed":
        st.drop_key(key)  # Kaggle did not accept it earlier: safe to retry
    slots = _live_slots(ctx)  # live re-check, right before sending
    usable = slots.usable
    if usable <= 0:
        err = _limit_error(ctx, slots)
        event = {"by": by, "message": entry.message, "target": entry.describe(), "reason": err.message}
        st.add_event(iso(ctx.now()), "submit_refused", ctx.cfg.competition, event)
        raise err
    if not st.claim_key(key, ctx.cfg.competition, iso(ctx.now()), entry.message, by, entry.describe()):
        return {"result": "skipped", "reason": "already_in_progress", "ref": None}
    try:
        if entry.kernel:
            ref = ctx.adapter.submit_code(
                ctx.cfg.competition, entry.kernel, entry.version, _output_file(ctx, entry), entry.message
            )
        else:
            ref = ctx.adapter.submit_file(ctx.cfg.competition, str(entry.resolved), entry.message)
    except CkError as e:
        if e.definite:  # Kaggle surely did not accept it: a retry is safe
            st.set_key(key, "failed", iso(ctx.now()))
            kind = "submit_failed"
        else:  # timeout / connection / server error: it may have gone through, so stay pending
            kind = "submit_unknown"
            _saved_state_after_send(ctx)  # it may count: better to under-report the slots than over-report
        st.add_event(
            iso(ctx.now()),
            kind,
            ctx.cfg.competition,
            {"by": by, "message": entry.message, "target": entry.describe(), "error": e.message},
        )
        raise
    # A crash before this point leaves the key 'pending'; the next run checks Kaggle before resending.
    st.set_key(key, "sent", iso(ctx.now()), ref)
    event = {
        "by": by,
        "message": entry.message,
        "target": entry.describe(),
        "ref": ref,
        "slots_left_after": max(0, usable - 1),
    }
    st.add_event(iso(ctx.now()), "submit_sent", ctx.cfg.competition, event)
    _saved_state_after_send(ctx)
    return {"result": "sent", "ref": ref}


def _saved_state_after_send(ctx: Context) -> None:
    """A submit changes the slots: count it in the saved state and mark it stale, so the monitor and allowed_now
    don't report the old numbers until the next check."""
    saved = ctx.store.get_state("state")
    if not saved:
        return
    slots = saved.get("slots") or {}
    slots["used_today"] = int(slots.get("used_today") or 0) + 1
    slots["usable_now"] = max(0, int(slots.get("usable_now") or 0) - 1)
    saved["slots"], saved["stale"] = slots, True
    ctx.store.put_state("state", saved, saved["checked_utc"])


def _output_file(ctx: Context, entry: queue_mod.Entry) -> str:
    """-f or the queue line wins; otherwise output_file from ck.toml."""
    return entry.output_file or ctx.cfg.output_file


def _entry_from_args(file, kernel, version, output_file, message) -> queue_mod.Entry:
    message = (message or "").strip()
    if not message:
        raise UsageError("A message is required.", 'Add: -m "what this submission is"')
    if kernel:
        queue_mod.check_kernel(kernel)
        if version is None or version < 1:
            raise UsageError(
                "Code competitions need the notebook version, 1 or higher.",
                "Add: -v <version number> (the version shown after `kaggle kernels push`)",
            )
        return queue_mod.Entry(message, kernel=kernel, version=int(version), output_file=output_file or "")
    if not file:
        raise UsageError("Nothing to submit.", 'Give a file: ck submit preds.csv -m "message"')
    return queue_mod.Entry(message, file=file)


def _prepare(ctx: Context, entry: queue_mod.Entry, from_cli: bool, allow_outside: bool, refresh: bool = False) -> dict:
    """Check a file entry and remember its resolved path. Notebook entries need no check."""
    if entry.kernel:
        return check_notebook(ctx, entry)
    check = check_file(ctx, entry.file or "", from_cli, allow_outside, refresh)
    if check["ok"]:
        entry.resolved = Path(check["path"])
    return check


def check_notebook(ctx: Context, entry: queue_mod.Entry) -> dict:
    """The notebook commit check: before a notebook is submitted, its saved version must have finished without
    an error and written the output file. Kaggle reruns that version on the hidden data, so a version that is
    still running, failed, or wrote nothing would only waste a slot. Read-only."""
    target, out_file = f"{entry.kernel} v{entry.version}", _output_file(ctx, entry)
    prof = ctx.profile()
    result = {"ok": True, "problems": [], "notes": [], "fix": None}
    if prof.output_file and prof.output_file != out_file and not prof.inference_api:
        result["notes"].append(
            f"The competition asks for {prof.output_file}, but {out_file} will be sent. Check output_file in ck.toml."
        )
    if not ctx.cfg.check_notebook:
        result["notes"].append("Notebook check turned off in ck.toml (check_notebook = false).")
        return result
    try:
        run = ctx.adapter.notebook_run(entry.kernel, entry.version)
    except CkError as e:
        result["notes"].append(f"Could not check the notebook ({e.message}).")
        return result
    if run is None:
        result["notes"].append("ck could not check this notebook version.")
        return result
    page = f"https://www.kaggle.com/code/{entry.kernel}"
    if run.status == "missing":
        problem = f"Kaggle has no version {entry.version} of the notebook {entry.kernel} (or it is not yours to see)."
        fix = f"Check the notebook name and the version number on {page} (Save Version makes a new one)."
        nid = "notebook.missing"
    elif run.status in ("queued", "running"):
        problem = f"Version {target} is still {run.status}. Kaggle submits a saved version only after it finishes."
        fix = f"Wait until it finishes ({page}), then submit again. `ck kernels` shows when it ends."
        nid = "notebook.not_finished"
    elif run.status != "complete":
        why = f": {run.failure.strip()[:300]}" if run.failure else ""
        problem = f"Version {target} did not finish ({run.status}){why}."
        fix = "Fix the error, save a new version, and submit that version number."
        nid = "notebook.failed"
    elif prof.inference_api:
        result["notes"].append(
            f"Version {target} finished. This competition scores through its own API, so there is no output file "
            "to check."
        )
        return result
    elif not any(f == out_file or f.endswith("/" + out_file) for f in run.output_files):
        wrote = ", ".join(run.output_files[:8]) or "no files"
        problem = f"Version {target} finished but did not write {out_file} (it wrote {wrote})."
        fix = (
            f"Make the notebook write {out_file} and save a new version, or pass -f with the name it writes "
            "(it must be the name the competition asks for)."
        )
        nid = "notebook.no_output"
    else:
        result["notes"].append(f"Version {target} finished and wrote {out_file}.")
        return result
    return {"ok": False, "problems": [problem], "notes": result["notes"], "fix": fix, "id": nid}


def _key(ctx: Context, entry: queue_mod.Entry, again: bool = False) -> str:
    """One idempotency key for submit AND fill: the competition plus WHAT is sent (file contents or notebook)."""
    if entry.kernel:
        ident = f"code:{entry.kernel}@{entry.version}:{_output_file(ctx, entry)}"
    else:
        ident = f"file:{_file_hash(entry.resolved)}"
    key = f"{ctx.cfg.competition}:{ident}"
    if entry.daily:
        key += f":{utc_day(ctx.now())}"
    if again:
        key += f":again-{uuid.uuid4().hex[:8]}"
    return key


def _require_allowed(ctx: Context) -> None:
    if not ctx.cfg.allow_submit:
        raise UsageError(
            "Submitting is turned off in ck.toml (allow_submit = false).",
            "Set allow_submit = true in ck.toml to let ck submit.",
            id="submit.off",
        )


def _submit_lock(ctx: Context, active: bool):
    """Only one ck at a time may check, claim and send."""
    return file_lock(ctx.cfg.state_dir / "submit.lock") if active else nullcontext()


def submit(
    ctx: Context,
    file: str | None,
    message: str,
    kernel: str | None = None,
    version: int | None = None,
    output_file: str | None = None,
    by: str = "cli",
    confirm: bool = False,
    again: bool = False,
    from_cli: bool = False,
    allow_outside: bool = False,
) -> dict:
    """Guarded submit. Without confirm it only reports the plan."""
    entry = _entry_from_args(file, kernel, version, output_file, message)
    if confirm:
        _require_allowed(ctx)
    with _submit_lock(ctx, confirm):
        check = _prepare(ctx, entry, from_cli, allow_outside)
        if not check["ok"]:
            raise UsageError(
                "The pre-submit check failed: " + " ".join(check["problems"]),
                check["fix"] or "",
                id=check.get("id", "file.check"),
            )
        slots = _live_slots(ctx)
        plan = {
            "competition": ctx.cfg.competition,
            "target": entry.describe(),
            "message": message,
            "by": by,
            "used_today": slots.used,
            "daily_limit": slots.limit,
            "reserve": ctx.cfg.reserve,
            "slots_left_after": max(0, slots.usable - 1),
            "late": slots.late,
            "late_note": LATE_NOTE if slots.late else None,
            "check": check,
            "confirmed": confirm,
        }
        key = _key(ctx, entry, again)
        if not confirm:
            if slots.usable <= 0:
                plan["blocked"] = _limit_error(ctx, slots).to_dict()
            elif not ctx.cfg.allow_submit:
                plan["blocked"] = {"message": "Submitting is turned off in ck.toml (allow_submit = false)."}
            elif ctx.store.key_state(key) is not None:
                plan["blocked"] = {
                    "message": "This exact file or notebook was already sent (or is being sent).",
                    "fix": "Use --again to send it on purpose.",
                }
            plan["result"] = "dry_run"
            plan["next"] = "Add --yes (MCP: confirm=true) to send it."
            return plan
        plan.update(_send(ctx, entry, key, by))
        return plan


# ---------------------------------------------------------------------------
# fill
# ---------------------------------------------------------------------------
def fill(ctx: Context, confirm: bool = False, by: str = "fill") -> dict:
    """Use today's unused slots from the queue file. Dry run unless confirm."""
    if confirm:
        _require_allowed(ctx)
    with _submit_lock(ctx, confirm):
        return _fill_locked(ctx, confirm, by)


def _fill_locked(ctx: Context, confirm: bool, by: str) -> dict:
    entries = queue_mod.load_queue(ctx.cfg.queue_path)
    live = _live_slots(ctx)
    used, limit, usable = live.used, live.limit, live.usable
    listed = None
    plan: list[tuple[dict, queue_mod.Entry | None, str]] = []
    slots = usable
    seen: dict[str, int] = {}
    for e in entries:
        row = {"line": e.line_no, "target": e.describe(), "message": e.message, "daily": e.daily}
        check = _prepare(ctx, e, from_cli=False, allow_outside=False)
        key = ""
        if not check["ok"]:
            row.update(action="skip", reason="failed the pre-submit check: " + " ".join(check["problems"]))
        else:
            key = _key(ctx, e)
            if ctx.store.key_state(key) is not None and ctx.store.key_state(key)["state"] == "pending":
                listed = listed if listed is not None else ctx.adapter.submissions(ctx.cfg.competition)
            state = _settle(ctx, key, listed)
            if key in seen:
                row.update(action="skip", reason=f"same content as line {seen[key]}")
            elif state == "sent":
                row.update(
                    action="skip", reason="already sent " + ("today" if e.daily else "(same content sent before)")
                )
            elif state in ("waiting", "check"):
                row.update(
                    action="skip", reason="an earlier run was interrupted; run: ck subs --sync, then ck fill again"
                )
            elif slots <= 0:
                row.update(action="skip", reason="no free slot left today")
            else:
                row.update(action="send")
                slots -= 1
            seen.setdefault(key, e.line_no)
        plan.append((row, e, key))
    result = {
        "competition": ctx.cfg.competition,
        "dry_run": not confirm,
        "used_today": used,
        "daily_limit": limit,
        "reserve": ctx.cfg.reserve,
        "slots_usable_now": usable,
        "late": live.late,
        "late_note": LATE_NOTE if live.late else None,
        "entries": [],
        "error": None,
    }
    stop = False
    for row, e, key in plan:
        if row["action"] == "send" and confirm and not stop:
            try:
                row.update(_send(ctx, e, key, by))
            except LimitError as err:  # slots ran out meanwhile: stop cleanly
                row.update(action="skip", reason=err.message)
                stop = True
            except CkError as err:
                row.update(action="failed", reason=err.message)
                result["error"] = err.to_dict()
                stop = True
        elif row["action"] == "send" and confirm and stop:
            row.update(action="skip", reason="stopped after an earlier problem")
        result["entries"].append(row)
    result["sent"] = sum(1 for r in result["entries"] if r.get("result") == "sent")
    result["planned"] = sum(1 for r in result["entries"] if r["action"] == "send")
    return result


# ---------------------------------------------------------------------------
# log / export
# ---------------------------------------------------------------------------
LOG_LABELS = {
    "submit_sent": "sent",
    "submit_failed": "failed",
    "submit_refused": "refused",
    "submit_unknown": "unclear",
    "submit_unconfirmed": "unclear",
    "submit_ambiguous": "unclear",
}
UNCLEAR_HINT = "unclear: check `ck subs --sync`"


def log(ctx: Context, limit: int = 20, by: str | None = None, since: str | None = None) -> dict:
    since_dt = _since_date(since, "log")
    rows = [e for e in ctx.store.events() if e["kind"] in LOG_LABELS and e["competition"] == ctx.cfg.competition]
    if by is not None:
        rows = [e for e in rows if e["data"].get("by") == by]
    if since_dt is not None:
        rows = [e for e in rows if parse_iso(e["ts_utc"]) >= since_dt]
    out = []
    for e in rows:
        label = LOG_LABELS[e["kind"]]
        detail = e["data"].get("error") or e["data"].get("reason")
        if label == "unclear":
            what = {
                "submit_unknown": "Kaggle did not confirm it",
                "submit_unconfirmed": "Kaggle never listed it, so ck released it for retry",
                "submit_ambiguous": "two attempts share one Kaggle submission",
            }[e["kind"]]
            detail = f"{UNCLEAR_HINT} ({what})"
        out.append(
            {
                "time_utc": e["ts_utc"],
                "result": label,
                "by": e["data"].get("by"),
                "message": e["data"].get("message"),
                "target": e["data"].get("target"),
                "ref": e["data"].get("ref"),
                "detail": detail,
            }
        )
    filters = {"by": by, "since": since} if by is not None or since is not None else None
    return {"competition": ctx.cfg.competition, "events": out[-limit:], "total": len(out), "filters": filters}


def config_show(ctx: Context) -> dict:
    """`ck config`: every setting, its effective value and where it came from. Reads only local files."""
    from . import userconf

    rows = []
    for key, spec in userconf.SPECS.items():
        value, source = ctx.cfg.settings.get(key, (ctx.cfg.get(key), "default"))
        if key == "watch.webhook" and value:
            value = "(set; hidden because it works like a password)"
        rows.append({"key": key, "value": value, "source": source, "help": spec.help})
    top = [
        {"key": "reserve", "value": ctx.cfg.reserve, "source": "ck.toml", "help": "Daily slots ck never uses."},
        {"key": "allow_submit", "value": ctx.cfg.allow_submit, "source": "ck.toml", "help": "false = read-only."},
        {"key": "check_notebook", "value": ctx.cfg.check_notebook, "source": "ck.toml", "help": "Notebook check."},
    ]
    return {
        "competition": ctx.cfg.competition,
        "ck_toml": str(ctx.cfg.root / "ck.toml"),
        "user_toml": str(ctx.cfg.user_path) if ctx.cfg.user_path else None,
        "user_toml_exists": bool(ctx.cfg.user_path and ctx.cfg.user_path.is_file()),
        "state_dir": str(ctx.cfg.state_dir),
        "settings": top + rows,
        "unknown": [k for k in userconf.ASK_ONCE if ctx.cfg.get(k) is None],
    }


TABLES = ["lb_snapshot", "lb_row", "quota_snapshot", "events", "submit_keys", "profile_facts"]


def export(ctx: Context, fmt: str, out_dir: str, since: str | None = None) -> dict:
    if fmt not in ("csv", "json"):
        raise UsageError("--format must be csv or json.", "Example: ck export --format csv")
    since_dt = _since_date(since, "export")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    data = {t: [dict(r) for r in ctx.store.db.execute(f"SELECT * FROM {t}")] for t in TABLES}
    if since_dt is not None:
        for table in ("lb_snapshot", "quota_snapshot", "profile_facts", "events", "submit_keys"):
            column = {"events": "ts_utc", "submit_keys": "created_utc"}.get(table, "taken_utc")
            data[table] = [row for row in data[table] if parse_iso(row[column]) >= since_dt]
        # Leaderboard rows have no timestamp of their own.
        kept = {snap["id"] for snap in data["lb_snapshot"]}
        data["lb_row"] = [row for row in data["lb_row"] if row["snapshot_id"] in kept]
    files = []
    if fmt == "json":
        p = out / "ck-export.json"
        p.write_text(json.dumps({"schema": "ck/1", **data}, indent=2), encoding="utf-8")
        files.append(str(p))
    else:
        for t, rows in data.items():
            p = out / f"{t}.csv"
            with open(p, "w", newline="", encoding="utf-8") as f:
                cols = list(rows[0].keys()) if rows else [c[1] for c in ctx.store.db.execute(f"PRAGMA table_info({t})")]
                w = csv.DictWriter(f, fieldnames=cols)
                w.writeheader()
                w.writerows(rows)
            files.append(str(p))
    return {"format": fmt, "files": files, "rows": {t: len(r) for t, r in data.items()}}
