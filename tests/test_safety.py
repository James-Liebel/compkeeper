"""Checks that back the promises in SAFETY.md."""

from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "compkeeper"


def test_only_the_adapter_imports_kaggle():
    for path in SRC.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        imports_kaggle = "import kaggle" in text or "from kaggle" in text
        assert imports_kaggle == (path.name == "adapter.py"), path.name


def test_ck_never_reads_credentials_while_running_every_command(env, monkeypatch, tmp_path, capsys):
    """Run the commands with the fake adapter while any open() of a Kaggle credentials path fails the test."""
    import builtins
    import io

    from compkeeper import core
    from compkeeper.adapter import Quota
    from compkeeper.mcp_server import build_tools

    forbidden = (str((Path.home() / ".kaggle").resolve()).lower(), "kaggle.json", "access_token")
    real_open = io.open

    def guarded_open(file, *args, **kwargs):
        name = str(file).lower() if not isinstance(file, int) else ""
        assert not any(bad in name for bad in forbidden), f"tried to open {file}"
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(io, "open", guarded_open)
    env.fake.quota_value = Quota(1, 30, 0, 20, env.clock["t"])
    env.fake.seed_submission(env.clock["t"], "x")
    env.fake.lb = [("You", 0.5), ("Other", 0.4)]
    ctx = env.ctx
    core.status(ctx)
    core.subs(ctx, sync=True)
    core.lb_snap(ctx)
    core.lb_history(ctx)
    core.check_file(ctx, env.csv())
    core.submit(ctx, env.csv(), "m", confirm=True)
    (env.root / "fill_queue.txt").write_text(f"{Path(env.csv('z.csv')).name} | z\n")
    core.fill(ctx, confirm=True)
    core.log(ctx)
    core.export(ctx, "csv", str(tmp_path / "out"))
    for tool in build_tools(env.root, env.fake).values():
        if tool.__name__ in (
            "get_submission_budget",
            "list_submissions",
            "save_leaderboard_snapshot",
            "get_leaderboard_history",
            "preview_fill_queue",
            "list_submit_attempts",
        ):
            tool()
    # asking ck to submit a credentials file is refused before the file is ever opened
    refused = core.check_file(ctx, str(Path.home() / ".kaggle" / "kaggle.json"))
    assert not refused["ok"]
    capsys.readouterr()


def test_ck_reads_only_its_own_environment_variables():
    """ck reads its own CK_* settings and the standard config-folder variables, nothing else (no secrets)."""
    import re

    allowed = {
        "CK_BY",
        "CK_USER_CONFIG",
        "CK_STATE_DIR",
        "CK_OFFLINE",
        "CK_JSON",
        "CK_NO_TIPS",
        "CI",
        "CK_MCP_LEGACY_NAMES",
        "APPDATA",
        "XDG_CONFIG_HOME",
        "CLAUDE_PROJECT_DIR",
    }
    for path in SRC.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        names = re.findall(r"(?:environ\.get|getenv|environ\[)\(?\s*[\"']([A-Z_]+)[\"']", text)
        assert set(names) <= allowed, f"{path.name} reads {set(names) - allowed}"
        assert text.count("os.environ") == len(re.findall(r"os\.environ(?:\.get\(|\[)", text)), path.name


def test_no_network_libraries_outside_the_adapter():
    for path in SRC.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if path.name == "adapter.py":  # two exceptions, checked below: the opt-in webhook and notebook outputs
            text = text.replace("    import urllib.request\n", "", 2)
        for lib in ("import requests", "import urllib", "import http", "import socket", "import httpx"):
            assert lib not in text, f"{path.name} uses {lib}"


def test_the_only_other_network_calls_are_the_webhook_and_notebook_outputs():
    """Besides the kaggle package, ck reaches the network in two places only: post_webhook (an https URL you put in
    a settings file) and _download (an https link from Kaggle's own output listing for your notebook)."""
    import inspect

    import pytest

    from compkeeper import adapter
    from compkeeper.errors import ApiError

    text = (SRC / "adapter.py").read_text(encoding="utf-8")
    assert text.count("urllib.request.urlopen") == 2
    assert "urlopen" in inspect.getsource(adapter.post_webhook) and "urlopen" in inspect.getsource(adapter._download)
    assert adapter.post_webhook("http://example.invalid/hook", "x") is False  # https only, refused before any call
    with pytest.raises(ApiError):
        adapter._download("http://example.invalid/file.csv", SRC / "never.csv", 10)
