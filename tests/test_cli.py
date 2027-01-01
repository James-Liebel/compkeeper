import json
from datetime import UTC, datetime

import pytest

from compkeeper.adapter import FakeAdapter
from compkeeper.cli import main
from compkeeper.config import write_default
from compkeeper.errors import ApiError


@pytest.fixture
def proj(tmp_path):
    write_default(tmp_path, "example-comp")
    (tmp_path / "p.csv").write_text("id,label\n1,0\n", encoding="utf-8")
    fake = FakeAdapter()
    return tmp_path, fake


def run(proj, capsys, *args):
    root, fake = proj
    code = main([*args, "--dir", str(root)], adapter=fake)
    out = capsys.readouterr()
    return code, out.out, out.err


def test_json_shapes_have_schema_and_ok(proj, capsys):
    for cmd in (["status"], ["subs"], ["lb", "history"], ["log"], ["submit", "p.csv", "-m", "m"]):
        code, out, _ = run(proj, capsys, *cmd, "--json")
        data = json.loads(out)
        assert code == 0 and data["schema"] == "ck/1" and data["ok"] is True and data["command"]
    code, out, _ = run(proj, capsys, "status", "--json")
    assert {"used_today", "daily_limit", "slots_usable_now", "reset_utc", "pending_scores", "quota"} <= set(
        json.loads(out)
    )


@pytest.mark.parametrize(
    ("zone", "local_reset"),
    [
        ("Asia/Kolkata", "2027-03-15 05:30"),
        ("America/New_York", "2027-03-14 20:00"),
    ],
)
def test_status_reset_uses_utc_with_local_display(zone, local_reset, proj, capsys, monkeypatch):
    from compkeeper import cli

    root, fake = proj
    (root / "ck.toml").write_text(f'competition = "example-comp"\ndisplay_tz = "{zone}"\n', encoding="utf-8")
    # Before New York's spring-forward transition, but the next UTC midnight
    # is after it. The reset and elapsed countdown must stay in UTC.
    now = datetime(2027, 3, 14, 6, 30, tzinfo=UTC)
    fake.now = lambda: now
    make_context = cli.make_context

    def fixed_context(*args):
        ctx = make_context(*args)
        ctx.now = fake.now
        return ctx

    monkeypatch.setattr(cli, "make_context", fixed_context)

    code, out, err = run(proj, capsys, "status")
    assert code == 0 and not err
    assert f"Daily count resets at 00:00 UTC ({local_reset} {zone}), in 17h 30m" in out

    code, out, err = run(proj, capsys, "status", "--json")
    assert code == 0 and not err
    status = json.loads(out)
    assert status["reset_utc"] == "2027-03-15T00:00:00Z"
    assert status["seconds_to_reset"] == 17 * 3600 + 30 * 60


def test_exit_code_2_for_usage_and_missing_config(tmp_path, capsys):
    code = main(["status", "--dir", str(tmp_path)], adapter=FakeAdapter())
    assert code == 2 and "Fix: Run: ck init" in capsys.readouterr().err
    assert main(["--nonsense"], adapter=FakeAdapter()) == 2


def test_exit_code_3_when_not_joined(tmp_path, capsys):
    code = main(["init", "example-comp", "--dir", str(tmp_path)], adapter=FakeAdapter(joined=False))
    assert code == 3 and "Join Competition" in capsys.readouterr().err
    assert not (tmp_path / "ck.toml").exists()  # nothing written when the check fails


def test_init_writes_config_and_state(tmp_path, capsys):
    assert (
        main(
            ["init", "https://www.kaggle.com/competitions/example-comp", "--dir", str(tmp_path)], adapter=FakeAdapter()
        )
        == 0
    )
    assert 'competition = "example-comp"' in (tmp_path / "ck.toml").read_text()
    assert (tmp_path / ".ck" / "state.db").is_file()
    assert main(["init", "example-comp", "--dir", str(tmp_path)], adapter=FakeAdapter()) == 2  # no overwrite


def test_exit_code_4_when_limit_reached_and_error_json(proj, capsys):
    root, fake = proj
    for i in range(5):
        fake.seed_submission(fake.now(), f"s{i}")
    code, out, _ = run(proj, capsys, "submit", "p.csv", "-m", "m", "--yes", "--json")
    data = json.loads(out)
    assert code == 4 and data["ok"] is False and data["error"]["code"] == "limit" and data["error"]["fix"]


def test_exit_code_5_when_kaggle_fails(proj, capsys):
    _, fake = proj
    fake.fail_next_submit = ApiError("Kaggle is down", "try later")
    code, _, err = run(proj, capsys, "submit", "p.csv", "-m", "m", "--yes")
    assert code == 5 and "Fix: try later" in err


def test_submit_dry_run_then_yes(proj, capsys):
    _, fake = proj
    code, out, _ = run(proj, capsys, "submit", "p.csv", "-m", "m")
    assert code == 0 and "DRY RUN" in out and fake.sent == []
    code, out, _ = run(proj, capsys, "submit", "p.csv", "-m", "m", "--yes")
    assert "SENT" in out and len(fake.sent) == 1
    code, out, _ = run(proj, capsys, "log")
    assert "sent" in out and "cli" in out


def test_ck_log_filters_by_name_and_since(proj, capsys):
    assert run(proj, capsys, "submit", "p.csv", "-m", "baseline", "--by", "agent-x", "--yes")[0] == 0
    code, out, _ = run(proj, capsys, "log", "--by", "agent-x", "--json")
    data = json.loads(out)
    assert code == 0 and [e["by"] for e in data["events"]] == ["agent-x"]
    assert data["filters"] == {"by": "agent-x", "since": None}
    code, out, _ = run(proj, capsys, "log", "--by", "someone-else")
    assert code == 0 and "No submissions match --by someone-else" in out
    code, out, _ = run(proj, capsys, "log", "--since", "2099-01-01", "--json")
    assert code == 0 and json.loads(out)["events"] == []
    code, out, _ = run(proj, capsys, "log", "--since", "2099-01-01")
    assert code == 0 and "Try an earlier date." in out
    code, out, _ = run(proj, capsys, "log", "--by", "agent-x", "--since", "2099-01-01")
    assert code == 0 and "Try without one of the filters" in out
    code, _, err = run(proj, capsys, "log", "--since", "next tuesday")
    assert code == 2 and "--since must be a UTC date" in err and "ck log --since 2027-01-01" in err


def test_ck_subs_sorts_by_score_before_limiting(proj, capsys):
    _, fake = proj
    fake.metric = "Log Loss"
    fake.seed_submission(datetime(2026, 3, 10, tzinfo=UTC), "best", score=0.1)
    fake.seed_submission(datetime(2026, 3, 11, tzinfo=UTC), "latest", score=0.2)
    code, out, _ = run(proj, capsys, "subs", "--sort", "score", "-n", "1", "--json")
    assert code == 0 and [s["description"] for s in json.loads(out)["submissions"]] == ["best"]


def test_ck_subs_filters_before_score_sort_and_limit(proj, capsys):
    _, fake = proj
    fake.metric = "AUC"
    fake.seed_submission(datetime(2026, 3, 10, tzinfo=UTC), "best", score=0.9)
    fake.seed_submission(datetime(2026, 3, 11, tzinfo=UTC), "later", score=0.2)
    fake.seed_submission(datetime(2026, 3, 12, tzinfo=UTC), "waiting", status="pending", score=None)
    _, baseline, _ = run(proj, capsys, "subs", "--json")
    code, out, _ = run(proj, capsys, "subs", "--status", "SCORED", "--sort", "score", "-n", "1", "--json")
    data = json.loads(out)
    assert code == 0 and data.keys() == json.loads(baseline).keys()
    assert data["total"] == 2
    assert [s["description"] for s in data["submissions"]] == ["best"]


def test_ck_subs_rejects_unknown_status(proj, capsys):
    code, _, err = run(proj, capsys, "subs", "--status", "pending,unknown")
    assert code == 2 and "unknown" in err
    assert all(name in err for name in ("pending", "failed", "done", "scored", "replaced"))


def test_ck_subs_filters_by_since(proj, capsys):
    _, fake = proj
    fake.seed_submission(datetime(2026, 3, 10, 12, tzinfo=UTC), "before", score=0.1)
    fake.seed_submission(datetime(2026, 3, 11, 12, tzinfo=UTC), "after", score=0.2)
    code, out, _ = run(proj, capsys, "subs", "--since", "2026-03-11", "--json")
    data = json.loads(out)
    assert code == 0 and [s["description"] for s in data["submissions"]] == ["after"]
    code, _, err = run(proj, capsys, "subs", "--since", "next tuesday")
    assert code == 2 and "--since must be a UTC date" in err and "ck subs --since 2027-01-01" in err


def test_check_exit_code_and_demo_and_help(proj, capsys):
    (proj[0] / "bad.csv").write_text("x\n1\n", encoding="utf-8")
    proj[1].sample_value = None
    assert run(proj, capsys, "check", "p.csv")[0] == 0
    assert run(proj, capsys, "check", "missing.csv")[0] == 2
    assert main(["demo"]) == 0 and "DEMO" in capsys.readouterr().out
    assert main([]) == 0 and "Safe by default" in capsys.readouterr().out


def test_allow_submit_must_be_a_real_boolean(tmp_path):
    from compkeeper.config import load
    from compkeeper.errors import UsageError

    (tmp_path / "ck.toml").write_text('competition = "example-comp"\nallow_submit = "false"\n')
    with pytest.raises(UsageError) as e:
        load(tmp_path)
    assert "without quotes" in e.value.message and "allow_submit = false" in e.value.fix
    (tmp_path / "ck.toml").write_text('competition = "example-comp"\nallow_submit = false\n')
    assert load(tmp_path).allow_submit is False


def test_cli_blocks_outside_files_unless_a_person_allows_it(proj, capsys, tmp_path_factory):
    outside = tmp_path_factory.mktemp("away") / "o.csv"
    outside.write_text("id,label\n1,0\n", encoding="utf-8")
    code, _, err = run(proj, capsys, "submit", str(outside), "-m", "m", "--yes")
    assert code == 2 and "--allow-outside" in err and proj[1].sent == []
    code, out, _ = run(proj, capsys, "submit", str(outside), "-m", "m", "--yes", "--allow-outside")
    assert code == 0 and "SENT" in out


def test_cli_refuses_version_zero_and_bad_notebook_names(proj, capsys):
    assert run(proj, capsys, "submit", "-k", "alice/nb", "-v", "0", "-m", "m", "--yes")[0] == 2
    assert run(proj, capsys, "submit", "-k", "notebook", "-v", "1", "-m", "m", "--yes")[0] == 2
    assert proj[1].sent == []
    assert run(proj, capsys, "submit", "-k", "alice/nb", "-v", "1", "-m", "m", "--yes")[0] == 0
    assert proj[1].sent[0]["version"] == 1


def test_non_ascii_team_names_do_not_crash_an_old_style_console(proj, monkeypatch):
    import io
    import sys

    from compkeeper.cli import _safe_console

    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    _safe_console()
    print("Équipe 東京 🚀")
    sys.stdout.flush()
    assert raw.getvalue().startswith("Équipe ".encode("cp1252"))


def test_config_and_queue_files_saved_with_a_bom_still_work(proj, capsys):
    root, fake = proj
    bom = "\ufeff"
    (root / "ck.toml").write_text(bom + 'competition = "example-comp"\n', encoding="utf-8")
    (root / "fill_queue.txt").write_text(bom + "p.csv | first\n", encoding="utf-8")
    code, out, _ = run(proj, capsys, "fill", "--yes")
    assert code == 0 and len(fake.sent) == 1


def test_read_only_folder_gives_a_clear_error(proj, capsys, monkeypatch):
    import sqlite3

    from compkeeper import store

    def refuse(*a, **k):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(store.sqlite3, "connect", refuse)
    code, _, err = run(proj, capsys, "status")
    assert code == 2 and "can't write" in err.lower() and "Traceback" not in err


def test_failed_init_leaves_no_ck_folder(tmp_path, capsys):
    assert main(["init", "Example-Comp", "--dir", str(tmp_path)], adapter=FakeAdapter(joined=False)) == 3
    assert not (tmp_path / ".ck").exists() and not (tmp_path / "ck.toml").exists()
    assert "competitions/example-comp" in capsys.readouterr().err  # the name is lowercased like Kaggle's URLs


def test_export_bad_since_matches_log(proj, capsys):
    for command in ("log", "export"):
        code, _, err = run(proj, capsys, command, "--since", "yesterday")
        assert code == 2
        assert "--since must be a UTC date like 2027-01-01" in err
        assert f"ck {command} --since 2027-01-01" in err
