# Copyright 2026 James Liebel
# Licensed under the Apache License, Version 2.0. See LICENSE.
"""`ck queue`: push your notebooks one after another as Kaggle session slots free up.

Kaggle runs only a few batch sessions per account at once (queued ones count), per accelerator. `ck queue add`
copies a notebook folder's kernel-metadata.json and code file into .ck/queue/<id>/, so what you queued is what runs
even if you keep editing. `ck queue run --yes` then checks, every --interval seconds:

1. the runs it pushed (through `ck kernels`, which fetches each run's log and outputs when it ends),
2. how many sessions are busy per accelerator, against your cap,
3. and pushes the next waiting job, highest priority first, when its accelerator has a free slot.

If Kaggle refuses a push because all sessions are busy, the job waits and is tried again later: that is not a
failure. A push that got no clear answer is never repeated blindly: ck first looks for a new version on Kaggle.
Everything is saved in .ck/state.db, so the runner can be stopped (Ctrl-C) and started again at any time.
Without --yes, `ck queue run` checks once and only shows what it would push.

ck never cancels or deletes a notebook run, and never submits anything to a competition from here.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

from . import kernels as kernels_mod
from . import monitor as monitor_mod
from .core import CREDENTIAL_NAMES, Context
from .errors import ApiError, AuthError, UsageError
from .lock import try_lock
from .timeutil import iso, parse_iso

STATES = ("waiting", "pushing", "pushed", "ended", "failed")
ACCELERATORS = {"gpu": "gpu", "tpu": "tpu", "none": "cpu", "cpu": "cpu"}
LANGUAGES = ("python", "r", "rmarkdown")
KERNEL_TYPES = ("script", "notebook")
DEFAULT_INTERVAL = 600
MIN_INTERVAL = 60
MAX_BACKOFF = 3600
HOLD_AFTER_REFUSAL = timedelta(minutes=30)  # after Kaggle says "all sessions busy", leave that accelerator alone
UNCLEAR_SETTLE_AFTER = timedelta(minutes=30)  # no new version this long after an unclear push: push again
UNCLEAR_GIVE_UP = 3  # that many unclear pushes with no new version: stop and ask the person to look
# Kaggle's words when every batch session is taken. The first also says the cap, which ck then remembers.
SESSIONS_FULL = re.compile(r"Maximum batch (?:GPU|TPU|CPU)? ?session count|session count of \d+ reached", re.I)


# ---------------------------------------------------------------------------
# reading a notebook folder
# ---------------------------------------------------------------------------
def _bad(message: str, fix: str) -> UsageError:
    return UsageError(message, fix, id="notebook.folder")


def read_folder(folder: Path) -> dict:
    """Check a notebook folder the way `kaggle kernels push` will, before anything is queued or pushed.
    Returns {"ref", "code_file", "metadata", "accelerator", "accelerator_known"}."""
    meta_path = folder / "kernel-metadata.json"
    if not folder.is_dir():
        raise _bad(f"{folder} is not a folder.", "Give the folder that holds kernel-metadata.json.")
    if not meta_path.is_file():
        raise _bad(
            f"No kernel-metadata.json in {folder}.",
            "Create one with: kaggle kernels init -p <folder>, then set id, code_file, language and kernel_type.",
        )
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        raise _bad(
            f"kernel-metadata.json in {folder} isn't valid JSON ({e}).", "Fix the file, then add it again."
        ) from e
    if not isinstance(meta, dict):
        raise _bad(f"kernel-metadata.json in {folder} isn't a JSON object.", "Fix the file, then add it again.")
    ident = str(meta.get("id") or "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", ident):
        raise _bad(
            f'kernel-metadata.json needs "id": "owner/notebook-slug" (now: {ident or "missing"}).',
            'Set "id" to your username and the notebook slug, without a version, e.g. "alice/my-notebook".',
        )
    code = str(meta.get("code_file") or "")
    rel = kernels_mod._safe_name(code)
    if rel is None or rel.name.lower() in CREDENTIAL_NAMES:
        raise _bad(
            f'code_file "{code}" in kernel-metadata.json is missing or points outside the folder.',
            'Set "code_file" to the notebook or script file inside the folder, e.g. "train.ipynb".',
        )
    code_path = folder.joinpath(*rel.parts)
    if not code_path.is_file() or not kernels_mod._inside(folder, code_path):
        raise _bad(f"The code file {code_path} doesn't exist.", 'Fix "code_file" in kernel-metadata.json.')
    if str(meta.get("language", "")).lower() not in LANGUAGES:
        raise _bad(
            f'kernel-metadata.json needs "language": one of {", ".join(LANGUAGES)}.', 'Add e.g. "language": "python".'
        )
    if str(meta.get("kernel_type", "")).lower() not in KERNEL_TYPES:
        raise _bad(
            f'kernel-metadata.json needs "kernel_type": one of {", ".join(KERNEL_TYPES)}.',
            'Add e.g. "kernel_type": "notebook".',
        )
    acc, known = _accelerator(meta)
    return {
        "ref": ident.lower(),
        "code_file": str(rel),
        "metadata": meta,
        "accelerator": acc,
        "accelerator_known": known,
    }


def _accelerator(meta: dict) -> tuple[str, bool]:
    """gpu, tpu or cpu from the metadata, and whether ck is sure (a machine_shape it doesn't know is a guess)."""
    from .adapter import accelerator_of

    def on(key):
        return str(meta.get(key, "")).lower() == "true"

    shape = str(meta.get("machine_shape") or "").strip()
    acc = accelerator_of(shape, on("enable_gpu"), on("enable_tpu"))
    known = not shape or shape.lower().startswith(("tpu", "nvidia", "gpu")) or shape.lower() in ("none", "cpu")
    return acc, known


def _digest(folder: Path, code_file: str) -> str:
    h = hashlib.sha256()
    for path in (folder / "kernel-metadata.json", folder / code_file):
        h.update(path.read_bytes())
    return h.hexdigest()[:12]


def _snapshot_dir(ctx: Context, job_id: int) -> Path:
    return ctx.cfg.state_dir / "queue" / str(job_id)


def _locate(ctx: Context, folder: str, from_cli: bool, allow_outside: bool) -> Path:
    """The folder, resolved like `ck submit` resolves a file: agents and relative paths use the project folder."""
    p = Path(folder).expanduser()
    if not p.is_absolute():
        in_cwd = Path.cwd() / p
        p = in_cwd if (from_cli and in_cwd.exists()) else ctx.cfg.root / p
    p = p.resolve()
    kaggle_dir = (Path.home() / ".kaggle").resolve()
    if p == kaggle_dir or kaggle_dir in p.parents:
        raise _bad("Refusing to queue a folder inside ~/.kaggle (it holds your login).", "Use your notebook folder.")
    root = ctx.cfg.root.resolve()
    if not allow_outside and p != root and root not in p.parents:
        fix = "Move or copy the notebook folder into the project folder."
        if from_cli:
            fix += " Or, if you meant it, add --allow-outside."
        raise _bad(f"The folder {p} is outside the project folder ({root}).", fix)
    return p


# ---------------------------------------------------------------------------
# add / remove / list
# ---------------------------------------------------------------------------
def add(
    ctx: Context,
    folder: str,
    priority: int = 0,
    accelerator: str | None = None,
    by: str = "cli",
    from_cli: bool = False,
    allow_outside: bool = False,
) -> dict:
    """`ck queue add <folder>`: check the folder and copy what gets pushed into .ck/queue/<id>/. Local only."""
    path = _locate(ctx, folder, from_cli, allow_outside)
    info = read_folder(path)
    acc = info["accelerator"]
    if accelerator:
        wanted = ACCELERATORS.get(accelerator.lower())
        if wanted is None:
            raise UsageError(f"Unknown accelerator '{accelerator}'.", "Use gpu, tpu or none.")
        if info["accelerator_known"] and wanted != acc:
            raise _bad(
                f"kernel-metadata.json makes this a {acc.upper()} run, but you asked for {wanted.upper()}. "
                "Kaggle runs what the metadata says, so ck would count it against the wrong session cap.",
                "Change enable_gpu / enable_tpu / machine_shape in kernel-metadata.json, or leave out --accelerator.",
            )
        acc = wanted
    elif not info["accelerator_known"]:
        raise _bad(
            f"ck doesn't know the machine_shape \"{info['metadata'].get('machine_shape')}\", so it can't tell which "
            "session cap the run counts against.",
            "Say it: --accelerator gpu, --accelerator tpu or --accelerator none.",
        )
    now = iso(ctx.now())
    with ctx.store.db:
        cur = ctx.store.db.execute(
            "INSERT INTO push_queue (ref, source, digest, accelerator, priority, state, added_utc, added_by,"
            " updated_utc) VALUES (?,?,?,?,?,?,?,?,?)",
            (info["ref"], str(path), "", acc, int(priority), "waiting", now, by, now),
        )
        job_id = int(cur.lastrowid)
        snap = _snapshot_dir(ctx, job_id)
        try:
            if snap.exists():  # left over from a job that was never saved: it isn't anyone's
                shutil.rmtree(snap)
            (snap / info["code_file"]).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path / "kernel-metadata.json", snap / "kernel-metadata.json")
            shutil.copyfile(path / info["code_file"], snap / info["code_file"])
            digest = _digest(snap, info["code_file"])
        except OSError as e:
            shutil.rmtree(snap, ignore_errors=True)
            raise UsageError(
                f"ck couldn't copy the notebook into {snap} ({e}).", "Check the folder's permissions."
            ) from e
        ctx.store.db.execute("UPDATE push_queue SET digest=? WHERE id=?", (digest, job_id))
    ahead = ctx.store.db.execute(
        "SELECT COUNT(*) FROM push_queue WHERE state='waiting' AND accelerator=? AND id<>?"
        " AND (priority>? OR (priority=? AND id<?))",
        (acc, job_id, int(priority), int(priority), job_id),
    ).fetchone()[0]
    return {"job": _job_dict(ctx, _get(ctx, job_id)), "ahead": ahead}


def _get(ctx: Context, job_id: int):
    row = ctx.store.db.execute("SELECT * FROM push_queue WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise UsageError(f"There is no queue job {job_id}.", "See the job numbers with: ck queue list")
    return row


def remove(ctx: Context, ids: list[int]) -> dict:
    """`ck queue remove <id>`: take jobs off the queue. A run already on Kaggle keeps going (ck never cancels)."""
    removed, notes = [], []
    for job_id in ids:
        row = _get(ctx, job_id)
        if row["state"] in ("pushing", "pushed"):
            notes.append(
                f"Job {job_id} ({row['ref']}) is already on Kaggle; it keeps running and ck kernels still tracks it. "
                f"ck never cancels runs: stop it on https://www.kaggle.com/code/{row['ref']} if you need to."
            )
        with ctx.store.db:
            ctx.store.db.execute("DELETE FROM push_queue WHERE id=?", (job_id,))
        shutil.rmtree(_snapshot_dir(ctx, job_id), ignore_errors=True)  # ck's own copy only
        removed.append({"id": job_id, "ref": row["ref"], "state": row["state"]})
    return {"removed": removed, "notes": notes}


def _job_dict(ctx: Context, r) -> dict:
    d = {k: r[k] for k in r.keys()}
    d["folder"] = d.pop("source")
    d["copy"] = str(_snapshot_dir(ctx, r["id"]))
    d["url"] = f"https://www.kaggle.com/code/{r['ref']}"
    if r["version"]:
        k = kernels_mod._row(ctx, r["ref"], r["version"])
        d["kaggle_status"] = k["status"] if k else None
        d["fetched_dir"] = k["fetched_dir"] if k else None
    else:
        d["kaggle_status"] = d["fetched_dir"] = None
    return d


def listing(ctx: Context, limit: int = 30) -> dict:
    """`ck queue list`: waiting and active jobs first (in push order), then the newest finished ones. Local only."""
    rows = ctx.store.db.execute(
        "SELECT * FROM push_queue ORDER BY CASE state WHEN 'pushing' THEN 0 WHEN 'pushed' THEN 0"
        " WHEN 'waiting' THEN 1 ELSE 2 END, CASE WHEN state='waiting' THEN -priority ELSE 0 END,"
        " CASE WHEN state IN ('ended','failed') THEN -id ELSE id END LIMIT ?",
        (max(1, int(limit)),),
    ).fetchall()
    counts = {s: 0 for s in STATES}
    for r in ctx.store.db.execute("SELECT state, COUNT(*) AS n FROM push_queue GROUP BY state"):
        counts[r["state"]] = r["n"]
    return {
        "competition": ctx.cfg.competition,
        "jobs": [_job_dict(ctx, r) for r in rows],
        "counts": counts,
        "total": sum(counts.values()),
        "holds": _holds(ctx),
        "runner_last_pass_utc": ctx.store.get_state("queue.last_pass_utc"),
    }


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------
def _holds(ctx: Context) -> dict:
    out = {}
    for acc in ("gpu", "tpu", "cpu"):
        h = ctx.store.get_state(f"queue.hold.{acc}")
        if h and parse_iso(h["until"]) > ctx.now():
            out[acc] = h
    return out


def _hold(ctx: Context, acc: str, why: str) -> None:
    until = ctx.now() + HOLD_AFTER_REFUSAL
    ctx.store.put_state(f"queue.hold.{acc}", {"until": iso(until), "why": why}, iso(ctx.now()))


def caps(ctx: Context, max_gpu: int | None = None, max_tpu: int | None = None, max_cpu: int | None = None) -> dict:
    """Sessions at once per accelerator: your flag, else the cap Kaggle's own message told ck, else user.toml.
    CPU has no cap unless you give one (Kaggle's refusal still holds a job)."""
    out = {}
    for acc, flag in (("gpu", max_gpu), ("tpu", max_tpu)):
        learned = ctx.store.get_state(f"learned.{acc}_sessions")
        if flag is not None:
            out[acc] = {"cap": max(0, int(flag)), "from": "--max-" + acc}
        elif learned is not None:
            out[acc] = {"cap": int(learned), "from": "Kaggle's message"}
        else:
            out[acc] = {"cap": int(ctx.cfg.get(f"account.{acc}_sessions")), "from": f"account.{acc}_sessions"}
    out["cpu"] = {
        "cap": None if max_cpu is None else max(0, int(max_cpu)),
        "from": None if max_cpu is None else "--max-cpu",
    }
    return out


def _set(ctx: Context, job_id: int, **sets) -> None:
    sets["updated_utc"] = iso(ctx.now())
    cols = ", ".join(f"{k}=?" for k in sets)
    with ctx.store.db:
        ctx.store.db.execute(f"UPDATE push_queue SET {cols} WHERE id=?", (*sets.values(), job_id))


def _sync_pushed(ctx: Context) -> list[dict]:
    """Jobs whose run ended on Kaggle become ended (or wait again if Kaggle never started them: sessions full)."""
    out = []
    for job in ctx.store.db.execute("SELECT * FROM push_queue WHERE state='pushed'").fetchall():
        k = kernels_mod._row(ctx, job["ref"], job["version"])
        if k is None or not k["tracked"]:
            note = "No longer tracked (ck kernels untrack), so ck stopped following this run."
            _set(ctx, job["id"], state="ended", ended_utc=iso(ctx.now()), note=note)
            out.append({"id": job["id"], "ref": job["ref"], "version": job["version"], "result": None})
            continue
        if k["status"] not in kernels_mod.ENDED:
            continue
        failure = k["failure"] or ""
        if k["status"] == "error" and SESSIONS_FULL.search(failure):
            kernels_mod._learn_session_cap(ctx, failure)
            _hold(ctx, job["accelerator"], failure[:200])
            _set(
                ctx,
                job["id"],
                state="waiting",
                version=None,
                pushed_utc=None,
                holds=job["holds"] + 1,
                note=f"Kaggle didn't start v{job['version']}: {failure[:200]}. It waits for a free slot.",
            )
            out.append({"id": job["id"], "ref": job["ref"], "version": job["version"], "result": "held"})
            continue
        note = f"Log and outputs: {k['fetched_dir']}" if k["fetched_dir"] else None
        if k["status"] == "error" and failure:
            note = f"{failure[:200]}" + (f" ({note})" if note else "")
        _set(ctx, job["id"], state="ended", result=k["status"], ended_utc=k["ended_utc"] or iso(ctx.now()), note=note)
        out.append({"id": job["id"], "ref": job["ref"], "version": job["version"], "result": k["status"]})
    return out


def _track(ctx: Context, ref: str, version: int, acc: str) -> None:
    """Watch the pushed version like `ck kernels track` does, so its log and outputs are fetched when it ends."""
    if not kernels_mod._upsert(ctx, ref, version, "queue", acc, status="queued"):  # already seen (discovery)
        with ctx.store.db:
            ctx.store.db.execute(
                "UPDATE kernels SET how='queue', tracked=1, updated_utc=? WHERE ref=? AND version=?",
                (iso(ctx.now()), ref, version),
            )


def _settle_unclear(ctx: Context) -> list[dict]:
    """A push that got no clear answer: adopt the new version if Kaggle shows one, else push again after 30 min."""
    out = []
    for job in ctx.store.db.execute("SELECT * FROM push_queue WHERE state='pushing'").fetchall():
        info = ctx.adapter.kernel_info(job["ref"])
        before = job["version_before"] or 0
        if info is not None and info.version > before:
            _track(ctx, job["ref"], info.version, job["accelerator"])
            _set(ctx, job["id"], state="pushed", version=info.version, note="Found the new version on Kaggle.")
            out.append({"id": job["id"], "ref": job["ref"], "version": info.version, "result": "pushed"})
        elif job["pushed_utc"] and ctx.now() - parse_iso(job["pushed_utc"]) >= UNCLEAR_SETTLE_AFTER:
            tries = job["unclear"] + 1
            if tries >= UNCLEAR_GIVE_UP:
                note = (
                    f"{tries} pushes got no clear answer and Kaggle shows no new version, so ck stopped trying. "
                    f"Try it by hand to see Kaggle's message: kaggle kernels push -p {_snapshot_dir(ctx, job['id'])}"
                )
                _set(ctx, job["id"], state="failed", pushed_utc=None, unclear=tries, note=note)
                out.append({"id": job["id"], "ref": job["ref"], "version": None, "result": "failed"})
                continue
            note = "Kaggle shows no new version 30 minutes after an unclear push, so it waits to be pushed again."
            _set(ctx, job["id"], state="waiting", pushed_utc=None, unclear=tries, note=note)
            out.append({"id": job["id"], "ref": job["ref"], "version": None, "result": "waiting"})
    return out


def _usable_hours(ctx: Context, cache: dict, acc: str) -> float | None:
    """GPU/TPU hours left this week after running sessions and your reserve (one quota read per pass)."""
    if "quota" not in cache:
        cache["quota"] = ctx.adapter.quota()
    q = cache["quota"]
    if q is None:
        return None
    total, used, held = (
        (q.gpu_total_h, q.gpu_used_h, q.gpu_reserved_h)
        if acc == "gpu"
        else (q.tpu_total_h, q.tpu_used_h, q.tpu_reserved_h)
    )
    return max(0.0, total - used - held) - float(ctx.cfg.get(f"quota.reserve_{acc}_h"))


def run_pass(ctx: Context, confirm: bool = False, limits: dict | None = None) -> dict:
    """One pass: check runs, settle, count sessions, push what fits (only with confirm). Returns what happened."""
    limits = limits or caps(ctx)
    alerts = kernels_mod.check(ctx)["alerts"]
    ended = _sync_pushed(ctx)
    settled = _settle_unclear(ctx)
    active = dict(kernels_mod.active_sessions(ctx))
    for r in ctx.store.db.execute("SELECT accelerator, COUNT(*) AS n FROM push_queue WHERE state='pushing' GROUP BY 1"):
        active[r["accelerator"]] = active.get(r["accelerator"], 0) + r["n"]  # an unclear push may hold a slot
    holds = _holds(ctx)
    waiting = ctx.store.db.execute(
        "SELECT * FROM push_queue WHERE state='waiting' ORDER BY priority DESC, id"
    ).fetchall()
    pushed, planned, held, failed = [], [], [], []
    blocked: dict[str, str] = {}  # accelerator -> why nothing more goes there this pass (keeps priority order)
    quota_cache: dict = {}
    stop_all = None
    for job in waiting:
        acc = job["accelerator"]
        item = {"id": job["id"], "ref": job["ref"], "accelerator": acc, "priority": job["priority"]}
        why = stop_all or blocked.get(acc)
        cap = limits[acc]["cap"]
        if why is None and acc in holds:
            until = holds[acc]["until"]
            why = f"Kaggle said all {acc.upper()} sessions were busy; ck waits until {until} before trying again."
        if why is None and cap is not None and active.get(acc, 0) >= cap:
            why = f"All {cap} {acc.upper()} session(s) busy (queued runs count)."
        if why is None and acc in ("gpu", "tpu"):
            hours = _usable_hours(ctx, quota_cache, acc)
            if hours is not None and hours <= 0:
                why = f"No usable {acc.upper()} hours left this week (after your reserve)."
        if why is not None:
            blocked[acc] = why
            held.append({**item, "why": why})
            continue
        if not confirm:
            planned.append(item)
            active[acc] = active.get(acc, 0) + 1
            continue
        outcome = _push_one(ctx, job)
        if outcome["result"] == "pushed":
            pushed.append({**item, "version": outcome["version"]})
            active[acc] = active.get(acc, 0) + 1
        elif outcome["result"] == "unclear":
            held.append({**item, "why": outcome["why"]})
            active[acc] = active.get(acc, 0) + 1
        elif outcome["result"] == "held":
            blocked[acc] = outcome["why"]
            held.append({**item, "why": outcome["why"]})
        elif outcome["result"] == "rate_limited":
            stop_all = outcome["why"]
            held.append({**item, "why": outcome["why"]})
        else:
            failed.append({**item, "why": outcome["why"]})
    now = iso(ctx.now())
    if confirm:
        ctx.store.put_state("queue.last_pass_utc", now, now)
    counts = {s: 0 for s in STATES}
    for r in ctx.store.db.execute("SELECT state, COUNT(*) AS n FROM push_queue GROUP BY state"):
        counts[r["state"]] = r["n"]
    sessions = {
        acc: {"active": active.get(acc, 0) - sum(1 for p in planned if p["accelerator"] == acc), **limits[acc]}
        for acc in ("gpu", "tpu", "cpu")
    }
    return {
        "checked_utc": now,
        "dry_run": not confirm,
        "pushed": pushed,
        "would_push": planned,
        "held": held,
        "failed": failed,
        "ended": ended,
        "settled": settled,
        "alerts": [a for a in alerts if a],
        "sessions": sessions,
        "waiting": counts["waiting"],
        "active": counts["pushing"] + counts["pushed"],
        "counts": counts,
    }


def _push_one(ctx: Context, job) -> dict:
    """Push one job. Returns {"result": pushed | unclear | held | rate_limited | failed, "version", "why"}."""
    snap = _snapshot_dir(ctx, job["id"])
    try:
        info = read_folder(snap)
        if info["ref"] != job["ref"]:
            raise _bad(
                f"The queued copy now says id {info['ref']}, not {job['ref']}.", "Remove the job and add it again."
            )
    except UsageError as e:
        _set(ctx, job["id"], state="failed", note=f"{e.message} {e.fix}")
        return {"result": "failed", "why": e.message}
    current = ctx.adapter.kernel_info(job["ref"])
    before = current.version if current else 0
    # Saved before the call: if ck stops mid-push, the next pass looks for the new version instead of pushing again.
    _set(ctx, job["id"], state="pushing", version_before=before, pushed_utc=iso(ctx.now()), note=None)
    try:
        res = ctx.adapter.push_kernel(snap)
    except ApiError as e:
        return _refused(ctx, job, e.message, e.definite, e.status, e.fix)
    except AuthError as e:
        if getattr(e, "status", None) != 403:
            _set(ctx, job["id"], state="waiting", pushed_utc=None, note=e.message)
            raise  # the login itself is broken: stop the runner, the fix says what to do
        return _refused(ctx, job, e.message, True, 403, e.fix)
    if res.error:
        return _refused(ctx, job, res.error, True, None, "")
    if not res.version:
        _set(ctx, job["id"], note="Kaggle took the push but didn't say the version; ck looks it up next pass.")
        return {"result": "unclear", "why": "Kaggle didn't say the new version number; ck looks it up next pass."}
    ref = (res.ref or job["ref"]).lower()
    ref = ref if "/" in ref else job["ref"]
    _track(ctx, ref, res.version, job["accelerator"])
    _set(ctx, job["id"], state="pushed", version=res.version, note=res.url or None)
    return {"result": "pushed", "version": res.version}


def _refused(ctx: Context, job, message: str, definite: bool, status: int | None, fix: str) -> dict:
    if SESSIONS_FULL.search(message or ""):
        kernels_mod._learn_session_cap(ctx, message)
        _hold(ctx, job["accelerator"], message[:200])
        why = f"Kaggle says all {job['accelerator'].upper()} sessions are busy: {message[:200]}"
        _set(ctx, job["id"], state="waiting", pushed_utc=None, holds=job["holds"] + 1, note=why)
        return {"result": "held", "why": why}
    if status == 429:
        why = "Kaggle said too many requests (HTTP 429); ck tries again at the next pass."
        _set(ctx, job["id"], state="waiting", pushed_utc=None, note=why)
        return {"result": "rate_limited", "why": why}
    if not definite:
        why = f"No clear answer from Kaggle ({message[:160]}). ck looks for a new version before pushing again."
        _set(ctx, job["id"], note=why)
        return {"result": "unclear", "why": why}
    why = f"Kaggle refused the push: {message[:300]}"
    hint = fix or "Check kernel-metadata.json (id, data sources, accelerator), then add the folder again."
    if status == 403:
        hint = (
            "Check that the id in kernel-metadata.json is your own notebook and that your account may use this "
            "accelerator."
        )
    _set(ctx, job["id"], state="failed", pushed_utc=None, note=f"{why} {hint}")
    return {"result": "failed", "why": why}


def run(
    ctx: Context,
    confirm: bool = False,
    once: bool = False,
    interval: int | None = None,
    limits: dict | None = None,
    report: Callable[[dict], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    max_passes: int | None = None,
    quiet: bool = False,
) -> dict:
    """`ck queue run`: passes until nothing waits and nothing runs (or once). Without confirm: one dry pass.
    One runner per project folder; a second one exits at once."""
    report = report or (lambda d: None)
    if confirm and not ctx.cfg.allow_submit:
        raise UsageError(
            "allow_submit = false in ck.toml, so ck doesn't push notebooks either (the project is read-only).",
            "Set allow_submit = true in ck.toml to let ck queue run push, or run without --yes to see the plan.",
            id="submit.off",
        )
    limits = limits or caps(ctx)
    base = max(MIN_INTERVAL, int(interval or DEFAULT_INTERVAL))
    with try_lock(ctx.cfg.state_dir / "queue.lock") as got:
        if not got:
            raise UsageError(
                "Another ck queue run is already working on this folder's queue.",
                "Let it run (ck queue list shows its progress), or stop it first with Ctrl-C in its window.",
                id="usage.queue_running",
            )
        passes, wait, last, stopped = 0, base, None, False
        totals = {"pushed": [], "ended": [], "failed": []}
        try:
            while True:
                try:
                    last = run_pass(ctx, confirm, limits)
                except ApiError as e:
                    if once or not confirm or (e.definite and e.status != 429):
                        raise
                    wait = min(wait * 2, max(MAX_BACKOFF, base))
                    report({"error": e.to_dict(), "next_pass_s": wait})
                    sleep(wait)
                    continue
                passes += 1
                wait = base
                for key in totals:
                    totals[key] += last[key]
                if confirm:
                    last["notified"] = monitor_mod.deliver(ctx, last["alerts"], skip=quiet)
                idle = last["waiting"] == 0 and last["active"] == 0
                done = not confirm or once or idle or (max_passes is not None and passes >= max_passes)
                last["next_pass_s"] = None if done else base
                report(last)
                if done:
                    break
                sleep(base)
        except KeyboardInterrupt:
            stopped = True
    return {
        "competition": ctx.cfg.competition,
        "dry_run": not confirm,
        "passes": passes,
        "stopped": stopped,
        "last": last,
        **totals,
        "waiting": last["waiting"] if last else None,
        "active": last["active"] if last else None,
    }
