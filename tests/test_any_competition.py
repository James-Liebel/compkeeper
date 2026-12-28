"""Guards and history that hold for any competition: other sample names and formats, lower-is-better scores,
late submissions, empty boards, host benchmark rows, many submissions, and simulation ratings."""

import contextlib
import gzip
import shutil
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from compkeeper import core, render
from compkeeper.adapter import FakeAdapter, KaggleAdapter, Limits, Sample, Submission
from compkeeper.config import Config, write_default
from compkeeper.errors import LimitError, UsageError
from compkeeper.fileshape import read_parquet_shape, read_shape
from compkeeper.store import Store

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_env(tmp_path, slug, **overrides):
    fake = FakeAdapter.from_fixture(FIXTURES / "profiles" / f"{slug}.json")
    tmp_path.mkdir(parents=True, exist_ok=True)
    write_default(tmp_path, slug)
    cfg = Config(slug, tmp_path, profile=overrides)
    return core.Context(cfg, fake, Store(cfg.db_path), now=fake.now), fake


def write(root, name, text):
    (root / name).write_text(text, encoding="utf-8")
    return name


# -- sample detection and the file check -------------------------------------------------------------------
def test_sample_found_under_any_name_and_compared(tmp_path):
    ctx, fake = fixture_env(tmp_path, "titanic")  # the sample is gender_submission.csv
    fake.sample_value = Sample(["PassengerId", "Survived"], 2)
    assert core.check_file(ctx, write(tmp_path, "ok.csv", "PassengerId,Survived\n892,0\n893,1\n"))["ok"]


def test_wrong_shape_is_still_blocked_where_a_sample_exists(tmp_path):
    ctx, fake = fixture_env(tmp_path, "titanic")
    fake.sample_value = Sample(["PassengerId", "Survived"], 2)
    out = core.check_file(ctx, write(tmp_path, "bad.csv", "id,pred\n1,0\n"))
    assert not out["ok"] and "Columns differ" in out["problems"][0] and "gender_submission.csv" in out["fix"]
    with pytest.raises(UsageError):
        core.submit(ctx, "bad.csv", "m", confirm=True)
    assert fake.sent == []


def test_folder_sample_accepts_an_agent_file_without_a_false_refusal(tmp_path):
    ctx, _ = fixture_env(tmp_path, "the-pokemon-company-ptcg-ai-battle-challenge-playground")
    (tmp_path / "agent.tar.gz").write_bytes(b"\x1f\x8b not really")
    out = core.check_file(ctx, "agent.tar.gz")
    assert out["ok"] and "is a folder" in out["notes"][0]


def test_two_sample_files_check_only_the_type_until_one_is_chosen(tmp_path):
    ctx, fake = fixture_env(tmp_path, "march-machine-learning-mania-2026")
    fake.sample_value = Sample(["ID", "Pred"], 3)
    name = write(tmp_path, "p.csv", "ID,Pred\n1,0.5\n")
    assert core.check_file(ctx, name)["ok"]  # no false refusal while ck can't tell which sample applies
    ctx2, fake2 = fixture_env(tmp_path / "x", "march-machine-learning-mania-2026", sample="SampleSubmissionStage2.csv")
    fake2.sample_value = Sample(["ID", "Pred"], 3)
    (tmp_path / "x" / "p.csv").write_text("ID,Pred\n1,0.5\n", encoding="utf-8")
    assert "Row count differs" in core.check_file(ctx2, "p.csv")["problems"][0]


@pytest.fixture
def csv_env(env):
    env.fake.sample_value = Sample(["id", "label"], 3)
    return env


def test_zipped_and_gzipped_csv_are_compared_with_a_csv_sample(csv_env):
    root = csv_env.root
    good, bad = "id,label\n1,0\n2,1\n3,0\n", "id,label\n1,0\n"
    with zipfile.ZipFile(root / "good.zip", "w") as z:
        z.writestr("preds.csv", good)
    with zipfile.ZipFile(root / "bad.zip", "w") as z:
        z.writestr("preds.csv", bad)
    with gzip.open(root / "good.csv.gz", "wt") as f:
        f.write(good)
    assert core.check_file(csv_env.ctx, "good.zip")["ok"]
    assert core.check_file(csv_env.ctx, "good.csv.gz")["ok"]
    assert "Row count differs" in core.check_file(csv_env.ctx, "bad.zip")["problems"][0]
    with zipfile.ZipFile(root / "two.zip", "w") as z:
        z.writestr("a.csv", good)
        z.writestr("b.csv", good)
    out = core.check_file(csv_env.ctx, "two.zip")
    assert out["ok"] and "exactly one CSV" in out["notes"][0]


def test_parquet_sample_compares_columns_and_rows(env):
    env.fake.sample_value = Sample(["id", "label"], 3, ".parquet")
    shutil.copy(FIXTURES / "files" / "flat.parquet", env.root / "good.parquet")
    shutil.copy(FIXTURES / "files" / "nested.parquet", env.root / "other.parquet")
    assert core.check_file(env.ctx, "good.parquet")["ok"]
    out = core.check_file(env.ctx, "other.parquet")
    assert not out["ok"] and "Columns differ" in out["problems"][0] and "Row count differs" in out["problems"][1]
    assert not core.check_file(env.ctx, env.csv())["ok"]  # a CSV is the wrong type for a parquet sample


def test_parquet_reader_reads_nested_columns_and_rejects_damaged_files(tmp_path):
    shape = read_parquet_shape(FIXTURES / "files" / "nested.parquet")
    assert shape.columns == ["row_id", "probs", "meta", "score"] and shape.n_rows == 2
    (tmp_path / "broken.parquet").write_bytes(b"PAR1 not a footer")
    got, why = read_shape(tmp_path / "broken.parquet")
    assert got is None and "could not read" in why


# -- late submissions, closed competitions, lifetime caps --------------------------------------------------
def test_late_submission_allowed_and_labelled_when_kaggle_still_scores(env):
    env.fake.deadline = datetime(2026, 3, 1, tzinfo=UTC)  # before the test clock
    plan = core.submit(env.ctx, env.csv(), "late try")
    assert plan["late"] and "not count on the leaderboard" in plan["late_note"]
    assert "Late submission" in render.submit(plan, "UTC")
    assert core.submit(env.ctx, env.csv(), "late try", confirm=True)["result"] == "sent"
    assert core.status(env.ctx)["phase"] == "late"


def test_late_phase_uses_kaggles_live_allowance(env):
    env.fake.deadline = datetime(2026, 3, 1, tzinfo=UTC)
    env.fake.limits_value = Limits(5, 5, 95)  # daily limit 5, but Kaggle allows 95 more after the close
    assert core.submit(env.ctx, env.csv(), "m")["slots_left_after"] == 94


def test_lifetime_cap_gets_its_own_message(env):
    env.fake.limits_value = Limits(0, 5, 0, 40, True)
    with pytest.raises(LimitError) as e:
        core.submit(env.ctx, env.csv(), "m", confirm=True)
    assert "Lifetime cap" in e.value.message and "does not reset" in e.value.fix
    assert core.status(env.ctx)["lifetime_cap_reached"]


# -- leaderboard: empty boards, benchmark rows, direction ---------------------------------------------------
def test_reserve_covering_the_whole_limit_is_explained(tmp_path):
    ctx, fake = fixture_env(tmp_path, "example-one-sub")
    ctx.cfg.reserve = 1  # the daily limit is 1, so the reserve leaves nothing usable
    fake.sample_value = Sample(["id", "label"], 2)
    write(tmp_path, "p.csv", "id,label\n1,0\n2,1\n")

    plan = core.submit(ctx, "p.csv", "m")
    assert plan["result"] == "dry_run"
    assert "Daily limit is 1 and reserve is 1" in plan["blocked"]["message"]
    assert "Lower 'reserve'" in plan["blocked"]["fix"]
    assert "Reserve 1 covers the whole daily limit (1)" in render.status(core.status(ctx), "UTC")
    assert fake.sent == []


def test_empty_leaderboard_is_not_an_error(tmp_path, env):
    ctx, _ = fixture_env(tmp_path / "nfl", "nfl-big-data-bowl-2027")
    out = core.lb_snap(ctx)
    assert out["rows_saved"] == 0 and "no leaderboard" in out["note"] and "no leaderboard" in render.lb_snap(out, "UTC")
    env.fake.metric = "AUC"  # a normal competition before anyone has a score
    assert "nobody has a score yet" in core.lb_snap(env.ctx)["note"]


def test_lower_is_better_without_a_leaderboard(tmp_path):
    ctx, fake = fixture_env(tmp_path, "example-lower-comp")

    prof = core.profile(ctx)["profile"]
    assert prof["kind"] == "no_leaderboard" and prof["direction"] == "lower"
    assert prof["picks"] == 0 and prof["source"]["direction"] == "page"

    status = core.status(ctx)
    assert status["phase"] == "open" and status["last_lb_snapshot_utc"] is None
    assert "Submissions today: 0 of 5 used" in render.status(status, "UTC")

    snap = core.lb_snap(ctx)
    assert snap["rows_saved"] == 0 and "no leaderboard" in snap["note"]
    history = core.lb_history(ctx)
    assert history["direction"] == "lower" and history["snapshots"] == []
    assert "lower is better" in history["gap_note"]
    assert "No snapshots yet" in render.lb_history(history, "UTC")
    assert fake.lb == []  # all answers come from FakeAdapter; the test never touches the network


def test_host_benchmark_rows_are_not_ranked_as_teams(env):
    env.fake.seed_submission(env.clock["t"], "x")  # team name "You"
    env.fake.lb = [("reference.csv", 0.95), ("Ace", 0.80), ("You", 0.70), ("sample_submission.csv", 0.10)]
    out = core.lb_snap(env.ctx)
    assert out["your_rank"] == 2 and out["top_score"] == 0.80 and out["benchmark_rows_skipped"] == 2
    assert core.lb_history(env.ctx, top=1)["snapshots"][0]["gap_to_top1"] == 0.1


def test_lower_is_better_gaps_are_positive_when_behind(env):
    env.fake.metric = "Root Mean Squared Error"
    env.fake.seed_submission(env.clock["t"], "x")
    env.fake.lb = [("Ace", 0.10), ("Bee", 0.12), ("You", 0.15)]
    core.lb_snap(env.ctx)
    h = core.lb_history(env.ctx, top=2)
    assert h["direction"] == "lower" and h["snapshots"][0]["gap_to_top1"] == 0.05
    assert h["snapshots"][0]["gap_to_topn"] == 0.03 and "lower is better" in h["gap_note"]


def test_unknown_direction_shows_the_plain_distance(env):
    env.fake.seed_submission(env.clock["t"], "x")
    env.fake.lb = [("Ace", 1.0), ("You", 1.0)]  # tied board, no metric name: ck can't tell
    core.lb_snap(env.ctx)
    h = core.lb_history(env.ctx, top=1)
    assert h["direction"] == "unknown" and h["snapshots"][0]["gap_to_top1"] == 0.0 and "doesn't know" in h["gap_note"]


def test_best_so_far_follows_the_direction(tmp_path):
    ctx, _ = fixture_env(tmp_path, "santa-2026")  # lower is better
    out = core.subs(ctx)
    assert out["best"]["public_score"] == 125410.0 and "lower is better" in render.subs(out, "UTC")


# -- submission outcomes and simulations -------------------------------------------------------------------
def test_outcome_reads_failed_reruns_replaced_and_error_with_scores():
    def sub(status, public=None, error=""):
        return Submission(1, datetime(2026, 1, 1, tzinfo=UTC), "d", "f", status, public, None, "", error)

    assert core.outcome(sub("pending")) == "pending"
    assert core.outcome(sub("complete", 0.5)) == "scored"
    assert core.outcome(sub("error", 0.2)) == "scored"  # Kaggle marks some of these ERROR and still scores them
    assert core.outcome(sub("complete", None, "Your notebook hit an unhandled error while rerunning")) == "failed"
    assert core.outcome(sub("error", None, "Replaced by Private Rerun")) == "replaced"
    assert core.outcome(sub("complete")) == "done"


def test_failed_reruns_are_shown_with_their_reason(tmp_path):
    ctx, _ = fixture_env(tmp_path, "birdclef-2026")
    out = core.subs(ctx)
    assert [s["outcome"] for s in out["submissions"]] == ["scored", "failed", "failed"]
    assert "exceeded the allowed runtime" in render.subs(out, "UTC")


def test_simulation_ratings_are_logged_once_per_submission(tmp_path):
    ctx, fake = fixture_env(tmp_path, "the-pokemon-company-ptcg-ai-battle-challenge-playground")
    core.profile(ctx)
    assert core.subs(ctx, sync=True)["new_events"] == 2
    for rating in (660.0, 671.5, 640.25):  # the rating moves after every game
        fake._subs[0].public_score = rating
        assert core.subs(ctx, sync=True)["new_events"] == 0


# -- the real adapter pages through long lists (fake HTTP layer, no network) -------------------------------
class _Client:
    def __init__(self, subs_pages=None):
        self.subs_pages = subs_pages or {}
        api = SimpleNamespace(list_submissions=self.list_submissions)
        self.competitions = SimpleNamespace(competition_api_client=api)
        self.tokens: list[str] = []

    def list_submissions(self, req):
        self.tokens.append(req.page_token)
        rows, nxt = self.subs_pages[req.page_token]
        return SimpleNamespace(submissions=rows, next_page_token=nxt)


def _raw_sub(ref):
    return SimpleNamespace(
        ref=ref,
        date=datetime(2026, 1, 1, tzinfo=UTC),
        description=f"s{ref}",
        file_name="submission.csv",
        status=SimpleNamespace(name="COMPLETE"),
        public_score="0.5",
        private_score="",
        team_name="T",
        error_description="",
    )


def test_real_adapter_pages_through_submissions_beyond_100():
    client = _Client(
        {"": ([_raw_sub(i) for i in range(100)], "p2"), "p2": ([_raw_sub(i) for i in range(100, 130)], "")}
    )
    adapter = KaggleAdapter(min_interval=0)
    adapter._api = SimpleNamespace(build_kaggle_client=lambda: contextlib.nullcontext(client))
    assert len(adapter.submissions("c")) == 100 and client.tokens == [""]
    assert len(adapter.submissions("c", all_pages=True)) == 130 and client.tokens == ["", "", "p2"]


def test_real_adapter_pages_through_the_data_file_list_and_reads_pages():
    pages = {"": (["sample_submission.csv", "a.csv"], "t2"), "t2": (["b.csv"], "")}

    def list_data_files(req):
        names, nxt = pages[req.page_token]
        return SimpleNamespace(files=[SimpleNamespace(name=n) for n in names], next_page_token=nxt)

    def list_pages(slug):
        return [SimpleNamespace(name="Evaluation ", content="<p>Lower   is <b>better</b>.</p>")]

    adapter = KaggleAdapter(min_interval=0)
    adapter._api = SimpleNamespace(competition_list_pages=list_pages)
    client = SimpleNamespace(
        competitions=SimpleNamespace(competition_api_client=SimpleNamespace(list_data_files=list_data_files))
    )
    adapter._sdk = lambda fn: fn(client)
    assert adapter.data_files("c") == ["sample_submission.csv", "a.csv", "b.csv"]
    assert adapter.pages("c") == {"Evaluation": "Lower is better ."}


SLUGS = sorted(p.stem for p in (FIXTURES / "profiles").glob("*.json"))


@pytest.mark.parametrize("slug", SLUGS)
def test_every_read_command_works_on_every_fixture_competition(tmp_path, slug):
    """status, subs, lb snap/history, watch, recap and picks give an answer (or a clear fix) for every kind."""
    ctx, _ = fixture_env(tmp_path, slug)
    texts = [
        render.status(core.status(ctx), "UTC"),
        render.subs(core.subs(ctx, sync=True), "UTC"),
        render.lb_snap(core.lb_snap(ctx), "UTC"),
        render.lb_history(core.lb_history(ctx), "UTC"),
        render.watch(core.watch(ctx, once=True), "UTC"),
        render.recap(core.recap(ctx), "UTC"),
    ]
    try:
        texts.append(render.picks(core.picks(ctx), "UTC"))
    except UsageError as e:  # only when the score direction is unknown, and the fix says how to set it
        assert "[profile]" in e.fix
    assert all(isinstance(t, str) and t for t in texts)


def test_real_adapter_maps_kaggles_competition_fields():
    comp = SimpleNamespace(
        title="Some Challenge",
        deadline=datetime(2027, 3, 1, 23, 59),
        max_daily_submissions=3,
        user_has_entered=True,
        is_kernels_submissions_only=True,
        submissions_disabled=False,
        merger_deadline=datetime(2027, 2, 22, 23, 59),
        new_entrant_deadline=None,
        evaluation_metric="Mean Absolute Error",
        max_team_size=5,
        tags=[SimpleNamespace(name="tabular"), None],
    )
    client = SimpleNamespace(
        competitions=SimpleNamespace(competition_api_client=SimpleNamespace(get_competition=lambda r: comp))
    )
    adapter = KaggleAdapter(min_interval=0)
    adapter._sdk = lambda fn: fn(client)
    info = adapter.comp_info("some-challenge")
    assert (info.title, info.max_daily, info.joined, info.code_only, info.team_size) == (
        "Some Challenge",
        3,
        True,
        True,
        5,
    )
    assert info.deadline.tzinfo is not None and info.entry_deadline is None and info.tags == ["tabular"]
    assert info.metric == "Mean Absolute Error"
