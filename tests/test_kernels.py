"""`ck kernels`: tracking notebook runs on a fake Kaggle, fetching and scanning when they end. Never cancels."""

import json
from datetime import timedelta
from pathlib import Path

import pytest

from compkeeper import kernels, scan
from compkeeper.adapter import KernelInfo
from compkeeper.cli import main
from compkeeper.errors import UsageError

HF = "hf_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7"


def log(*lines, start=0.0, step=60.0):
    return json.dumps(
        [{"stream_name": "stdout", "time": start + i * step, "data": ln + "\n"} for i, ln in enumerate(lines)]
    )


def test_refs_from_names_versions_and_links():
    assert kernels.parse_ref("Alice/My-NB") == ("alice/my-nb", None)
    assert kernels.parse_ref("alice/my-nb/v3") == ("alice/my-nb", 3)
    assert kernels.parse_ref("https://www.kaggle.com/code/alice/my-nb/versions/7") == ("alice/my-nb", 7)
    with pytest.raises(UsageError):
        kernels.parse_ref("not a notebook")


def test_a_run_goes_queued_running_complete_and_is_fetched_once(env):
    run = env.fake.add_run("alice/train", 4, "queued")
    assert kernels.track(env.ctx, "alice/train")["version"] == 4
    types = [a["type"] for a in kernels.check(env.ctx)["alerts"]]
    assert types == ["kernel.queued"]
    run.status = "running"
    env.advance(minutes=30)
    assert [a["type"] for a in kernels.check(env.ctx)["alerts"]] == ["kernel.running"]
    run.status, run.log = "complete", log("epoch 1", "epoch 2", "done", step=1800)
    run.files = {"submission.csv": b"id,label\n1,0\n", "model.bin": b"\0" * 10, "../evil.csv": b"x"}
    env.advance(hours=1)
    alerts = kernels.check(env.ctx)["alerts"]
    assert [a["type"] for a in alerts] == ["kernel.complete"] and "1h 00m" in alerts[0]["text"]
    folder = env.root / ".ck" / "kernels" / "alice__train" / "v4"
    assert (folder / "submission.csv").read_bytes() == b"id,label\n1,0\n"
    assert not (folder / "model.bin").exists() and not (env.root / ".ck" / "kernels" / "evil.csv").exists()
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert {s["why"] for s in manifest["skipped"]} == {"not in [kernels] fetch", "unsafe path"}
    calls = len(env.fake.calls)
    assert kernels.check(env.ctx)["alerts"] == [] and len(env.fake.calls) == calls  # ended: no more Kaggle calls
    k = kernels.listing(env.ctx, live=False)["kernels"][0]
    assert (k["status"], k["runtime_s"]) == ("complete", 3600)
    assert Path(k["fetched_dir"]) == Path(".ck/kernels/alice__train/v4")


def test_failed_run_alert_has_the_reason_and_the_last_lines_with_secrets_masked(env):
    run = env.fake.add_run("alice/train", 2, "running")
    kernels.track(env.ctx, "alice/train/v2")
    kernels.check(env.ctx)
    run.status, run.failure = "error", "Notebook Threw Exception"
    run.log = log("loading", f"token={HF}", "Traceback (most recent call last):", "RuntimeError: CUDA out of memory")
    alerts = kernels.check(env.ctx)["alerts"]
    by_type = {a["type"]: a for a in alerts}
    assert set(by_type) == {"kernel.error", "kernel.secret"}
    err = by_type["kernel.error"]
    assert "Notebook Threw Exception" in err["text"] and err["last_lines"][-1].startswith("RuntimeError")
    assert HF not in json.dumps(alerts) and "hf_A1..Q7" not in json.dumps(alerts)
    saved = (env.root / ".ck" / "kernels" / "alice__train" / "v2" / "log.txt").read_text(encoding="utf-8")
    assert HF not in saved and scan.mask(HF) in saved
    assert HF not in json.dumps(kernels.history(env.ctx, "alice/train"))


def test_long_queue_alert_says_ck_never_cancels(env):
    env.fake.add_run("alice/train", 1, "queued")
    kernels.track(env.ctx, "alice/train/v1")
    kernels.check(env.ctx)
    env.advance(hours=7)
    alerts = kernels.check(env.ctx)["alerts"]
    assert [a["type"] for a in alerts] == ["kernel.queued_long"] and "never cancels" in alerts[0]["text"]
    env.advance(hours=1)
    assert kernels.check(env.ctx)["alerts"] == []  # said once


def test_discovery_adds_your_recent_runs_at_most_every_30_minutes(env):
    assert not env.cfg.get("kernels.discover")  # off unless one folder turns it on (review S9)
    env.cfg.settings["kernels.discover"] = (True, "ck.toml")
    t = env.clock["t"]
    env.fake.mine = [
        KernelInfo("alice/fresh", "Fresh", 3, t - timedelta(hours=2), "gpu"),
        KernelInfo("alice/old", "Old", 9, t - timedelta(days=3), "cpu"),
        KernelInfo("alice/listed", "Listed", 0, t - timedelta(hours=1), "cpu"),  # like Kaggle's list: no version
    ]
    env.fake.add_run("alice/listed", 6, "queued")
    env.fake.add_run("alice/fresh", 3, "running")
    assert kernels.check(env.ctx)["discovered"] == ["alice/fresh/v3", "alice/listed/v6"]
    n = env.fake.calls.count("my_kernels")
    kernels.check(env.ctx)
    assert env.fake.calls.count("my_kernels") == n
    env.advance(minutes=31)
    kernels.check(env.ctx)
    assert env.fake.calls.count("my_kernels") == n + 1


def test_session_cap_is_learned_from_kaggles_message(env):
    run = env.fake.add_run("alice/train", 5, "queued")
    kernels.track(env.ctx, "alice/train/v5")
    kernels.check(env.ctx)
    run.status, run.failure = "error", "Kernel push error: Maximum batch GPU session count of 2 reached"
    kernels.check(env.ctx)
    assert env.ctx.store.get_state("learned.gpu_sessions") == 2


def test_old_fetched_versions_are_pruned(env):
    env.cfg.settings["kernels.keep_versions"] = (2, "test")
    for v in (1, 2, 3):
        env.fake.add_run("alice/train", v, "complete", log=log("ok"))
        kernels.fetch(env.ctx, f"alice/train/v{v}")
    base = env.root / ".ck" / "kernels" / "alice__train"
    assert sorted(p.name for p in base.iterdir()) == ["v2", "v3"]
    assert len(kernels.history(env.ctx, "alice/train")["versions"]) == 3  # history keeps every row


def test_fetch_refuses_a_run_that_has_not_ended(env):
    env.fake.add_run("alice/train", 1, "running")
    with pytest.raises(UsageError) as e:
        kernels.fetch(env.ctx, "alice/train/v1")
    assert e.value.id == "notebook.not_finished"


def test_kernels_never_cancel_delete_or_push():
    text = (kernels.__file__ and open(kernels.__file__, encoding="utf-8").read()).lower()
    for word in ("kernels_push", "cancel_kernel", "delete_kernel", "kernel_push", "cancel_session"):
        assert word not in text


def test_cli_kernels_track_and_list(env, capsys):
    env.fake.add_run("alice/train", 2, "running")
    assert main(["--dir", str(env.root), "kernels", "track", "alice/train"], adapter=env.fake) == 0
    assert "Tracking alice/train v2" in capsys.readouterr().out
    assert main(["--dir", str(env.root), "--json", "kernels"], adapter=env.fake) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["kernels"][0]["status"] == "running" and d["alerts"][0]["type"] == "kernel.running"
    assert main(["--dir", str(env.root), "kernels", "fetch"], adapter=env.fake) == 2


def test_scan_reads_plain_text_and_json_lines_and_masks_many_kinds():
    text, runtime = scan.decode_log('{"stream_name":"stdout","time":5.5,"data":"a\\n"}\n,{"time":9,"data":"b\\n"}')
    assert (text, runtime) == ("a\nb\n", 9.0)
    assert scan.decode_log("just text")[0] == "just text"
    keys = [
        "KGAT_" + "a" * 24,
        "sk-ant-" + "b" * 30,
        "ghp_" + "c" * 36,
        "AKIA" + "D" * 16,
        "https://discord.com/api/webhooks/1/abc",
    ]
    red = scan.redact(" ".join(keys))
    assert all(k not in red for k in keys)
    assert [e["kind"] for e in scan.find_errors("ok\nKilled\nValueError: bad\n")] == ["killed", "exception"]


def test_env_style_keys_are_masked_and_raise_a_secret_alert(env):
    """Review B2: KAGGLE_KEY=<32 hex> from `!env` or print(os.environ) used to leak unmasked."""
    hexkey = "0123456789abcdef0123456789abcdef"
    lines = [
        f"KAGGLE_KEY={hexkey}",
        f"export KAGGLE_KEY='{hexkey}'",
        f"WANDB_API_KEY={hexkey}01234567",
        f"environ({{'KAGGLE_KEY': '{hexkey}', 'OPENAI_API_KEY': 'abcdefghijklmnopqrstu'}})",
    ]
    for line in lines:
        red = scan.redact(line)
        assert hexkey not in red and "abcdefghijklmnopqrstu" not in red, red
        assert scan.find_secrets(line), line
    assert scan.redact(lines[0]).startswith("KAGGLE_KEY=")  # the name stays, the value is masked
    for harmless in ("TOKENIZER_PATH=/kaggle/input/tok", "eos_token_id: 151645", "max_tokens=4096", "pad_token: <|x|>"):
        assert scan.redact(harmless) == harmless and scan.find_secrets(harmless) == []
    assert len(scan.find_secrets(f'{{"key": "{hexkey}"}}')) == 1  # one value, one finding
    run = env.fake.add_run("alice/train", 1, "running")
    kernels.track(env.ctx, "alice/train/v1")
    kernels.check(env.ctx)
    run.status, run.log = "complete", log("start", *lines)
    alerts = kernels.check(env.ctx)["alerts"]
    assert "kernel.secret" in [a["type"] for a in alerts] and hexkey not in json.dumps(alerts)
    saved = (env.root / ".ck" / "kernels" / "alice__train" / "v1" / "log.txt").read_text(encoding="utf-8")
    assert hexkey not in saved


def test_log_scanner_leaves_normal_names_and_paths_unmasked():
    lines = [
        "tokenizer.pad_token = tokenizer.eos_token",
        "key: /kaggle/input/example-comp/train.csv",
        "model.key = tokenizer.some_long_token_name",
        "key: data/train/tokenizer_config.json",
    ]
    for line in lines:
        assert scan.redact(line) == line
        assert scan.find_secrets(line) == []


def test_bearer_headers_are_masked_and_reported():
    token = "example.header-Token_123456789"
    text = f"authorization: Bearer {token}"
    result = scan.scan(text)
    assert result["text"] == f"authorization: Bearer {scan.mask(token)}"
    assert result["secrets"] == [{"line": 1, "kind": "bearer", "masked": scan.mask(token)}]
    assert token not in json.dumps(result)
    boundary = "Abc123def456"
    assert scan.find_secrets(f"Authorization: Bearer {boundary}") == [
        {"line": 1, "kind": "bearer", "masked": scan.mask(boundary)}
    ]
    assert boundary not in scan.redact(f"Authorization: Bearer {boundary}")
    assert scan.redact("Authorization: Basic example") == "Authorization: Basic example"
    assert len(scan.find_secrets(f"Authorization: Bearer {HF}")) == 1
    mixed = f"{HF}\nKAGGLE_KEY=\n{token}"
    assert scan.find_secrets(mixed, limit=1) == [{"line": 1, "kind": "huggingface", "masked": scan.mask(HF)}]
    assert scan.find_secrets(mixed, limit=0) == []
    assert token not in json.dumps(scan.find_errors(f"ValueError: {text}"))


def test_short_bearer_placeholders_do_not_raise_secret_alerts(env):
    lines = ["Authorization: Bearer token", "Authorization: Bearer xxx", "Authorization: Bearer Abc123def45"]
    for line in lines:
        assert scan.redact(line) == line
        assert scan.find_secrets(line) == []
    run = env.fake.add_run("alice/train", 1, "running")
    kernels.track(env.ctx, "alice/train/v1")
    kernels.check(env.ctx)
    run.status, run.log = "complete", log(*lines)
    assert [a["type"] for a in kernels.check(env.ctx)["alerts"]] == ["kernel.complete"]


def test_multiline_key_is_reported_and_masked_in_saved_outputs(env):
    key = "0123456789abcdef0123456789abcdef"
    text = '{\n  "KAGGLE_KEY":\n    "' + key + '"\n}'
    result = scan.scan(text)
    assert result["secrets"] == [{"line": 3, "kind": "env_secret", "masked": scan.mask(key)}]
    assert key not in json.dumps(result)  # includes the separate tail used in alerts
    run = env.fake.add_run("alice/train", 1, "complete", log=log("ok"))
    run.files = {"settings.json": text.encode()}
    out = kernels.fetch(env.ctx, "alice/train/v1")
    saved = env.root / ".ck/kernels/alice__train/v1/settings.json"
    assert key not in saved.read_text(encoding="utf-8")
    alert = next(a for a in out["alerts"] if a["type"] == "kernel.secret")
    assert "settings.json" in alert["text"]
    assert key not in json.dumps(out)


def test_csv_text_outputs_are_also_scanned(env):
    token = "example.header-Token_123456789"
    run = env.fake.add_run("alice/train", 1, "complete", log=log("ok"))
    run.files = {
        "preds.csv": f'id,note\n1,"Authorization: Bearer {token}"\n'.encode(),
        "clean.csv": b"id,label\n1,0\n",
    }
    out = kernels.fetch(env.ctx, "alice/train/v1")
    folder = env.root / ".ck/kernels/alice__train/v1"
    assert token not in (folder / "preds.csv").read_text(encoding="utf-8")
    assert (folder / "clean.csv").read_bytes() == b"id,label\n1,0\n"
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["secrets"] == [{"line": 2, "kind": "bearer", "masked": scan.mask(token), "file": "preds.csv"}]
    assert any(a["type"] == "kernel.secret" for a in out["alerts"])
    assert token not in json.dumps(out)


def test_output_names_that_would_leave_the_run_folder_are_skipped(env):
    """Review B3: on Windows, D:/x.csv or C:x passed the POSIX-only check and joinpath reset the drive."""
    bad = [
        "D:/abs/escape.csv",
        "C:x.csv",
        "C:\\x\\y.csv",
        "\\\\server\\share\\a.csv",
        "//server/share/a.csv",
        "..\\up.csv",
        "a/../../up.csv",
        "/etc/x.csv",
        "ok.csv:stream.csv",
        "CON.csv",
        "nul",
        "sub/aux.txt",
        "trail.csv.",
        "ctrl\x01.csv",
    ]
    for name in bad:
        assert kernels._safe_name(name) is None, name
    assert str(kernels._safe_name("sub\\dir/./ok.csv")) == "sub/dir/ok.csv"
    run = env.fake.add_run("alice/train", 1, "complete", log=log("ok"))
    run.files = {name: b"x" for name in bad} | {"good.csv": b"id\n1\n"}
    kernels.fetch(env.ctx, "alice/train/v1")
    urls = [u.rsplit("/", 1)[1] for u in env.fake.downloaded]
    assert urls == ["good.csv"]
    manifest = json.loads((env.root / ".ck/kernels/alice__train/v1/manifest.json").read_text(encoding="utf-8"))
    assert {s["name"] for s in manifest["skipped"] if s["why"] == "unsafe path"} >= {"D:/abs/escape.csv", "C:x.csv"}


def test_text_outputs_are_masked_too(env):
    """Review S5: a train.log written to /kaggle/working carried the same tokens as the run's log."""
    hexkey = "0123456789abcdef0123456789abcdef"
    run = env.fake.add_run("alice/train", 1, "complete", log=log("ok"))
    run.files = {"train.log": f"step 1\nKAGGLE_KEY={hexkey}\n".encode(), "preds.csv": b"id\n1\n"}
    out = kernels.fetch(env.ctx, "alice/train/v1")
    saved = (env.root / ".ck/kernels/alice__train/v1/train.log").read_text(encoding="utf-8")
    assert hexkey not in saved and "KAGGLE_KEY=01234...ef" in saved
    secret = next(a for a in out["alerts"] if a["type"] == "kernel.secret")
    assert "train.log" in secret["text"] and hexkey not in json.dumps(out)


def test_session_counts_use_the_machine_type_and_forget_untracked_runs(env):
    """Review S2: track .../vN stored no accelerator (counted as cpu), and untracked runs stayed busy forever."""
    run = env.fake.add_run("alice/train", 1, "queued", accelerator="gpu")
    kernels.track(env.ctx, "alice/train/v1")
    kernels.check(env.ctx)
    assert kernels.active_sessions(env.ctx) == {"gpu": 1}
    kernels.untrack(env.ctx, "alice/train")
    run.status = "complete"
    assert kernels.active_sessions(env.ctx) == {}
    other = env.fake.add_run("alice/other", 1, "queued")
    kernels.track(env.ctx, "alice/other/v1")
    other.status = "new_status_kaggle_added"
    kernels.check(env.ctx)
    row = kernels.history(env.ctx, "alice/other")["versions"][0]
    assert row["status"] == "unknown"  # checked again next time instead of being forgotten
