from pathlib import Path

from compkeeper.mcp_server import build_tools


def test_tools_exist_and_submit_is_two_step(env):
    tools = build_tools(env.root, env.fake)
    assert {"status", "subs", "lb_snap", "lb_history", "check_submission", "fill_plan", "submit", "log"} <= set(tools)
    plan = tools["submit"](message="m", file=env.csv())
    assert plan["ok"] and plan["result"] == "dry_run" and env.fake.sent == []
    sent = tools["submit"](message="m", file=env.csv(), confirm=True, by="agent-1")
    assert sent["result"] == "sent" and len(env.fake.sent) == 1
    assert tools["log"]()["events"][0]["by"] == "agent-1"


def test_mcp_cannot_submit_outside_the_project_or_credentials(env, tmp_path_factory):
    tools = build_tools(env.root, env.fake)
    outside = tmp_path_factory.mktemp("away") / "p.csv"
    outside.write_text("id,label\n1,0\n2,1\n3,0\n")
    for path in (str(outside), str(Path.home() / ".kaggle" / "kaggle.json")):
        out = tools["submit"](message="m", file=path, confirm=True)
        assert out["ok"] is False and env.fake.sent == []


def test_mcp_submit_accepts_output_file_and_validates_version(env):
    tools = build_tools(env.root, env.fake)
    out = tools["submit"](message="m", kernel="alice/nb", version=2, output_file="preds.csv", confirm=True)
    assert out["result"] == "sent" and env.fake.sent[0]["file"] == "preds.csv"
    assert tools["submit"](message="m2", kernel="alice/nb", version=0)["ok"] is False


def test_tool_errors_return_the_fix_instead_of_crashing(env):
    for _ in range(5):
        env.fake.seed_submission(env.clock["t"], "x")
    out = build_tools(env.root, env.fake)["submit"](message="m", file=env.csv(), confirm=True)
    assert out["ok"] is False and out["error"]["code"] == "limit" and out["error"]["fix"]


def test_mcp_cannot_submit_when_allow_submit_false(make_env):
    env = make_env(allow_submit=False)
    (env.root / "ck.toml").write_text(
        (env.root / "ck.toml").read_text().replace("allow_submit = true", "allow_submit = false")
    )
    out = build_tools(env.root, env.fake)["submit"](message="m", file=env.csv(), confirm=True)
    assert out["ok"] is False and "allow_submit" in out["error"]["fix"] and env.fake.sent == []


def test_mcp_submit_again_reruns_a_notebook_but_other_guards_still_apply(env):
    tools = build_tools(env.root, env.fake)
    args = {"message": "m", "kernel": "alice/nb", "version": 1, "confirm": True}
    assert tools["submit"](**args)["result"] == "sent"
    assert tools["submit"](**args)["result"] == "skipped"
    assert tools["submit"](**args, again=True)["result"] == "sent"
    for _ in range(5):
        env.fake.seed_submission(env.clock["t"], "x")
    assert tools["submit"](**args, again=True)["error"]["code"] == "limit"  # the limit still applies


def test_missing_ck_toml_returns_the_fix_instead_of_a_raw_tool_error(tmp_path):
    from compkeeper.adapter import FakeAdapter

    tools = build_tools(tmp_path, FakeAdapter())
    for name in ("status", "log", "fill_plan"):
        out = tools[name]()
        assert out["ok"] is False and out["error"]["code"] == "usage"
        assert "--dir" in out["error"]["fix"] and str(tmp_path) in out["error"]["fix"]


def test_broken_ck_toml_keeps_its_own_fix(tmp_path):
    from compkeeper.adapter import FakeAdapter

    (tmp_path / "ck.toml").write_text("competition = \n", encoding="utf-8")
    out = build_tools(tmp_path, FakeAdapter())["status"]()
    assert out["ok"] is False and "not valid TOML" in out["error"]["message"]


def _listed_tools():
    """The tools as an MCP client sees them, from the real server class (mcp 1.x or 2.x)."""
    import asyncio

    from compkeeper.mcp_server import build_server

    tools = asyncio.run(build_server(Path(".")).list_tools())
    return [t.model_dump(by_alias=True) for t in tools]


def test_every_tool_and_parameter_is_documented_for_agents():
    tools = _listed_tools()
    from compkeeper.mcp_server import CLI_COMMAND

    assert len(tools) == len(CLI_COMMAND)
    for t in tools:
        doc = t["description"] or ""
        assert len(doc) > 150 and "Example:" in doc and '"schema": "ck/1"' in doc, t["name"]
        assert t["annotations"]["title"] and t["annotations"]["destructiveHint"] is False
        for name, prop in t["inputSchema"].get("properties", {}).items():
            assert len(prop.get("description", "")) > 15, f"{t['name']}.{name} has no description"
    by_name = {t["name"]: t for t in tools}
    assert by_name["submit"]["annotations"]["readOnlyHint"] is False
    assert "confirm=true" in by_name["submit"]["description"] and "reserve" in by_name["submit"]["description"]
    read_only = ("status", "profile", "subs", "lb_history", "log", "picks")
    assert all(by_name[n]["annotations"]["readOnlyHint"] for n in read_only)
    assert not any(by_name[n]["annotations"]["idempotentHint"] for n in ("lb_snap", "watch", "recap"))


def test_every_mcp_tool_matches_a_cli_command():
    from compkeeper.adapter import FakeAdapter
    from compkeeper.cli import COMMANDS
    from compkeeper.mcp_server import CLI_COMMAND, HINTS

    tools = build_tools(Path("."), FakeAdapter())
    assert set(tools) == set(CLI_COMMAND) == set(HINTS)
    assert set(CLI_COMMAND.values()) <= set(COMMANDS) | {"doctor"}  # ck doctor runs without a ck.toml too


def test_mcp_watch_recap_and_picks_answer_like_the_cli(env):
    env.fake.metric = "AUC"
    tools = build_tools(env.root, env.fake)
    assert tools["watch"]()["first_check"]
    tools["submit"](message="first", file=env.csv(), confirm=True)
    sub = env.fake._subs[-1]
    assert tools["watch"]()["pending"] == 1
    sub.status, sub.public_score = "complete", 0.8
    events = tools["watch"]()["events"]
    assert events[0]["text"].startswith("Scored: 'first' public 0.8") and env.fake.sent == [env.fake.sent[0]]
    recap = tools["recap"](snap=False)
    assert recap["ok"] and recap["best"]["public_score"] == 0.8
    picks = tools["picks"]()
    assert picks["suggested"][0]["description"] == "first" and "Use for Final Score" in picks["how_to_select"]


def test_ck_errors_are_mcp_tool_errors_with_the_json_kept(tmp_path):
    import json

    from compkeeper.adapter import FakeAdapter
    from compkeeper.mcp_server import INSTRUCTIONS, _as_tool_result

    status = _as_tool_result(build_tools(tmp_path, FakeAdapter())["status"])
    result = status()
    dumped = result.model_dump(by_alias=True)
    assert dumped["isError"] is True and dumped["structuredContent"]["error"]["fix"]
    assert json.loads(dumped["content"][0]["text"])["error"]["code"] == "usage"
    assert "confirm=true" in INSTRUCTIONS and len(INSTRUCTIONS) < 800


def test_monitor_tool_answers_from_saved_state_without_calling_kaggle(env):
    tools = build_tools(env.root, env.fake)
    first = tools["monitor"]()
    assert first["ok"] and first["checked_now"] and first["allowed_now"]["submit"]["ok"]
    calls = len(env.fake.calls)
    again = tools["monitor"](since=first["cursor"])
    assert again["ok"] and not again["checked_now"] and len(env.fake.calls) == calls and again["alerts"] == []


def test_new_tools_match_the_cli_json(env, capsys):
    import json

    from compkeeper.adapter import Quota
    from compkeeper.cli import main

    env.fake.quota_value = Quota(3, 30, 0, 20, env.clock["t"])
    env.fake.add_run("alice/train", 2, "running")
    tools = build_tools(env.root, env.fake)
    mcp_kernels = tools["kernels"](track="alice/train")
    assert mcp_kernels["tracked_now"]["version"] == 2 and mcp_kernels["kernels"][0]["status"] == "running"
    for tool, argv in (("quota", ["quota"]), ("monitor", ["watch", "--state"])):
        assert main(["--dir", str(env.root), "--json", *argv], adapter=env.fake) == 0
        cli = json.loads(capsys.readouterr().out)
        mcp = tools[tool]()
        drop = {"command", "age_s", "checked_now", "fresh"}
        # The CLI and the MCP call read the wall clock a moment apart, so a countdown can differ by a second.
        assert abs((_find(cli, "seconds_to_refresh") or 0) - (_find(mcp, "seconds_to_refresh") or 0)) <= 2
        assert _strip(cli, drop) == _strip(mcp, drop)
    assert tools["doctor"]()["checks"]


def test_mcp_dir_defaults_to_claude_project_dir(env, monkeypatch):
    from compkeeper import cli, mcp_server

    seen = {}
    monkeypatch.setattr(mcp_server, "serve", lambda root, adapter=None: seen.setdefault("root", root))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(env.root))
    assert cli.main(["mcp"]) == 0 and seen["root"] == env.root
    seen.clear()
    assert cli.main(["--dir", "elsewhere", "mcp"]) == 0 and seen["root"].name == "elsewhere"


def _strip(d, drop):
    """d without the keys in drop or any seconds_to_refresh, at any depth."""
    if isinstance(d, dict):
        return {k: _strip(v, drop) for k, v in d.items() if k not in drop and k != "seconds_to_refresh"}
    if isinstance(d, list):
        return [_strip(v, drop) for v in d]
    return d


def _find(d, key):
    """The first value of key at any depth, or None."""
    if isinstance(d, dict):
        if key in d:
            return d[key]
        for v in d.values():
            r = _find(v, key)
            if r is not None:
                return r
    if isinstance(d, list):
        for v in d:
            r = _find(v, key)
            if r is not None:
                return r
    return None
