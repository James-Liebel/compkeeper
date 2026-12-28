"""The competition profile: detection on 10 real competitions' public metadata, and each detector on its own."""

import json
from datetime import timedelta
from pathlib import Path

import pytest

from compkeeper import core, profile
from compkeeper.adapter import FakeAdapter
from compkeeper.cli import main
from compkeeper.config import Config, load, write_default
from compkeeper.errors import ApiError, UsageError
from compkeeper.mcp_server import build_tools
from compkeeper.store import Store

FIXTURES = Path(__file__).parent / "fixtures" / "profiles"
SLUGS = sorted(p.stem for p in FIXTURES.glob("*.json"))


def fixture_ctx(tmp_path, slug, overrides=None):
    fake = FakeAdapter.from_fixture(FIXTURES / f"{slug}.json")
    write_default(tmp_path, slug)
    cfg = Config(slug, tmp_path, profile=overrides or {})
    return core.Context(cfg, fake, Store(cfg.db_path), now=fake.now), fake


def test_there_are_twelve_fixtures_with_only_invented_teams():
    assert len(SLUGS) == 12  # 10 real competitions + 1 lower-is-better/no-board mix + 1 one-submission limit
    for slug in SLUGS:
        d = json.loads((FIXTURES / f"{slug}.json").read_text(encoding="utf-8"))
        assert "nobody's real submissions" in d["about"]
        assert all(n.startswith("team_") or profile.is_benchmark(n) for n, _ in d["leaderboard"])


@pytest.mark.parametrize("slug", SLUGS)
def test_profile_detected_for_each_real_competition(tmp_path, slug):
    ctx, _ = fixture_ctx(tmp_path, slug)
    expect = json.loads((FIXTURES / f"{slug}.json").read_text(encoding="utf-8"))["expect"]
    got = core.profile(ctx)["profile"]
    for key, want in expect.items():
        if key == "source":
            for field, where in want.items():
                assert got["source"][field] == where, f"{slug}: source of {field}"
        elif key == "note":
            assert any(want in n for n in got["notes"]), f"{slug}: notes {got['notes']}"
        elif key == "benchmark_rows":
            assert ctx.store.get_facts(slug)["board_benchmarks"] == want
        else:
            assert got[key] == want, f"{slug}: {key} = {got[key]!r}, wanted {want!r}"


def test_metric_names_map_to_a_direction():
    lower = ["Mean Squared Error", "Log Loss", "RMSLE", "Root Mean Squared Logarithmic Error", "MAE", "Brier score"]
    higher = ["Roc Auc Score", "Categorization Accuracy", "F-Score (Macro)", "CASMI: Mean Average Precision", "MAP@5"]
    unknown = ["Santa 2026 Metric", "metric_template 83abde", "cabt_bo3", "", "Novartis Metric (176269)"]
    assert all(profile.metric_direction(m) == "lower" for m in lower)
    assert all(profile.metric_direction(m) == "higher" for m in higher)
    assert all(profile.metric_direction(m) is None for m in unknown)


def test_picks_are_read_from_the_four_phrasings_seen_on_rules_pages():
    assert profile.picks_from_text("b. You may select up to two (2) Final Submissions for judging.") == 2
    assert profile.picks_from_text("b. You may select one (1) Final Submission for judging.") == 1
    assert profile.picks_from_text("You may select up to 5 final submissions for judging.") == 5
    assert profile.picks_from_text("b. You may select up to one (1) Final Submissions for judging.") == 1
    assert profile.picks_from_text("You may select two final submissions.") == 2
    assert profile.picks_from_text("no rules here") is None


def test_sample_matcher_on_the_names_seen_in_the_survey():
    names = {
        "sample_submission.csv": "sample_submission.csv",
        "gender_submission.csv": "gender_submission.csv",
        "SampleSubmissionStage1.csv": "SampleSubmissionStage1.csv",
        "multinli_0.9_test_matched_sample_submission.csv": "multinli_0.9_test_matched_sample_submission.csv",
        "petfinder/test/sample_submission.csv": "petfinder/test/sample_submission.csv",
        "sample_submission.parquet": "sample_submission.parquet",
        "sample_submission/sample_submission/sample_submission/main.py": "sample_submission/",
        "sample_submission/dfthcsos/submission.npz": "sample_submission/",
    }
    for name, want in names.items():
        assert profile.sample_candidates([name, "train.csv", "test/x.csv"]) == [want], name
    assert profile.sample_candidates(["train.csv", "verifiers/dqi/verify_submission_dqi.py"]) == []


def test_two_sample_files_need_a_choice_but_one_top_level_file_wins():
    sample, note = profile.choose_sample(["SampleSubmissionStage1.csv", "SampleSubmissionStage2.csv"])
    assert sample is None and "sample = " in note
    assert profile.choose_sample(["sample_submission.csv", "extra/sample_submission.csv"]) == (
        "sample_submission.csv",
        None,
    )
    assert profile.choose_sample(["sample_submission/a/", "sample_submission/"]) == ("sample_submission/", None)


def test_board_direction_needs_untied_rows():
    assert profile.board_direction([0.9, 0.8, 0.7]) == "higher"
    assert profile.board_direction([118143, 118144, 122614]) == "lower"
    assert profile.board_direction([1.0, 1.0, 1.0]) is None
    assert profile.board_direction([0.5]) is None and profile.board_direction([]) is None


def test_page_direction_needs_an_explicit_sentence():
    assert profile.page_direction("Your score is the total. **Lower is better.**") == "lower"
    assert profile.page_direction("Higher scores are better.") == "higher"
    assert profile.page_direction("We minimize risk to participants.") is None


def test_benchmark_rows_are_recognised_by_their_file_names():
    assert profile.is_benchmark("reference.csv") and profile.is_benchmark("sample_submission.parquet ")
    assert not profile.is_benchmark("team_01") and not profile.is_benchmark("Data.Wizards")


def test_ck_toml_overrides_win_and_are_labelled(tmp_path):
    ctx, _ = fixture_ctx(
        tmp_path, "march-machine-learning-mania-2026", {"sample": "SampleSubmissionStage2.csv", "picks": 2}
    )
    p = core.profile(ctx)["profile"]
    assert p["sample"] == "SampleSubmissionStage2.csv" and p["source"]["sample"] == "ck.toml"
    assert p["picks"] == 2 and p["source"]["picks"] == "ck.toml"
    assert not any("several sample files" in n for n in p["notes"])


def test_the_leaderboard_wins_when_the_metric_name_disagrees(tmp_path):
    ctx, fake = fixture_ctx(tmp_path, "playground-series-s6e12")
    fake.metric = "Mean Absolute Error"  # a name that says lower, on a board sorted high to low
    p = core.profile(ctx)["profile"]
    assert p["direction"] == "higher" and p["source"]["direction"] == "leaderboard"
    assert any("sorted the other way" in n for n in p["notes"])


def test_profile_is_cached_refreshed_on_request_and_reread_after_a_week(tmp_path):
    ctx, fake = fixture_ctx(tmp_path, "titanic")
    calls = []
    real = fake.pages
    fake.pages = lambda slug: calls.append(1) or real(slug)
    core.profile(ctx)
    ctx.cache.clear()
    core.profile(ctx)
    assert len(calls) == 1  # cached in .ck/state.db
    ctx.cache.clear()
    core.profile(ctx, refresh=True)
    assert len(calls) == 2
    ctx.cache.clear()
    later = fake.now() + timedelta(days=8)
    ctx.now = lambda: later
    core.profile(ctx)
    assert len(calls) == 3


def test_profile_survives_missing_pages_and_file_list(tmp_path):
    ctx, fake = fixture_ctx(tmp_path, "titanic")
    fake.data_files = lambda slug: (_ for _ in ()).throw(ApiError("down", "later"))
    p = core.profile(ctx)["profile"]
    assert p["sample"] is None and p["source"]["sample"] == "default"
    assert any("Could not read the data file list" in n for n in p["notes"])


def test_profile_settings_in_ck_toml_are_checked(tmp_path):
    write_default(tmp_path, "titanic")
    text = (tmp_path / "ck.toml").read_text(encoding="utf-8")
    (tmp_path / "ck.toml").write_text(text.replace('# direction = "lower"', 'direction = "down"'), encoding="utf-8")
    with pytest.raises(UsageError) as e:
        load(tmp_path)
    assert "direction must be higher, lower or unknown" in e.value.message
    (tmp_path / "ck.toml").write_text(text + 'team = "Me"\n', encoding="utf-8")
    with pytest.raises(UsageError) as e:
        load(tmp_path)
    assert "inside the [profile] table" in e.value.message and "above the [profile] line" in e.value.fix
    (tmp_path / "ck.toml").write_text(text.replace("# picks = 1", "picks = 1"), encoding="utf-8")
    assert load(tmp_path).profile == {"picks": 1}


def test_ck_profile_shows_values_sources_and_how_to_override(tmp_path, capsys):
    fake = FakeAdapter.from_fixture(FIXTURES / "santa-2026.json")
    assert main(["init", "santa-2026", "--dir", str(tmp_path)], adapter=fake) == 0
    assert "Scores: lower is better" in capsys.readouterr().out
    assert main(["profile", "--dir", str(tmp_path)], adapter=fake) == 0
    out = capsys.readouterr().out
    assert "lower is better" in out and "(page)" in out and "[profile]" in out and "ck profile --refresh" in out
    assert main(["profile", "--json", "--dir", str(tmp_path)], adapter=fake) == 0
    assert json.loads(capsys.readouterr().out)["profile"]["direction"] == "lower"


def test_mcp_profile_tool_returns_the_profile(tmp_path):
    fake = FakeAdapter.from_fixture(FIXTURES / "llm-classification-finetuning.json")
    write_default(tmp_path, "llm-classification-finetuning")
    out = build_tools(tmp_path, fake)["get_competition_profile"]()
    assert out["ok"] and out["profile"]["kind"] == "notebook" and out["profile"]["output_file"] == "submission.csv"
