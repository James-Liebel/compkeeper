from datetime import UTC, datetime, timedelta

import pytest

from compkeeper import core
from compkeeper.errors import LimitError, UsageError
from compkeeper.store import MIGRATIONS, Store
from compkeeper.timeutil import next_reset


def test_reset_is_next_midnight_utc():
    t = datetime(2026, 3, 10, 23, 59, 59, tzinfo=UTC)
    assert next_reset(t) == datetime(2026, 3, 11, tzinfo=UTC)
    assert next_reset(datetime(2026, 3, 11, tzinfo=UTC)) == datetime(2026, 3, 12, tzinfo=UTC)


def test_count_resets_at_the_utc_day_boundary(env):
    env.clock["t"] = datetime(2026, 3, 10, 23, 58, tzinfo=UTC)
    for i in range(5):
        env.fake.seed_submission(env.clock["t"], f"s{i}")
    with pytest.raises(LimitError) as e:
        core.submit(env.ctx, env.csv(), "m", confirm=True)
    assert "00:00 UTC" in e.value.fix
    assert core.status(env.ctx)["seconds_to_reset"] == 120
    env.advance(minutes=3)  # now 00:01 UTC the next day
    assert core.status(env.ctx)["used_today"] == 0
    assert core.submit(env.ctx, env.csv(), "m", confirm=True)["result"] == "sent"


def test_new_database_gets_every_migration(tmp_path):
    s = Store(tmp_path / "s.db")
    assert s.version() == len(MIGRATIONS)
    names = {r[0] for r in s.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"schema_version", "lb_snapshot", "lb_row", "quota_snapshot", "events", "submit_keys"} <= names


def test_migrations_apply_in_order_and_keep_data(tmp_path, monkeypatch):
    s = Store(tmp_path / "s.db")
    s.add_event("2026-01-01T00:00:00Z", "x", "c", {"a": 1})
    s.close()
    monkeypatch.setattr(
        "compkeeper.store.MIGRATIONS", MIGRATIONS + [lambda db: db.execute("CREATE TABLE later (a INTEGER)")]
    )
    s2 = Store(tmp_path / "s.db")
    assert s2.version() == len(MIGRATIONS) + 1
    assert s2.db.execute("SELECT COUNT(*) FROM later").fetchone()[0] == 0
    assert len(s2.events()) == 1


def test_database_from_the_future_is_refused_with_a_fix(tmp_path):
    s = Store(tmp_path / "s.db")
    s.db.execute("INSERT INTO schema_version VALUES (99, 'x')")
    s.db.commit()
    s.close()
    with pytest.raises(UsageError) as e:
        Store(tmp_path / "s.db")
    assert "pip install -U compkeeper" in e.value.fix


def test_events_are_deduplicated(tmp_path):
    s = Store(tmp_path / "s.db")
    assert s.add_event("t", "score_seen", "c", {}, "k1") == 1  # the new event id
    assert s.add_event("t", "score_seen", "c", {}, "k1") == 0
    assert s.add_event("t", "score_seen", "c", {}, None) and s.add_event("t", "score_seen", "c", {}, None)
    assert len(s.events()) == 3


def test_utc_helpers_do_not_break_on_timezone_names():
    from compkeeper.timeutil import show

    t = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
    assert show(t, "Not/AZone").endswith("UTC")
    assert (t + timedelta(hours=1)).hour == 13


def test_status_and_recap_read_one_state_so_their_numbers_agree(env):
    from compkeeper.adapter import Quota

    env.fake.quota_value = Quota(10, 30, 0, 20, env.clock["t"], gpu_reserved_h=2)
    env.fake.seed_submission(env.clock["t"], "a")
    env.fake.seed_submission(env.clock["t"], "b", status="pending", score=None)
    s = core.status(env.ctx)
    cached = env.ctx.store.get_state("state")
    assert cached["slots"]["usable_now"] == s["slots_usable_now"] == 3
    assert s["quota"]["gpu_left_hours"] == 18  # 30 total - 10 used - 2 held by a running session
    r = core.recap(env.ctx, snap=False)
    assert (r["used_today"], r["slots_usable_now"], r["pending"]) == (s["used_today"], 3, s["pending_scores"])
    assert env.ctx.store.get_state("state")["quota"] == s["quota"]  # recap skips the quota call and keeps the last one


def test_migration_4_upgrades_a_0_2_database(tmp_path):
    import sqlite3

    from compkeeper.store import MIGRATIONS

    path = tmp_path / "state.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE schema_version (version INTEGER NOT NULL, applied_utc TEXT NOT NULL)")
    for n, m in enumerate(MIGRATIONS[:3], 1):
        m(db)
        db.execute("INSERT INTO schema_version VALUES (?, 'x')", (n,))
    db.execute("INSERT INTO quota_snapshot (taken_utc, taken_minute) VALUES ('t', 'm')")
    db.commit()
    db.close()
    s = Store(path)
    assert s.version() == len(MIGRATIONS)
    assert s.db.execute("SELECT gpu_reserved_h FROM quota_snapshot").fetchone()[0] is None
    s.put_state("k", {"a": 1}, "now")
    assert s.get_state("k") == {"a": 1}
