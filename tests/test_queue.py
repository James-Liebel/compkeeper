"""`ck queue`: pushing queued notebook folders as session slots free up, on a fake Kaggle. Never a real push."""

import json
from pathlib import Path

import pytest

from compkeeper import pushqueue
from compkeeper.adapter import Quota
from compkeeper.cli import main
from compkeeper.errors import ApiError, UsageError
from compkeeper.lock import try_lock
from compkeeper.store import Store

SRC = Path(__file__).resolve().parents[1] / "src" / "compkeeper"


def notebook(root: Path, slug: str, acc: str = "gpu", owner: str = "alice", **meta) -> str:
    """A notebook folder like `kaggle kernels init` makes, inside the project folder."""
    folder = root / "notebooks" / slug
    folder.mkdir(parents=True, exist_ok=True)
    data = {
        "id": f"{owner}/{slug}",
        "title": slug,
        "code_file": "train.ipynb",
        "language": "python",
        "kernel_type": "notebook",
        "is_private": "true",
        "enable_gpu": "true" if acc == "gpu" else "false",
        "enable_tpu": "true" if acc == "tpu" else "false",
        **meta,
    }
    (folder / "kernel-metadata.json").write_text(json.dumps(data), encoding="utf-8")
    (folder / "train.ipynb").write_text('{"cells": [], "metadata": {}}', encoding="utf-8")
    return str(folder)


def jobs(env) -> dict:
    return {j["id"]: j for j in pushqueue.listing(env.ctx)["jobs"]}


def one_pass(env, confirm=True, **caps):
    return pushqueue.run_pass(env.ctx, confirm, pushqueue.caps(env.ctx, **caps))


# -- add / list / remove ------------------------------------------------------------------------
def test_add_copies_the_notebook_so_later_edits_do_not_change_the_job(env):
    folder = notebook(env.root, "train")
    out = pushqueue.add(env.ctx, folder, priority=2)
    job = out["job"]
    assert (job["ref"], job["accelerator"], job["state"], job["priority"], out["ahead"]) == (
        "alice/train",
        "gpu",
        "waiting",
        2,
        0,
    )
    copy = Path(job["copy"])
    assert (copy / "kernel-metadata.json").is_file() and (copy / "train.ipynb").is_file()
    Path(folder, "train.ipynb").write_text("edited later", encoding="utf-8")
    assert (copy / "train.ipynb").read_text(encoding="utf-8") != "edited later"
    second = pushqueue.add(env.ctx, notebook(env.root, "other"))
    assert second["ahead"] == 1  # same accelerator, lower priority: goes after job 1


def test_list_shows_push_order_waiting_by_priority(env):
    low = pushqueue.add(env.ctx, notebook(env.root, "low"), priority=0)["job"]["id"]
    high = pushqueue.add(env.ctx, notebook(env.root, "high"), priority=9)["job"]["id"]
    d = pushqueue.listing(env.ctx)
    assert [j["id"] for j in d["jobs"]] == [high, low] and d["counts"]["waiting"] == 2


def test_folder_checks_refuse_outside_and_escaping_code_files(env, tmp_path_factory):
    away = tmp_path_factory.mktemp("away")
    with pytest.raises(UsageError) as e:
        pushqueue.add(env.ctx, notebook(away, "nb"))
    assert e.value.id == "notebook.folder" and "outside the project" in e.value.message
    assert pushqueue.add(env.ctx, notebook(away, "nb"), from_cli=True, allow_outside=True)["job"]["ref"] == "alice/nb"
    with pytest.raises(UsageError, match="kaggle"):
        pushqueue.add(env.ctx, str(Path.home() / ".kaggle"), from_cli=True, allow_outside=True)
    bad = {
        "escape": {"code_file": "../../secret.py"},
        "drive": {"code_file": "C:/Windows/win.ini"},
        "creds": {"code_file": "kaggle.json"},
        "noid": {"id": ""},
        "version": {"id": "alice/nb/3"},
        "lang": {"language": "cobol"},
        "type": {"kernel_type": "app"},
    }
    for name, meta in bad.items():
        with pytest.raises(UsageError) as e:
            pushqueue.add(env.ctx, notebook(env.root, name, **meta))
        assert e.value.id == "notebook.folder" and e.value.fix, name
    empty = env.root / "notebooks" / "empty"
    empty.mkdir(parents=True)
    with pytest.raises(UsageError, match="No kernel-metadata.json"):
        pushqueue.add(env.ctx, str(empty))
    assert [j["ref"] for j in jobs(env).values()] == ["alice/nb"]  # nothing half-added
    assert not (env.cfg.state_dir / "queue" / "2").exists()


def test_accelerator_flag_must_agree_with_the_metadata(env):
    with pytest.raises(UsageError, match="GPU run, but you asked for TPU"):
        pushqueue.add(env.ctx, notebook(env.root, "g", "gpu"), accelerator="tpu")
    assert pushqueue.add(env.ctx, notebook(env.root, "t", "tpu"), accelerator="tpu")["job"]["accelerator"] == "tpu"
    assert pushqueue.add(env.ctx, notebook(env.root, "c", "cpu"), accelerator="none")["job"]["accelerator"] == "cpu"
    shape = notebook(env.root, "s", "cpu", machine_shape="NewChip9000")
    with pytest.raises(UsageError, match="machine_shape"):  # ck doesn't know it: ask instead of guessing
        pushqueue.add(env.ctx, shape)
    assert pushqueue.add(env.ctx, shape, accelerator="gpu")["job"]["accelerator"] == "gpu"
    tpu_shape = notebook(env.root, "v5", "cpu", machine_shape="TpuV5E8")
    assert pushqueue.add(env.ctx, tpu_shape)["job"]["accelerator"] == "tpu"


def test_remove_takes_a_job_off_and_never_cancels_the_run(env):
    a = pushqueue.add(env.ctx, notebook(env.root, "a"))["job"]["id"]
    b = pushqueue.add(env.ctx, notebook(env.root, "b"))["job"]["id"]
    one_pass(env, max_gpu=1)
    out = pushqueue.remove(env.ctx, [a, b])
    assert {r["id"] for r in out["removed"]} == {a, b}
    assert len(out["notes"]) == 1 and "never cancels" in out["notes"][0]
    assert env.fake.runs[("alice/a", 1)].status == "queued"  # still on Kaggle
    assert not (env.cfg.state_dir / "queue" / str(b)).exists()
    with pytest.raises(UsageError, match="no queue job"):
        pushqueue.remove(env.ctx, [a])


# -- run ----------------------------------------------------------------------------------------
def test_dry_run_pushes_nothing(env):
    job = pushqueue.add(env.ctx, notebook(env.root, "train"))["job"]["id"]
    d = pushqueue.run(env.ctx, confirm=False)
    assert d["dry_run"] and d["passes"] == 1 and d["pushed"] == []
    assert [p["id"] for p in d["last"]["would_push"]] == [job]
    assert env.fake.pushed == [] and "push_kernel" not in env.fake.calls
    assert jobs(env)[job]["state"] == "waiting"


def test_pushes_by_priority_within_each_cap_and_fetches_outputs_when_runs_end(env):
    t_low = pushqueue.add(env.ctx, notebook(env.root, "tpu-low", "tpu"), priority=1)["job"]["id"]
    t_high = pushqueue.add(env.ctx, notebook(env.root, "tpu-high", "tpu"), priority=5)["job"]["id"]
    g = pushqueue.add(env.ctx, notebook(env.root, "gpu-a", "gpu"))["job"]["id"]
    d = one_pass(env, max_tpu=1, max_gpu=2)
    assert sorted(p["id"] for p in d["pushed"]) == sorted([t_high, g])
    assert [h["id"] for h in d["held"]] == [t_low] and "1 TPU session" in d["held"][0]["why"]
    assert d["sessions"]["tpu"]["active"] == 1 and d["sessions"]["tpu"]["cap"] == 1
    # the pushed runs are tracked like `ck kernels track`, marked as queue pushes
    row = env.ctx.store.db.execute("SELECT how, accelerator FROM kernels WHERE ref='alice/tpu-high'").fetchone()
    assert (row["how"], row["accelerator"]) == ("queue", "tpu")

    env.advance(minutes=10)
    assert one_pass(env, max_tpu=1)["pushed"] == []  # still running: the TPU slot stays taken
    run = env.fake.runs[("alice/tpu-high", 1)]
    run.status, run.files = "complete", {"submission.csv": b"id,label\n1,0\n", "weights.bin": b"\0"}
    env.advance(minutes=10)
    d = one_pass(env, max_tpu=1)
    assert [e["result"] for e in d["ended"]] == ["complete"] and [p["id"] for p in d["pushed"]] == [t_low]
    assert "kernel.complete" in [a["type"] for a in d["alerts"]]
    out = env.root / ".ck" / "kernels" / "alice__tpu-high" / "v1"
    assert (out / "submission.csv").read_bytes() == b"id,label\n1,0\n" and (out / "log.txt").is_file()
    done = jobs(env)[t_high]
    assert done["state"] == "ended" and done["result"] == "complete"
    assert Path(done["fetched_dir"]) == Path(".ck/kernels/alice__tpu-high/v1")


def test_error_and_cancelled_runs_are_fetched_too(env):
    a = pushqueue.add(env.ctx, notebook(env.root, "a"))["job"]["id"]
    b = pushqueue.add(env.ctx, notebook(env.root, "b"))["job"]["id"]
    one_pass(env, max_gpu=2)
    env.fake.runs[("alice/a", 1)].status = "error"
    env.fake.runs[("alice/a", 1)].failure = "Notebook Threw Exception"
    env.fake.runs[("alice/b", 1)].status = "cancelled"
    env.advance(minutes=10)
    d = one_pass(env, max_gpu=2)
    assert sorted(e["result"] for e in d["ended"]) == ["cancelled", "error"]
    j = jobs(env)
    assert (j[a]["result"], j[b]["result"]) == ("error", "cancelled") and "Threw Exception" in j[a]["note"]
    assert (env.root / ".ck" / "kernels" / "alice__a" / "v1" / "log.txt").is_file()
    assert (env.root / ".ck" / "kernels" / "alice__b" / "v1" / "log.txt").is_file()


def test_refused_for_full_sessions_waits_and_learns_the_cap(env):
    job = pushqueue.add(env.ctx, notebook(env.root, "t", "tpu"))["job"]["id"]
    env.fake.push_error = ApiError(
        "Kaggle rejected the request: Maximum batch TPU session count of 2 reached", definite=True, status=400
    )
    d = one_pass(env, max_tpu=5)
    assert d["pushed"] == [] and d["failed"] == [] and "busy" in d["held"][0]["why"]
    j = jobs(env)[job]
    assert (j["state"], j["holds"]) == ("waiting", 1)
    assert env.ctx.store.get_state("learned.tpu_sessions") == 2
    assert pushqueue.caps(env.ctx)["tpu"] == {"cap": 2, "from": "Kaggle's message"}
    env.advance(minutes=20)
    d = one_pass(env, max_tpu=5)
    assert d["pushed"] == [] and "waits until" in d["held"][0]["why"] and "push_kernel" in env.fake.calls
    assert env.fake.calls.count("push_kernel") == 1  # held: no second try inside the hold
    env.advance(minutes=15)
    assert [p["id"] for p in one_pass(env, max_tpu=5)["pushed"]] == [job]


def test_sessions_full_as_kaggles_answer_or_as_the_runs_failure_also_waits(env):
    job = pushqueue.add(env.ctx, notebook(env.root, "g"))["job"]["id"]
    env.fake.push_refusal = "Maximum batch GPU session count of 1 reached"
    assert one_pass(env)["failed"] == [] and jobs(env)[job]["state"] == "waiting"
    env.advance(minutes=31)
    assert one_pass(env)["pushed"]  # pushed now; but Kaggle then refuses to start it
    run = env.fake.runs[("alice/g", 1)]
    run.status, run.failure = "error", "Maximum batch GPU session count of 1 reached"
    env.advance(minutes=10)
    d = one_pass(env)
    assert [e["result"] for e in d["ended"]] == ["held"]
    j = jobs(env)[job]
    assert (j["state"], j["version"], j["holds"]) == ("waiting", None, 2)
    env.advance(minutes=31)
    d = one_pass(env)
    assert [p["version"] for p in d["pushed"]] == [2]


def test_unclear_push_is_settled_by_looking_not_by_pushing_again(env):
    job = pushqueue.add(env.ctx, notebook(env.root, "g"))["job"]["id"]
    env.fake.add_run("alice/g", 4, "complete")  # an older version already on Kaggle
    env.fake.lose_reply_after_push = ApiError("Could not reach Kaggle, or it did not answer: timeout")
    d = one_pass(env, max_gpu=3)
    assert d["pushed"] == [] and jobs(env)[job]["state"] == "pushing" and len(env.fake.pushed) == 1
    env.advance(minutes=10)
    d = one_pass(env, max_gpu=3)
    assert len(env.fake.pushed) == 1  # never pushed twice
    assert d["settled"] == [{"id": job, "ref": "alice/g", "version": 5, "result": "pushed"}]
    assert jobs(env)[job]["state"] == "pushed" and jobs(env)[job]["version"] == 5


def test_unclear_push_with_nothing_on_kaggle_waits_30_minutes_then_gives_up_after_three(env):
    job = pushqueue.add(env.ctx, notebook(env.root, "g"))["job"]["id"]

    def unclear():
        env.fake.push_error = ApiError("Could not reach Kaggle, or it did not answer: reset")

    unclear()
    d = one_pass(env, max_gpu=3)
    assert jobs(env)[job]["state"] == "pushing" and d["sessions"]["gpu"]["active"] == 1  # it may hold a slot
    env.advance(minutes=10)
    one_pass(env, max_gpu=3)
    assert env.fake.calls.count("push_kernel") == 1  # no blind second push
    for n in (2, 3):
        env.advance(minutes=31)
        unclear()
        one_pass(env, max_gpu=3)  # settled back to waiting, then pushed again in the same pass
        assert env.fake.calls.count("push_kernel") == n
    env.advance(minutes=31)
    one_pass(env, max_gpu=3)
    j = jobs(env)[job]
    assert j["state"] == "failed" and j["unclear"] == 3 and "kaggle kernels push -p" in j["note"]
    assert env.fake.calls.count("push_kernel") == 3


def test_definite_refusal_fails_that_job_and_the_next_one_goes(env):
    bad = pushqueue.add(env.ctx, notebook(env.root, "bad"), priority=9)["job"]["id"]
    good = pushqueue.add(env.ctx, notebook(env.root, "good"))["job"]["id"]
    env.fake.push_error = ApiError("Kaggle rejected the request: Invalid dataset source", definite=True, status=400)
    d = one_pass(env, max_gpu=2)
    assert [f["id"] for f in d["failed"]] == [bad] and [p["id"] for p in d["pushed"]] == [good]
    assert "Invalid dataset source" in jobs(env)[bad]["note"]


def test_rate_limit_stops_the_pass_and_the_job_waits(env):
    a = pushqueue.add(env.ctx, notebook(env.root, "a"))["job"]["id"]
    pushqueue.add(env.ctx, notebook(env.root, "b", "cpu"))
    env.fake.push_error = ApiError("Kaggle says too many requests (HTTP 429).", "", True, 429)
    d = one_pass(env, max_gpu=2)
    assert d["pushed"] == [] and len(d["held"]) == 2 and env.fake.calls.count("push_kernel") == 1
    assert jobs(env)[a]["state"] == "waiting"


def test_no_usable_quota_hours_holds_gpu_and_tpu_but_not_cpu(env):
    env.fake.quota_value = Quota(30, 30, 0, 20, env.clock["t"])  # GPU used up, TPU fine
    g = pushqueue.add(env.ctx, notebook(env.root, "g", "gpu"))["job"]["id"]
    t = pushqueue.add(env.ctx, notebook(env.root, "t", "tpu"))["job"]["id"]
    c = pushqueue.add(env.ctx, notebook(env.root, "c", "cpu"))["job"]["id"]
    d = one_pass(env)
    assert sorted(p["id"] for p in d["pushed"]) == sorted([t, c])
    assert d["held"][0]["id"] == g and "No usable GPU hours" in d["held"][0]["why"]
    assert env.fake.calls.count("quota") == 1  # one quota read per pass


def test_sessions_ck_did_not_push_count_too(env):
    """A tracked run from `ck kernels track` (or discovery) holds a slot like a queued push does."""
    env.fake.add_run("alice/manual", 2, "running", accelerator="gpu")
    from compkeeper import kernels

    kernels.track(env.ctx, "alice/manual")
    pushqueue.add(env.ctx, notebook(env.root, "g"))
    assert one_pass(env, max_gpu=1)["pushed"] == []


def test_read_only_project_never_pushes(make_env):
    env = make_env(allow_submit=False)
    pushqueue.add(env.ctx, notebook(env.root, "g"))  # adding is local, so it's fine
    with pytest.raises(UsageError) as e:
        pushqueue.run(env.ctx, confirm=True)
    assert e.value.id == "submit.off" and env.fake.pushed == []
    assert pushqueue.run(env.ctx, confirm=False)["last"]["would_push"]  # the plan still works


def test_only_one_runner_per_folder(env):
    pushqueue.add(env.ctx, notebook(env.root, "g"))
    with try_lock(env.cfg.state_dir / "queue.lock") as got:
        assert got
        with pytest.raises(UsageError) as e:
            pushqueue.run(env.ctx, confirm=True, once=True)
    assert e.value.id == "usage.queue_running" and env.fake.pushed == []


def test_interrupted_mid_push_then_restarted_never_pushes_twice(env):
    job = pushqueue.add(env.ctx, notebook(env.root, "g"))["job"]["id"]
    env.fake.lose_reply_after_push = KeyboardInterrupt()  # Ctrl-C right after Kaggle saved the push
    d = pushqueue.run(env.ctx, confirm=True, sleep=lambda s: None)
    assert d["stopped"] and len(env.fake.pushed) == 1
    env.ctx.store.close()
    env.open()  # a new process
    assert jobs(env)[job]["state"] == "pushing"
    env.advance(minutes=5)
    d = pushqueue.run(env.ctx, confirm=True, once=True)
    assert len(env.fake.pushed) == 1 and jobs(env)[job]["state"] == "pushed"


def test_run_loop_keeps_going_until_the_queue_is_empty_and_the_runs_ended(env):
    pushqueue.add(env.ctx, notebook(env.root, "a"))
    pushqueue.add(env.ctx, notebook(env.root, "b"))
    reports, sleeps = [], []

    def sleep(s):
        sleeps.append(s)
        env.advance(seconds=s)
        for run in env.fake.runs.values():  # each run finishes during the wait
            run.status = "complete"

    limits = pushqueue.caps(env.ctx, max_gpu=1)
    d = pushqueue.run(env.ctx, confirm=True, interval=600, limits=limits, report=reports.append, sleep=sleep)
    assert not d["stopped"] and len(d["pushed"]) == 2 and d["waiting"] == 0 and d["active"] == 0
    assert sleeps == [600, 600] and len(reports) == 3 and reports[-1]["next_pass_s"] is None
    assert env.ctx.store.get_state("queue.last_pass_utc")


def test_transient_kaggle_errors_back_off_instead_of_stopping(env, monkeypatch):
    pushqueue.add(env.ctx, notebook(env.root, "a"))
    real, calls = pushqueue.run_pass, []

    def flaky(ctx, confirm, limits):
        calls.append(1)
        if len(calls) == 1:
            raise ApiError("Could not reach Kaggle, or it did not answer: reset")
        return real(ctx, confirm, limits)

    monkeypatch.setattr(pushqueue, "run_pass", flaky)
    reports = []
    d = pushqueue.run(env.ctx, confirm=True, report=reports.append, sleep=lambda s: None, max_passes=1)
    assert "error" in reports[0] and reports[0]["next_pass_s"] == 1200 and len(d["pushed"]) == 1


def test_queue_never_cancels_deletes_or_submits():
    text = (SRC / "pushqueue.py").read_text(encoding="utf-8").lower()
    for word in ("cancel_kernel", "delete_kernel", "kernels_delete", "cancel_session", "submit_file", "submit_code"):
        assert word not in text
    adapter = (SRC / "adapter.py").read_text(encoding="utf-8")
    assert adapter.count("api.kernels_push") == 1  # the one push call, behind push_kernel


def test_migration_5_upgrades_a_0_5_database(tmp_path):
    import sqlite3

    from compkeeper.store import MIGRATIONS

    path = tmp_path / "state.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE schema_version (version INTEGER NOT NULL, applied_utc TEXT NOT NULL)")
    for n, m in enumerate(MIGRATIONS[:4], 1):
        m(db)
        db.execute("INSERT INTO schema_version VALUES (?, 'x')", (n,))
    db.commit()
    db.close()
    s = Store(path)
    assert s.version() == 5 and s.db.execute("SELECT COUNT(*) FROM push_queue").fetchone()[0] == 0


# -- CLI and MCP --------------------------------------------------------------------------------
def test_cli_queue_add_list_run_remove(env, capsys):
    base = ["--dir", str(env.root)]
    folder = notebook(env.root, "train", "tpu")
    assert main([*base, "queue", "add", folder, "--priority", "3"], adapter=env.fake) == 0
    out = capsys.readouterr().out
    assert "Queued job 1: alice/train (TPU, priority 3, first in line)" in out and "ck queue run --yes" in out
    assert main([*base, "queue", "run"], adapter=env.fake) == 0
    out = capsys.readouterr().out
    assert "Would push job 1" in out and "Dry run" in out and env.fake.pushed == []
    assert main([*base, "queue", "run", "--yes", "--once", "--max-tpu", "1"], adapter=env.fake) == 0
    out = capsys.readouterr().out
    assert "Pushed job 1: alice/train v1 (TPU)" in out and "TPU 1/1" in out
    assert main([*base, "--json", "queue"], adapter=env.fake) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["command"] == "queue list" and d["jobs"][0]["state"] == "pushed"
    assert main([*base, "queue", "remove", "1"], adapter=env.fake) == 0
    assert "never cancels" in capsys.readouterr().out
    assert main([*base, "queue", "add"], adapter=env.fake) == 2
    assert "needs a notebook folder" in capsys.readouterr().err
    assert main([*base, "queue", "remove", "x"], adapter=env.fake) == 2
    assert main([*base, "queue", "run", "extra"], adapter=env.fake) == 2


def test_cli_queue_help_has_examples(capsys):
    with pytest.raises(SystemExit):
        main(["queue", "--help"])
    out = capsys.readouterr().out
    assert "ck queue add notebooks/" in out and "ck queue run --yes" in out and "never cancels" in out


def test_mcp_queue_tools_add_and_list_but_never_push(env, tmp_path_factory):
    from compkeeper.mcp_server import build_tools

    tools = build_tools(env.root, env.fake)
    added = tools["add_to_push_queue"](folder="notebooks/train", priority=1, by="agent-1")
    assert added["ok"] is False and added["error"]["id"] == "notebook.folder"  # not there yet
    notebook(env.root, "train")
    added = tools["add_to_push_queue"](folder="notebooks/train", by="agent-1")
    assert added["ok"] and added["job"]["added_by"] == "agent-1"
    away = notebook(tmp_path_factory.mktemp("away"), "nb")
    refused = tools["add_to_push_queue"](folder=away)
    assert refused["ok"] is False and "outside the project" in refused["error"]["message"]
    listed = tools["list_push_queue"]()
    assert [j["ref"] for j in listed["jobs"]] == ["alice/train"] and env.fake.calls == []
    assert env.fake.pushed == []


def test_real_adapter_push_is_sent_once_and_maps_kaggles_answer(tmp_path):
    """KaggleAdapter.push_kernel with a stand-in for the kaggle API object: no network, no retry on failure."""
    from types import SimpleNamespace

    from compkeeper.adapter import KaggleAdapter

    class Api:
        def __init__(self, answers):
            self.answers, self.calls = list(answers), []

        def kernels_push(self, folder):
            self.calls.append(folder)
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

    adapter = KaggleAdapter(min_interval=0)
    adapter._api = Api([SimpleNamespace(ref="alice/train", version_number=7, url="https://k/alice/train", error="")])
    res = adapter.push_kernel(tmp_path)
    assert (res.ref, res.version, res.error) == ("alice/train", 7, "") and adapter._api.calls == [str(tmp_path)]
    adapter._api = Api([SimpleNamespace(ref="", version_number=0, url="", error="Maximum batch GPU session count")])
    assert adapter.push_kernel(tmp_path).error.startswith("Maximum batch")
    adapter._api = Api([ConnectionError("reset"), SimpleNamespace(ref="x/y", version_number=1, url="", error="")])
    with pytest.raises(ApiError) as e:
        adapter.push_kernel(tmp_path)
    assert not e.value.definite and len(adapter._api.calls) == 1  # never retried: a retry could start two runs
