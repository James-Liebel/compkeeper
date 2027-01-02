from pathlib import Path

from compkeeper.mcp_server import build_tools


def test_tools_exist_and_submit_is_two_step(env):
    tools = build_tools(env.root, env.fake)
    assert {
        "get_submission_budget",
        "list_submissions",
        "save_leaderboard_snapshot",
        "get_leaderboard_history",
        "check_submission_file",
        "preview_fill_queue",
        "submit_predictions",
        "list_submit_attempts",
    } <= set(tools)
    plan = tools["submit_predictions"](message="m", file=env.csv())
    assert plan["ok"] and plan["result"] == "dry_run" and env.fake.sent == []
    sent = tools["submit_predictions"](message="m", file=env.csv(), confirm=True, by="agent-1")
    assert sent["result"] == "sent" and len(env.fake.sent) == 1
    assert tools["list_submit_attempts"]()["events"][0]["by"] == "agent-1"


def test_mcp_cannot_submit_outside_the_project_or_credentials(env, tmp_path_factory):
    tools = build_tools(env.root, env.fake)
    outside = tmp_path_factory.mktemp("away") / "p.csv"
    outside.write_text("id,label\n1,0\n2,1\n3,0\n")
    for path in (str(outside), str(Path.home() / ".kaggle" / "kaggle.json")):
        out = tools["submit_predictions"](message="m", file=path, confirm=True)
        assert out["ok"] is False and env.fake.sent == []


def test_mcp_submit_accepts_output_file_and_validates_version(env):
    tools = build_tools(env.root, env.fake)
    out = tools["submit_predictions"](message="m", kernel="alice/nb", version=2, output_file="preds.csv", confirm=True)
    assert out["result"] == "sent" and env.fake.sent[0]["file"] == "preds.csv"
    assert tools["submit_predictions"](message="m2", kernel="alice/nb", version=0)["ok"] is False


def test_tool_errors_return_the_fix_instead_of_crashing(env):
    for _ in range(5):
        env.fake.seed_submission(env.clock["t"], "x")
    out = build_tools(env.root, env.fake)["submit_predictions"](message="m", file=env.csv(), confirm=True)
    assert out["ok"] is False and out["error"]["code"] == "limit" and out["error"]["fix"]


def test_mcp_cannot_submit_when_allow_submit_false(make_env):
    env = make_env(allow_submit=False)
    (env.root / "ck.toml").write_text(
        (env.root / "ck.toml").read_text().replace("allow_submit = true", "allow_submit = false")
    )
    out = build_tools(env.root, env.fake)["submit_predictions"](message="m", file=env.csv(), confirm=True)
    assert out["ok"] is False and "allow_submit" in out["error"]["fix"] and env.fake.sent == []


def test_mcp_submit_again_reruns_a_notebook_but_other_guards_still_apply(env):
    tools = build_tools(env.root, env.fake)
    args = {"message": "m", "kernel": "alice/nb", "version": 1, "confirm": True}
    assert tools["submit_predictions"](**args)["result"] == "sent"
    assert tools["submit_predictions"](**args)["result"] == "skipped"
    assert tools["submit_predictions"](**args, again=True)["result"] == "sent"
    for _ in range(5):
        env.fake.seed_submission(env.clock["t"], "x")
    assert tools["submit_predictions"](**args, again=True)["error"]["code"] == "limit"  # the limit still applies


def test_missing_ck_toml_returns_the_fix_instead_of_a_raw_tool_error(tmp_path):
    from compkeeper.adapter import FakeAdapter

    tools = build_tools(tmp_path, FakeAdapter())
    for name in ("get_submission_budget", "list_submit_attempts", "preview_fill_queue"):
        out = tools[name]()
        assert out["ok"] is False and out["error"]["code"] == "usage"
        assert "--dir" in out["error"]["fix"] and str(tmp_path) in out["error"]["fix"]


def test_broken_ck_toml_keeps_its_own_fix(tmp_path):
    from compkeeper.adapter import FakeAdapter

    (tmp_path / "ck.toml").write_text("competition = \n", encoding="utf-8")
    out = build_tools(tmp_path, FakeAdapter())["get_submission_budget"]()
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
        assert t["annotations"]["title"]
        assert t["annotations"]["destructiveHint"] is (t["name"] == "submit_predictions"), t["name"]
        for name, prop in t["inputSchema"].get("properties", {}).items():
            assert len(prop.get("description", "")) > 15, f"{t['name']}.{name} has no description"
    by_name = {t["name"]: t for t in tools}
    assert by_name["submit_predictions"]["annotations"]["readOnlyHint"] is False
    assert (
        "confirm=true" in by_name["submit_predictions"]["description"]
        and "reserve" in by_name["submit_predictions"]["description"]
    )
    read_only = (
        "get_submission_budget",
        "get_competition_profile",
        "list_submissions",
        "get_leaderboard_history",
        "list_submit_attempts",
        "suggest_final_picks",
    )
    assert all(by_name[n]["annotations"]["readOnlyHint"] for n in read_only)
    assert not any(
        by_name[n]["annotations"]["idempotentHint"]
        for n in ("save_leaderboard_snapshot", "fetch_submission_results", "get_daily_recap")
    )


def test_every_mcp_tool_matches_a_cli_command():
    from compkeeper.adapter import FakeAdapter
    from compkeeper.cli import COMMANDS
    from compkeeper.mcp_server import CLI_COMMAND, HINTS

    tools = build_tools(Path("."), FakeAdapter())
    assert set(tools) == set(CLI_COMMAND) == set(HINTS)
    assert set(CLI_COMMAND.values()) <= set(COMMANDS) | {"doctor", "preflight"}  # these two run without a ck.toml


def test_mcp_watch_recap_and_picks_answer_like_the_cli(env):
    env.fake.metric = "AUC"
    tools = build_tools(env.root, env.fake)
    assert tools["fetch_submission_results"]()["first_check"]
    tools["submit_predictions"](message="first", file=env.csv(), confirm=True)
    sub = env.fake._subs[-1]
    assert tools["fetch_submission_results"]()["pending"] == 1
    sub.status, sub.public_score = "complete", 0.8
    events = tools["fetch_submission_results"]()["events"]
    assert events[0]["text"].startswith("Scored: 'first' public 0.8") and env.fake.sent == [env.fake.sent[0]]
    recap = tools["get_daily_recap"](snap=False)
    assert recap["ok"] and recap["best"]["public_score"] == 0.8
    picks = tools["suggest_final_picks"]()
    assert picks["suggested"][0]["description"] == "first" and "Use for Final Score" in picks["how_to_select"]


def test_ck_errors_are_mcp_tool_errors_with_the_json_kept(tmp_path):
    import json

    from compkeeper.adapter import FakeAdapter
    from compkeeper.mcp_server import INSTRUCTIONS, _as_tool_result

    status = _as_tool_result(build_tools(tmp_path, FakeAdapter())["get_submission_budget"])
    result = status()
    dumped = result.model_dump(by_alias=True)
    assert dumped["isError"] is True and dumped["structuredContent"]["error"]["fix"]
    assert json.loads(dumped["content"][0]["text"])["error"]["code"] == "usage"
    assert "confirm=true" in INSTRUCTIONS and len(INSTRUCTIONS) < 800


def test_monitor_tool_answers_from_saved_state_without_calling_kaggle(env):
    tools = build_tools(env.root, env.fake)
    first = tools["get_monitor_state"]()
    assert first["ok"] and first["checked_now"] and first["allowed_now"]["submit"]["ok"]
    calls = len(env.fake.calls)
    again = tools["get_monitor_state"](since=first["cursor"])
    assert again["ok"] and not again["checked_now"] and len(env.fake.calls) == calls and again["alerts"] == []


def test_new_tools_match_the_cli_json(env, capsys):
    import json

    from compkeeper.adapter import Quota
    from compkeeper.cli import main

    env.fake.quota_value = Quota(3, 30, 0, 20, env.clock["t"])
    env.fake.add_run("alice/train", 2, "running")
    tools = build_tools(env.root, env.fake)
    mcp_kernels = tools["list_notebook_runs"](track="alice/train")
    assert mcp_kernels["tracked_now"]["version"] == 2 and mcp_kernels["kernels"][0]["status"] == "running"
    for tool, argv in (("get_accelerator_quota", ["quota"]), ("get_monitor_state", ["watch", "--state"])):
        assert main(["--dir", str(env.root), "--json", *argv], adapter=env.fake) == 0
        cli = json.loads(capsys.readouterr().out)
        mcp = tools[tool]()
        drop = {"command", "age_s", "checked_now", "fresh"}
        # The CLI and the MCP call read the wall clock a moment apart, so a countdown can differ by a second.
        assert abs((_find(cli, "seconds_to_refresh") or 0) - (_find(mcp, "seconds_to_refresh") or 0)) <= 2
        assert _strip(cli, drop) == _strip(mcp, drop)
    assert tools["check_setup"]()["checks"]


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


def test_tool_names_follow_one_scheme(monkeypatch):
    """snake_case verb_noun, no abbreviations, so agents (and Glama's naming score) see one pattern."""
    import re

    from compkeeper.mcp_server import CLI_COMMAND

    monkeypatch.delenv("CK_MCP_LEGACY_NAMES", raising=False)
    verbs = {"get", "list", "save", "check", "preview", "submit", "fetch", "suggest"}
    names = [t["name"] for t in _listed_tools()]
    assert sorted(names) == sorted(CLI_COMMAND)
    for name in names:
        assert re.fullmatch(r"[a-z]+(_[a-z]+)+", name) and len(name) <= 64, name
        assert name.split("_")[0] in verbs, name
        assert not {"lb", "subs", "snap", "sub", "kernels"} & set(name.split("_")), name


def test_legacy_names_are_listed_only_with_the_env_var(monkeypatch, env):
    from compkeeper.mcp_server import CLI_COMMAND, LEGACY_NAMES

    assert set(LEGACY_NAMES.values()) <= set(CLI_COMMAND)  # tools added after 0.3.0 have no old name
    monkeypatch.delenv("CK_MCP_LEGACY_NAMES", raising=False)
    assert not set(LEGACY_NAMES) & {t["name"] for t in _listed_tools()}
    monkeypatch.setenv("CK_MCP_LEGACY_NAMES", "0")
    assert not set(LEGACY_NAMES) & {t["name"] for t in _listed_tools()}
    monkeypatch.setenv("CK_MCP_LEGACY_NAMES", "1")
    listed = {t["name"]: t for t in _listed_tools()}
    assert set(listed) == set(CLI_COMMAND) | set(LEGACY_NAMES)
    for old, new in LEGACY_NAMES.items():
        assert listed[old]["description"].startswith(f"Old name for {new}")
        assert listed[old]["annotations"] == listed[new]["annotations"]


def test_a_legacy_name_runs_the_same_tool_with_the_same_guards(monkeypatch, env):
    import asyncio

    from compkeeper.mcp_server import build_server

    monkeypatch.setenv("CK_MCP_LEGACY_NAMES", "1")
    server = build_server(env.root, env.fake)
    asyncio.run(server.call_tool("submit", {"message": "m", "file": env.csv()}))
    assert env.fake.sent == []  # no confirm: plan only, as before
    asyncio.run(server.call_tool("submit", {"message": "m", "file": env.csv(), "confirm": True}))
    assert len(env.fake.sent) == 1
