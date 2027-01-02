# Copyright 2026 James Liebel
# Licensed under the Apache License, Version 2.0. See LICENSE.
"""`ck kernels`: watch your notebook runs on Kaggle.

ck tracks notebook versions you name (`ck kernels track owner/slug`) and, unless [kernels] discover = false, your
notebooks that ran in the last day. Each check reads the status of the versions that are still queued or running.
When one ends, ck fetches its log and the outputs you asked for into .ck/kernels/<owner>__<slug>/v<N>/, scans the
log for errors and secrets, and keeps a row per version: the version history Kaggle doesn't keep.

This module never cancels, deletes, restarts or pushes a notebook. Reads only, plus local files. (Pushing lives in
pushqueue.py, behind `ck queue run --yes`; nothing in ck cancels or deletes a run.)
"""

from __future__ import annotations

import fnmatch
import json
import re
import shutil
from datetime import timedelta
from pathlib import Path, PurePosixPath, PureWindowsPath

from . import scan as scan_mod
from .core import Context, record_alert
from .errors import UsageError
from .timeutil import human_delta, iso, parse_iso

ACTIVE = ("unknown", "queued", "running")
ENDED = ("complete", "error", "cancelled", "missing")
DISCOVER_EVERY = timedelta(minutes=30)
DISCOVER_WINDOW = timedelta(hours=24)
DISCOVER_LOOKUPS = 10  # get_kernel calls per discovery pass, at most
SESSION_CAP = re.compile(r"Maximum batch (GPU|TPU) session count of (\d+)", re.I)
REF = re.compile(r"^(?:https?://(?:www\.)?kaggle\.com/code/)?([\w.-]+)/([\w.-]+?)(?:/(?:versions/)?v?(\d+))?/?$")


def parse_ref(text: str) -> tuple[str, int | None]:
    """owner/slug, owner/slug/v3, owner/slug/3 or a kaggle.com/code/... link -> ("owner/slug", 3 or None)."""
    m = REF.match((text or "").strip())
    if not m:
        raise UsageError(
            f"'{text}' doesn't look like a notebook.",
            "Use owner/notebook-name (from its URL), optionally with a version: alice/my-notebook/v3",
        )
    return f"{m.group(1)}/{m.group(2)}".lower(), int(m.group(3)) if m.group(3) else None


def _page(ref: str) -> str:
    return f"https://www.kaggle.com/code/{ref}"


def _row(ctx: Context, ref: str, version: int):
    return ctx.store.db.execute("SELECT * FROM kernels WHERE ref=? AND version=?", (ref, version)).fetchone()


def _upsert(ctx: Context, ref: str, version: int, how: str, accelerator: str | None, status: str = "unknown") -> bool:
    now = iso(ctx.now())
    with ctx.store.db:
        cur = ctx.store.db.execute(
            "INSERT OR IGNORE INTO kernels (ref, version, how, tracked, accelerator, first_seen_utc, status,"
            " updated_utc) VALUES (?,?,?,?,?,?,?,?)",
            (ref, version, how, 1, accelerator, now, status, now),
        )
        if cur.rowcount == 0 and how == "track":  # tracking by hand turns a discovered or untracked row back on
            ctx.store.db.execute(
                "UPDATE kernels SET tracked=1, how='track', updated_utc=? WHERE ref=? AND version=?",
                (now, ref, version),
            )
    return cur.rowcount == 1


def track(ctx: Context, text: str) -> dict:
    """Start watching a notebook version. Without a version, the newest one (one read to find it)."""
    ref, version = parse_ref(text)
    accelerator = None
    if version is None:
        info = ctx.adapter.kernel_info(ref)
        if info is None or not info.version:
            raise UsageError(
                f"Kaggle has no notebook {ref} that you can see.",
                f"Check the name in its URL ({_page(ref)}), or give the version: ck kernels track {ref}/v1",
                id="api.not_found",
            )
        version, accelerator = info.version, info.accelerator
    else:  # the machine type decides which session cap the run counts against
        info = ctx.adapter.kernel_info(ref)
        accelerator = info.accelerator if info else None
    new = _upsert(ctx, ref, version, "track", accelerator)
    return {"ref": ref, "version": version, "new": new, "note": None if new else "Already tracked."}


def untrack(ctx: Context, text: str) -> dict:
    """Stop watching a notebook (every version, or one). Its history stays."""
    ref, version = parse_ref(text)
    sql, args = "UPDATE kernels SET tracked=0 WHERE ref=?", [ref]
    if version is not None:
        sql, args = sql + " AND version=?", [ref, version]
    with ctx.store.db:
        n = ctx.store.db.execute(sql, args).rowcount
    return {"ref": ref, "version": version, "untracked": n}


def _discover(ctx: Context) -> list[str]:
    """Add your notebooks that ran in the last day (at most every 30 minutes; one Kaggle call)."""
    if not ctx.cfg.get("kernels.discover"):
        return []
    last = ctx.store.get_state("kernels_discovered_utc")
    now = ctx.now()
    if last and now - parse_iso(last) < DISCOVER_EVERY:
        return []
    found, lookups = [], 0
    for k in ctx.adapter.my_kernels(20):
        if not k.last_run or now - k.last_run > DISCOVER_WINDOW:
            continue
        if not k.version and lookups < DISCOVER_LOOKUPS:  # Kaggle's list leaves out the version and the machine
            lookups += 1
            k = ctx.adapter.kernel_info(k.ref) or k
        if k.version and _upsert(ctx, k.ref.lower(), k.version, "discover", k.accelerator):
            found.append(f"{k.ref.lower()}/v{k.version}")
    ctx.store.put_state("kernels_discovered_utc", iso(now), iso(now))
    return found


def _alert(ctx: Context, type_: str, ref: str, version: int, text: str, **data) -> dict | None:
    return record_alert(ctx, type_, f"{ref}:{version}", text, {"ref": ref, "version": version, **data})


def check(ctx: Context) -> dict:
    """One check of every tracked version that is still queued or running. Fetches and scans the ones that ended.
    Returns {"alerts": [...], "discovered": [...]}. Kaggle calls: 1 per active version, plus discovery and fetches."""
    discovered = _discover(ctx)
    alerts: list[dict] = []
    now = ctx.now()
    long_after = timedelta(hours=float(ctx.cfg.get("kernels.queued_alert_h")))
    rows = ctx.store.db.execute(
        "SELECT * FROM kernels WHERE tracked=1 AND status IN ('unknown','queued','running') ORDER BY first_seen_utc"
    ).fetchall()
    for row in rows:
        ref, v = row["ref"], row["version"]
        run = ctx.adapter.kernel_status(ref, v)
        status = run.status if run.status in ACTIVE + ENDED else "unknown"  # a new Kaggle status: ask again later
        sets = {"status": status, "updated_utc": iso(now)}
        if not row["accelerator"] and status in ("queued", "running"):
            info = ctx.adapter.kernel_info(ref)
            if info:
                sets["accelerator"] = info.accelerator
        seen_active = row["status"] in ("queued", "running") or row["how"] in ("track", "queue")
        if status == "queued":
            if not row["queued_since_utc"]:
                sets["queued_since_utc"] = iso(now)
                alerts.append(_alert(ctx, "kernel.queued", ref, v, f"Queued: {ref} v{v}"))
            elif now - parse_iso(row["queued_since_utc"]) >= long_after:
                waited = human_delta((now - parse_iso(row["queued_since_utc"])).total_seconds())
                alerts.append(
                    _alert(
                        ctx,
                        "kernel.queued_long",
                        ref,
                        v,
                        f"{ref} v{v} has been queued for about {waited}. ck never cancels anything; to stop it, "
                        f"open {_page(ref)}. A queued run holds one of your session slots.",
                    )
                )
        elif status == "running" and not row["running_since_utc"]:
            sets["running_since_utc"] = iso(now)
            alerts.append(_alert(ctx, "kernel.running", ref, v, f"Running: {ref} v{v}"))
        elif status in ENDED:
            sets["ended_utc"] = iso(now)
            if run.failure:
                sets["failure"] = scan_mod.redact(run.failure)[:500]
                _learn_session_cap(ctx, run.failure)
            if status == "missing" or not seen_active:
                pass  # first seen already ended (an older discovered run): keep the row, fetch only on request
            else:
                done = _fetch(ctx, ref, v, row)
                sets.update(done["sets"])
                alerts += [a for a in [_end_alert(ctx, ref, v, status, run.failure, done)] if a]
                alerts += done["alerts"]
        _update(ctx, ref, v, sets)
    return {"alerts": [a for a in alerts if a], "discovered": discovered}


def _learn_session_cap(ctx: Context, text: str) -> None:
    """Kaggle's "Maximum batch GPU session count of N reached" tells ck your real cap."""
    m = SESSION_CAP.search(text or "")
    if m:
        ctx.store.put_state(f"learned.{m.group(1).lower()}_sessions", int(m.group(2)), iso(ctx.now()))


def _update(ctx: Context, ref: str, version: int, sets: dict) -> None:
    cols = ", ".join(f"{k}=?" for k in sets)
    with ctx.store.db:
        ctx.store.db.execute(f"UPDATE kernels SET {cols} WHERE ref=? AND version=?", (*sets.values(), ref, version))


def _end_alert(ctx: Context, ref: str, v: int, status: str, failure: str, done: dict) -> dict | None:
    ran = f" after about {human_delta(done['runtime_s'])}" if done.get("runtime_s") else ""
    where = f" Log and outputs: {done['dir']}" if done.get("dir") else ""
    if status == "complete":
        return _alert(ctx, "kernel.complete", ref, v, f"Finished: {ref} v{v}{ran}.{where}", dir=done.get("dir"))
    if status == "cancelled":
        return _alert(ctx, "kernel.cancelled", ref, v, f"Cancelled: {ref} v{v}.")
    why = scan_mod.redact(failure.strip().splitlines()[0])[:200] if failure.strip() else ""
    last = done.get("tail", [])[-5:]
    text = f"Failed: {ref} v{v}{ran}" + (f": {why}" if why else "") + "." + where
    return _alert(ctx, "kernel.error", ref, v, text, failure=why, last_lines=last, dir=done.get("dir"))


WINDOWS_RESERVED = re.compile(r"(?i)^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?$")


def _safe_name(name: str) -> PurePosixPath | None:
    """An output path that stays inside the version folder, or None. Checked with both POSIX and Windows rules:
    no absolute path, no drive (D:/x, C:x), no UNC share (\\\\server\\share), no "..", no colon anywhere (a
    Windows alternate data stream), no reserved device name (CON, NUL, COM1...), no control characters."""
    if not name or any(ord(c) < 32 for c in name) or ":" in name:
        return None
    if PureWindowsPath(name).anchor or PurePosixPath(name).is_absolute() or name.startswith(("\\", "/")):
        return None
    p = PurePosixPath(name.replace("\\", "/"))
    parts = [part for part in p.parts if part not in ("", ".")]
    if not parts or any(part == ".." or WINDOWS_RESERVED.match(part) or part.endswith((" ", ".")) for part in parts):
        return None
    return PurePosixPath(*parts)


def _inside(base: Path, target: Path) -> bool:
    """The final, resolved path is inside base (follows any link already on disk)."""
    try:
        return target.resolve().is_relative_to(base.resolve())
    except (OSError, ValueError):
        return False


TEXT_OUTPUTS = (".log", ".txt", ".json", ".csv", ".md", ".yaml", ".yml", ".cfg", ".ini", ".env", ".out", ".err")
TEXT_SCAN_MAX = 5 * 1024 * 1024


def _mask_text_file(path: Path) -> list[dict]:
    """Mask secrets in a fetched text output, in place. Returns what was found (masked)."""
    if path.suffix.lower() not in TEXT_OUTPUTS or path.stat().st_size > TEXT_SCAN_MAX:
        return []
    text = path.read_text(encoding="utf-8", errors="replace")
    found = scan_mod.find_secrets(text, limit=50)
    if found:
        path.write_text(scan_mod.redact(text), encoding="utf-8")
    return found


def _fetch(ctx: Context, ref: str, v: int, row=None) -> dict:
    """Fetch the log (always) and the outputs matching [kernels] fetch (up to fetch_max_mb) for one version."""
    owner, slug = ref.split("/", 1)
    base = ctx.cfg.state_dir / "kernels" / f"{owner}__{slug}"
    dest = base / f"v{v}"
    out = ctx.adapter.kernel_output(ref, v)
    result = scan_mod.scan(out.log)
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "log.txt").write_text(result["text"], encoding="utf-8")  # redacted
    patterns = list(ctx.cfg.get("kernels.fetch"))
    budget = int(ctx.cfg.get("kernels.fetch_max_mb")) * 1024 * 1024
    fetched, skipped = [], []
    for f in out.files:
        rel = _safe_name(f.name)
        if rel is None:
            skipped.append({"name": f.name, "why": "unsafe path"})
            continue
        if not any(fnmatch.fnmatch(rel.name, pat) or fnmatch.fnmatch(str(rel), pat) for pat in patterns):
            skipped.append({"name": f.name, "why": "not in [kernels] fetch"})
            continue
        target = dest.joinpath(*rel.parts)
        if not _inside(dest, target) or not _inside(ctx.cfg.state_dir / "kernels", target):
            skipped.append({"name": f.name, "why": "unsafe path"})
            continue
        n = ctx.adapter.download(f.url, target, budget)
        if n < 0:
            skipped.append({"name": f.name, "why": f"over the fetch_max_mb cap ({budget // (1024 * 1024)} MB)"})
            continue
        budget -= n
        entry = {"name": str(rel), "bytes": n}
        found = _mask_text_file(target) if target.is_file() else []
        if found:
            entry["secrets_masked"] = len(found)
            result["secrets"] += [{**s, "file": str(rel)} for s in found]
        fetched.append(entry)
    if row is not None and not result["runtime_s"] and row["running_since_utc"]:  # no times in the log: estimate
        result["runtime_s"] = (ctx.now() - parse_iso(row["running_since_utc"])).total_seconds()
    summary = {
        "fetched_utc": iso(ctx.now()),
        "files": fetched,
        "skipped": skipped,
        "errors": result["errors"],
        "secrets": result["secrets"],
        "runtime_s": result["runtime_s"],
    }
    (dest / "manifest.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    _prune(base, int(ctx.cfg.get("kernels.keep_versions")))
    alerts = []
    if result["secrets"]:
        kinds = ", ".join(sorted({s["kind"] for s in result["secrets"]}))
        first = result["secrets"][0]
        alerts.append(
            _alert(
                ctx,
                "kernel.secret",
                ref,
                v,
                f"Secret in {first.get('file') or 'the log'} of {ref} v{v}: {kinds} (line {first['line']}: "
                f"{first['masked']}). If the notebook is public, its log and outputs are public: revoke that key. "
                "ck masked it in what it saved.",
                secrets=result["secrets"],
            )
        )
    try:
        shown = str(dest.relative_to(ctx.cfg.root))
    except ValueError:
        shown = str(dest)
    scan_json = {k: summary[k] for k in ("errors", "secrets", "skipped")}
    scan_json["files"] = len(fetched)
    sets = {"fetched_dir": shown, "scan": json.dumps(scan_json, sort_keys=True), "runtime_s": result["runtime_s"]}
    return {"sets": sets, "alerts": alerts, "dir": shown, "runtime_s": result["runtime_s"], "tail": result["tail"]}


def _prune(base: Path, keep: int) -> None:
    """Keep the newest `keep` fetched versions of one notebook. Only ck's own vN folders are ever removed."""
    folders = sorted(
        (p for p in base.iterdir() if p.is_dir() and re.fullmatch(r"v\d+", p.name)), key=lambda p: int(p.name[1:])
    )
    for old in folders[: max(0, len(folders) - max(1, keep))]:
        if (old / "manifest.json").is_file():
            shutil.rmtree(old, ignore_errors=True)


def fetch(ctx: Context, text: str) -> dict:
    """`ck kernels fetch owner/slug[/vN]`: fetch and scan a version that has ended, now."""
    ref, version = parse_ref(text)
    if version is None:
        row = ctx.store.db.execute("SELECT MAX(version) AS v FROM kernels WHERE ref=?", (ref,)).fetchone()
        version = row["v"] if row and row["v"] else None
        if version is None:
            info = ctx.adapter.kernel_info(ref)
            version = info.version if info else None
    if not version:
        raise UsageError(f"ck doesn't know a version of {ref}.", f"Give one: ck kernels fetch {ref}/v1")
    run = ctx.adapter.kernel_status(ref, version)
    if run.status not in ("complete", "error", "cancelled"):
        raise UsageError(
            f"{ref} v{version} is {run.status}, so there is no finished log to fetch yet.",
            "Wait for it to end (ck kernels shows it), then fetch again.",
            id="notebook.not_finished" if run.status in ("queued", "running") else "notebook.missing",
        )
    _upsert(ctx, ref, version, "track", None, run.status)
    done = _fetch(ctx, ref, version)
    _update(ctx, ref, version, {**done["sets"], "status": run.status, "updated_utc": iso(ctx.now())})
    row = _row(ctx, ref, version)
    return {"kernel": _row_dict(ctx, row), "alerts": [a for a in done["alerts"] if a]}


def _row_dict(ctx: Context, r) -> dict:
    now = ctx.now()

    def since(col):
        return int((now - parse_iso(r[col])).total_seconds()) if r[col] else None

    scan = json.loads(r["scan"]) if r["scan"] else {}
    queued_for = running_for = None
    if r["status"] == "queued":
        queued_for = since("queued_since_utc")
    if r["status"] == "running":
        running_for = since("running_since_utc")
    return {
        "ref": r["ref"],
        "version": r["version"],
        "status": r["status"],
        "accelerator": r["accelerator"],
        "how": r["how"],
        "tracked": bool(r["tracked"]),
        "queued_for_s": queued_for,
        "running_for_s": running_for,
        "runtime_s": round(r["runtime_s"]) if r["runtime_s"] else None,
        "first_seen_utc": r["first_seen_utc"],
        "ended_utc": r["ended_utc"],
        "failure": r["failure"],
        "fetched_dir": r["fetched_dir"],
        "errors": len(scan.get("errors", [])),
        "secrets": len(scan.get("secrets", [])),
        "url": _page(r["ref"]),
    }


def listing(ctx: Context, live: bool = True, limit: int = 20, *, status: str | None = None) -> dict:
    """Check active versions if requested, then filter tracked runs before applying the display limit."""
    where = "tracked=1"
    statuses = []
    if status is not None:
        statuses = [s.strip().lower() for s in status.split(",")]
        for name in statuses:
            if name not in ACTIVE + ENDED:
                raise UsageError(f"Unknown notebook status '{name}'.", f"Choose from: {', '.join(ACTIVE + ENDED)}")
        where += f" AND status IN ({','.join('?' for _ in statuses)})"

    checked = check(ctx) if live else {"alerts": [], "discovered": []}
    rows = ctx.store.db.execute(
        f"SELECT * FROM kernels WHERE {where} ORDER BY (status IN ('unknown','queued','running')) DESC,"
        " COALESCE(ended_utc, first_seen_utc) DESC LIMIT ?",
        (*statuses, limit),
    ).fetchall()
    total = ctx.store.db.execute(f"SELECT COUNT(*) FROM kernels WHERE {where}", statuses).fetchone()[0]
    return {
        "competition": ctx.cfg.competition,
        "checked": live,
        "kernels": [_row_dict(ctx, r) for r in rows],
        "total": total,
        "alerts": checked["alerts"],
        "discovered": checked["discovered"],
        "note": "Times are what ck saw at its checks, so they're about right, not exact (Kaggle gives no run times).",
    }


def history(ctx: Context, text: str) -> dict:
    """`ck kernels history owner/slug`: every version ck has seen, newest first (Kaggle has no version list)."""
    ref, _ = parse_ref(text)
    rows = ctx.store.db.execute("SELECT * FROM kernels WHERE ref=? ORDER BY version DESC", (ref,)).fetchall()
    return {"ref": ref, "versions": [_row_dict(ctx, r) for r in rows]}


def active_sessions(ctx: Context) -> dict:
    """Queued or running batch sessions ck knows about, per accelerator (a queued run holds a slot too)."""
    rows = ctx.store.db.execute(  # tracked rows only: untracked ones are no longer checked, so their status is old
        "SELECT accelerator, COUNT(*) AS n FROM kernels WHERE tracked=1 AND status IN ('queued','running')"
        " GROUP BY accelerator"
    ).fetchall()
    return {(r["accelerator"] or "cpu"): r["n"] for r in rows}
