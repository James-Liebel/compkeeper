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


MIGRATIONS = [_m1, _m2]  # index + 1 == schema version. Never edit one that has shipped; append a new one.


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(self.path)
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
    def add_event(self, ts: str, kind: str, competition: str, data: dict, dedupe_key: str | None = None) -> bool:
        """Append an event. Returns False if this dedupe_key was already logged."""
        with self.db:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO events (ts_utc, kind, competition, dedupe_key, data) VALUES (?,?,?,?,?)",
                (ts, kind, competition, dedupe_key, json.dumps(data, sort_keys=True)),
            )
        return cur.rowcount == 1

    def events(self, kind: str | None = None) -> list[dict]:
        sql = "SELECT * FROM events" + (" WHERE kind=?" if kind else "") + " ORDER BY id"
        rows = self.db.execute(sql, (kind,) if kind else ()).fetchall()
        return [{**dict(r), "data": json.loads(r["data"])} for r in rows]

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
