from datetime import UTC, datetime

import pytest

from compkeeper import core


def set_lb(env, mine, others):
    env.fake.lb = sorted([(f"T{i}", s) for i, s in enumerate(others)] + [("You", mine)], key=lambda r: -r[1])


def test_snapshot_history_gaps_and_same_minute_noop(env):
    env.fake.seed_submission(env.clock["t"], "x")  # lets ck learn the team name "You"
    set_lb(env, 0.70, [0.9, 0.8, 0.75, 0.6])
    first = core.lb_snap(env.ctx)
    assert first["new_snapshot"] and first["your_rank"] == 4
    assert core.lb_snap(env.ctx)["new_snapshot"] is False  # same minute
    env.advance(hours=1)
    set_lb(env, 0.78, [0.9, 0.8, 0.75, 0.6])
    core.lb_snap(env.ctx)
    h = core.lb_history(env.ctx, top=3)["snapshots"]
    assert [s["your_rank"] for s in h] == [4, 3]
    assert h[0]["gap_to_top1"] == 0.2 and h[1]["gap_to_top1"] == 0.12
    assert h[1]["topn_score"] == 0.78


def test_history_survives_restart(env):
    env.fake.seed_submission(env.clock["t"], "x")
    set_lb(env, 0.7, [0.9])
    core.lb_snap(env.ctx)
    env.open()
    assert len(core.lb_history(env.ctx)["snapshots"]) == 1


def test_ties_share_a_rank():
    from compkeeper.adapter import rank_rows

    assert [r.rank for r in rank_rows([("a", 0.9), ("b", 0.8), ("c", 0.8), ("d", 0.7)])] == [1, 2, 2, 4]


def test_sync_logs_each_score_once_across_restarts(env):
    env.fake.seed_submission(env.clock["t"], "done", status="complete", score=0.5)
    env.fake.seed_submission(env.clock["t"], "waiting", status="pending", score=None)
    assert core.subs(env.ctx, sync=True)["new_events"] == 1
    env.open()
    assert core.subs(env.ctx, sync=True)["new_events"] == 0


def test_status_reports_slots_pending_and_quota(env):
    from compkeeper.adapter import Quota

    env.fake.quota_value = Quota(5.0, 30.0, 1.0, 20.0, env.clock["t"])
    env.fake.seed_submission(env.clock["t"], "p", status="pending", score=None)
    s = core.status(env.ctx)
    assert s["used_today"] == 1 and s["daily_limit"] == 5 and s["pending_scores"] == 1
    assert s["quota"]["gpu_left_hours"] == 25.0 and s["slots_usable_now"] == 4


def test_log_shows_who_what_result(env):
    core.submit(env.ctx, env.csv(), "first try", by="agent-x", confirm=True)
    entry = core.log(env.ctx)["events"][0]
    assert entry["by"] == "agent-x" and entry["message"] == "first try" and entry["result"] == "sent"


def test_log_keeps_only_rows_matching_by_and_since(env):
    core.submit(env.ctx, env.csv("a.csv"), "first", by="agent-x", confirm=True)
    env.advance(days=1)
    core.submit(env.ctx, env.csv("b.csv"), "second", by="person", confirm=True)
    assert [e["message"] for e in core.log(env.ctx, by="agent-x")["events"]] == ["first"]
    assert [e["message"] for e in core.log(env.ctx, since="2026-03-11")["events"]] == ["second"]
    both = core.log(env.ctx, by="person", since="2026-03-11")
    assert [e["message"] for e in both["events"]] == ["second"]
    assert both["total"] == 1 and both["filters"] == {"by": "person", "since": "2026-03-11"}
    assert core.log(env.ctx, since="2026-03-12")["events"] == []


@pytest.mark.parametrize(("metric", "first"), [("AUC", "high"), ("Log Loss", "low")])
def test_subs_sorts_by_public_score_with_unscored_rows_last(env, metric, first):
    env.fake.metric = metric
    for hour, (label, status, score) in enumerate(
        [("high", "complete", 0.9), ("low", "complete", 0.0), ("waiting", "pending", None), ("failed", "error", None)]
    ):
        env.fake.seed_submission(datetime(2026, 3, 11, hour, tzinfo=UTC), label, status, score)
    by_date = core.subs(env.ctx)
    assert by_date == core.subs(env.ctx, sort="date")
    assert [s["description"] for s in by_date["submissions"]] == ["failed", "waiting", "low", "high"]
    by_score = core.subs(env.ctx, sort="score")
    assert by_score["submissions"][0]["description"] == first == by_score["best"]["description"]
    assert [s["description"] for s in by_score["submissions"][2:]] == ["failed", "waiting"]


def test_subs_score_order_checks_all_pages_before_limiting(env, monkeypatch):
    env.fake.metric = "AUC"
    env.fake.seed_submission(datetime(2026, 3, 10, tzinfo=UTC), "too early", score=1.0)
    env.fake.seed_submission(datetime(2026, 3, 11, tzinfo=UTC), "winner", score=0.9)
    env.fake.seed_submission(datetime(2026, 3, 12, tzinfo=UTC), "latest", score=0.2)
    submissions = env.fake.submissions

    def paged(slug, all_pages=False):
        rows = submissions(slug)
        return rows if all_pages else rows[:1]

    monkeypatch.setattr(env.fake, "submissions", paged)
    out = core.subs(env.ctx, sort="score", since="2026-03-11", limit=1)
    assert out["total"] == 2
    assert [s["description"] for s in out["submissions"]] == ["winner"]


def test_subs_status_checks_all_pages_before_limiting(env, monkeypatch):
    env.fake.seed_submission(datetime(2026, 3, 10, tzinfo=UTC), "finished", status="complete", score=None)
    env.fake.seed_submission(datetime(2026, 3, 11, tzinfo=UTC), "broken", status="error", score=None)
    env.fake.seed_submission(datetime(2026, 3, 12, tzinfo=UTC), "waiting", status="pending", score=None)
    env.fake.seed_submission(datetime(2026, 3, 13, tzinfo=UTC), "latest", score=0.8)
    submissions = env.fake.submissions

    def paged(slug, all_pages=False):
        rows = submissions(slug)
        return rows if all_pages else rows[:1]

    monkeypatch.setattr(env.fake, "submissions", paged)
    out = core.subs(env.ctx, status="Pending, DONE", limit=1)
    assert out["total"] == 2 and out["best"] is None
    assert [s["description"] for s in out["submissions"]] == ["waiting"]
    assert core.subs(env.ctx, status="failed", limit=1)["submissions"][0]["description"] == "broken"


def test_subs_score_order_requires_a_direction(env):
    from compkeeper.errors import UsageError

    env.fake.metric = "Host Defined Metric"
    with pytest.raises(UsageError) as e:
        core.subs(env.ctx, sort="score")
    assert 'direction = "higher"' in e.value.fix


def test_subs_keeps_only_submissions_since_date(env):
    env.fake.metric = "AUC"
    env.fake.seed_submission(datetime(2026, 3, 10, 23, 59, tzinfo=UTC), "before", score=0.1)
    env.fake.seed_submission(datetime(2026, 3, 11, 0, 0, tzinfo=UTC), "boundary", score=0.2)
    env.fake.seed_submission(datetime(2026, 3, 12, 12, 0, tzinfo=UTC), "after", score=0.3)
    out = core.subs(env.ctx, since="2026-03-11")
    assert [s["description"] for s in out["submissions"]] == ["after", "boundary"]
    assert out["total"] == 2 and out["best"]["description"] == "after"
    assert core.subs(env.ctx, since="2026-03-13")["submissions"] == []


def test_subs_refuses_a_bad_since_date_with_a_fix(env):
    from compkeeper.errors import UsageError

    with pytest.raises(UsageError) as e:
        core.subs(env.ctx, since="next tuesday")
    assert "--since must be a UTC date like 2027-01-01" in e.value.message
    assert "ck subs --since 2027-01-01" in e.value.fix


def test_log_refuses_a_bad_since_date_with_a_fix(env):
    from compkeeper.errors import UsageError

    with pytest.raises(UsageError) as e:
        core.log(env.ctx, since="next tuesday")
    assert "--since must be a UTC date like 2027-01-01" in e.value.message
    assert "ck log --since 2027-01-01" in e.value.fix


def test_export_writes_every_table(env, tmp_path):
    core.submit(env.ctx, env.csv(), "m", confirm=True)
    out = core.export(env.ctx, "csv", str(tmp_path / "out"))
    assert len(out["files"]) == len(core.TABLES) and out["rows"]["events"] == 1
    assert core.export(env.ctx, "json", str(tmp_path / "out"))["files"][0].endswith("ck-export.json")


@pytest.mark.parametrize("fmt", ["csv", "json"])
def test_export_since_keeps_only_rows_of_retained_snapshots(tmp_path, fmt):
    import csv
    import json

    from compkeeper.demo import build_demo

    ctx = build_demo(tmp_path)
    full = core.export(ctx, fmt, str(tmp_path / "full"))
    snapshots = ctx.store.db.execute("SELECT id, taken_utc FROM lb_snapshot ORDER BY taken_utc").fetchall()
    since = snapshots[2]["taken_utc"][:10]
    dest = tmp_path / "recent"
    recent = core.export(ctx, fmt, str(dest), since=since)
    assert full["rows"]["lb_snapshot"] == 4
    assert recent["rows"]["lb_snapshot"] == 2
    assert recent["rows"]["lb_row"] * 2 == full["rows"]["lb_row"] > 0
    if fmt == "json":
        rows = json.loads((dest / "ck-export.json").read_text())["lb_row"]
    else:
        with (dest / "lb_row.csv").open(newline="") as f:
            rows = list(csv.DictReader(f))
    assert {int(row["snapshot_id"]) for row in rows} == {s["id"] for s in snapshots[2:]}


def test_export_since_includes_midnight(env, tmp_path):
    env.clock["t"] = datetime(2027, 1, 1, tzinfo=UTC)
    core.submit(env.ctx, env.csv(), "m", confirm=True)
    for date, count in [("2027-01-01", 1), ("2027-01-02", 0)]:
        result = core.export(env.ctx, "json", str(tmp_path), since=date)
        assert result["rows"]["events"] == result["rows"]["submit_keys"] == count
