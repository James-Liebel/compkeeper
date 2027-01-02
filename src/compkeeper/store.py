# Copyright 2026 James Liebel
# Licensed under the Apache License, Version 2.0. See LICENSE.
"""SQLite store at .ck/state.db. Numbered migrations; all times UTC.

Snapshot tables and the events table are append-only. `submit_keys` is the
idempotency ledger: it records every submit attempt so a re-run or a crash
can never send the same thing twice.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .errors import UsageError


def _m1(db: sqlite3.Connection) -> None:
    db.executescript(
        """
        CREATE TABLE lb_snapshot (
            id INTEGER PRIMARY KEY,
            competition TEXT NOT NULL,
            taken_utc TEXT NOT NULL,
            taken_minute TEXT NOT NULL,
            team TEXT,
            your_rank INTEGER,
            your_score REAL,
            n_rows INTEGER NOT NULL,
            UNIQUE (competition, taken_minute)
        );
        CREATE TABLE lb_row (
            snapshot_id INTEGER NOT NULL REFERENCES lb_snapshot(id),
            rank INTEGER NOT NULL,
            team_name TEXT NOT NULL,
            score REAL
        );
        CREATE INDEX lb_row_snap ON lb_row(snapshot_id, rank);
        CREATE TABLE quota_snapshot (
            id INTEGER PRIMARY KEY,
            taken_utc TEXT NOT NULL,
            taken_minute TEXT NOT NULL UNIQUE,
            gpu_used_h REAL, gpu_total_h REAL,
            tpu_used_h REAL, tpu_total_h REAL,
            refresh_utc TEXT
        );
        CREATE TABLE events (
            id INTEGER PRIMARY KEY,
            ts_utc TEXT NOT NULL,
            kind TEXT NOT NULL,
            competition TEXT NOT NULL,
            dedupe_key TEXT,
            data TEXT NOT NULL
        );
        CREATE UNIQUE INDEX events_dedupe ON events(kind, dedupe_key) WHERE dedupe_key IS NOT NULL;
        CREATE TABLE submit_keys (
            key TEXT PRIMARY KEY,
            competition TEXT NOT NULL,
            state TEXT NOT NULL,          -- pending | sent | failed
            created_utc TEXT NOT NULL,
            updated_utc TEXT NOT NULL,
            message TEXT,
            by TEXT,
            ref INTEGER
        );
        """
    )


def _m2(db: sqlite3.Connection) -> None:
    db.execute("ALTER TABLE submit_keys ADD COLUMN target TEXT")  # what was sent, for `ck log`


def _m3(db: sqlite3.Connection) -> None:
    # The facts the competition profile is built from (see profile.py), one row per competition.
    db.execute(
        "CREATE TABLE profile_facts (competition TEXT PRIMARY KEY, taken_utc TEXT NOT NULL, facts TEXT NOT NULL)"
    )


def _m4(db: sqlite3.Connection) -> None:
    # 0.3.0, the monitor: notebook runs ck tracks (one row per notebook version, so it doubles as the local version
    # history Kaggle doesn't keep), the cached monitor state, and reserved quota hours.
    db.executescript(
        """
        CREATE TABLE kernels (
            ref TEXT NOT NULL,              -- owner/slug
            version INTEGER NOT NULL,
            how TEXT NOT NULL,              -- track (by hand) | discover (found in your recent notebooks)
            tracked INTEGER NOT NULL DEFAULT 1,
            accelerator TEXT,
            first_seen_utc TEXT NOT NULL,
            queued_since_utc TEXT,          -- times are what ck saw at its checks: "about", never exact
            running_since_utc TEXT,
            ended_utc TEXT,
            status TEXT NOT NULL,           -- unknown | queued | running | complete | error | cancelled | missing
            failure TEXT,
            runtime_s REAL,
            fetched_dir TEXT,
            scan TEXT,                      -- JSON: errors, secrets (masked), notes
            updated_utc TEXT NOT NULL,
            PRIMARY KEY (ref, version)
        );
        CREATE TABLE monitor_state (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_utc TEXT NOT NULL);
        ALTER TABLE quota_snapshot ADD COLUMN gpu_reserved_h REAL;
        ALTER TABLE quota_snapshot ADD COLUMN tpu_reserved_h REAL;
        """
    )


def _m5(db: sqlite3.Connection) -> None:
    # 0.6.0, `ck queue`: notebook folders waiting to be pushed when a session slot frees. One row per job.
    db.executescript(
        """
        CREATE TABLE push_queue (
            id INTEGER PRIMARY KEY,
            ref TEXT NOT NULL,              -- owner/slug, the id in kernel-metadata.json
            source TEXT NOT NULL,           -- the folder you added (ck pushes its copy in .ck/queue/<id>/)
            digest TEXT NOT NULL,           -- short hash of the copied metadata and code file
            accelerator TEXT NOT NULL,      -- gpu | tpu | cpu: the session cap the run counts against
            priority INTEGER NOT NULL DEFAULT 0,
            state TEXT NOT NULL,            -- waiting | pushing | pushed | ended | failed
            added_utc TEXT NOT NULL,
            added_by TEXT,
            version_before INTEGER,         -- newest version before the push, to settle an unclear push
            pushed_utc TEXT,
            version INTEGER,
            ended_utc TEXT,
            result TEXT,                    -- how the run ended: complete | error | cancelled | missing
            holds INTEGER NOT NULL DEFAULT 0,
            unclear INTEGER NOT NULL DEFAULT 0,  -- pushes that got no clear answer and no new version
            note TEXT,
            updated_utc TEXT NOT NULL
        );
        """
    )


MIGRATIONS = [
    _m1,
    _m2,
    _m3,
    _m4,
    _m5,
]  # index + 1 == schema version. Never edit one that has shipped; append a new one.


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        try:
            if str(path) != ":memory:":
                self.path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(str(path) if str(path) == ":memory:" else self.path)
        except (OSError, sqlite3.Error) as e:
            raise UsageError(
                f"ck can't write its history file {self.path} ({e}).",
                "Run ck in a folder you can write to, or fix the folder's permissions.",
            ) from e
        self.db.row_factory = sqlite3.Row
        self._migrate()

    def close(self) -> None:
        self.db.close()

    def version(self) -> int:
        row = self.db.execute("SELECT name FROM sqlite_master WHERE name='schema_version'").fetchone()
        if not row:
            return 0
        return self.db.execute("SELECT COALESCE(MAX(version), 0) FROM schema_version").fetchone()[0]

    def _migrate(self) -> None:
        current = self.version()
        if current > len(MIGRATIONS):
            raise UsageError(
                f"{self.path} was made by a newer compkeeper (schema {current}).",
                "Upgrade with: pip install -U compkeeper",
            )
        if current == 0:
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL, applied_utc TEXT NOT NULL)"
            )
        for number in range(current + 1, len(MIGRATIONS) + 1):
            with self.db:
                MIGRATIONS[number - 1](self.db)
                self.db.execute(
                    "INSERT INTO schema_version VALUES (?, strftime('%Y-%m-%dT%H:%M:%SZ','now'))", (number,)
                )

    # -- events -----------------------------------------------------------
    def add_event(self, ts: str, kind: str, competition: str, data: dict, dedupe_key: str | None = None) -> int:
        """Append an event. Returns its id, or 0 (falsy) if this dedupe_key was already logged."""
        with self.db:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO events (ts_utc, kind, competition, dedupe_key, data) VALUES (?,?,?,?,?)",
                (ts, kind, competition, dedupe_key, json.dumps(data, sort_keys=True)),
            )
        return int(cur.lastrowid or 0) if cur.rowcount == 1 else 0

    def events(self, kind: str | None = None) -> list[dict]:
        sql = "SELECT * FROM events" + (" WHERE kind=?" if kind else "") + " ORDER BY id"
        rows = self.db.execute(sql, (kind,) if kind else ()).fetchall()
        return [{**dict(r), "data": json.loads(r["data"])} for r in rows]

    def events_after(self, cursor: int, kinds: tuple[str, ...], competition: str, limit: int) -> list[dict]:
        """Events newer than `cursor` (an event id), oldest first, at most `limit`."""
        marks = ",".join("?" * len(kinds))
        rows = self.db.execute(
            f"SELECT * FROM events WHERE id > ? AND competition = ? AND kind IN ({marks}) ORDER BY id LIMIT ?",
            (cursor, competition, *kinds, limit),
        ).fetchall()
        return [{**dict(r), "data": json.loads(r["data"])} for r in rows]

    def last_event_id(self) -> int:
        return self.db.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]

    # -- cached monitor state ------------------------------------------------
    def get_state(self, key: str) -> dict | None:
        row = self.db.execute("SELECT value FROM monitor_state WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else None

    def put_state(self, key: str, value, now: str) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO monitor_state (key, value, updated_utc) VALUES (?,?,?)",
                (key, json.dumps(value, sort_keys=True), now),
            )

    # -- competition profile facts -----------------------------------------
    def get_facts(self, competition: str) -> dict | None:
        row = self.db.execute("SELECT * FROM profile_facts WHERE competition=?", (competition,)).fetchone()
        return {**json.loads(row["facts"]), "taken_utc": row["taken_utc"]} if row else None

    def put_facts(self, competition: str, taken_utc: str, facts: dict) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO profile_facts (competition, taken_utc, facts) VALUES (?,?,?)",
                (competition, taken_utc, json.dumps(facts, sort_keys=True)),
            )

    # -- idempotency ledger -----------------------------------------------
    def key_state(self, key: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM submit_keys WHERE key=?", (key,)).fetchone()

    def claim_key(self, key: str, competition: str, now: str, message: str, by: str, target: str = "") -> bool:
        """Mark `key` as pending. False if someone already holds it."""
        with self.db:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO submit_keys"
                " (key, competition, state, created_utc, updated_utc, message, by, target)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (key, competition, "pending", now, now, message, by, target),
            )
        return cur.rowcount == 1

    def set_key(self, key: str, state: str, now: str, ref: int | None = None) -> None:
        with self.db:
            self.db.execute(
                "UPDATE submit_keys SET state=?, updated_utc=?, ref=COALESCE(?, ref) WHERE key=?",
                (state, now, ref, key),
            )

    def drop_key(self, key: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM submit_keys WHERE key=?", (key,))
