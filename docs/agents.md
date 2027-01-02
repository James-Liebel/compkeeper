# Using ck from an AI agent

This page is for people who run a Kaggle competition with Claude Code, Codex, Cursor or another agent, and for the
agents themselves.

## Set it up once

```
pip install compkeeper
kaggle auth login
ck init <competition> --agents     # writes ck.toml and a short AGENTS.md note
ck doctor                          # anything missing, with the fix for each
```

The AGENTS.md note tells any agent that opens the folder to submit through `ck` and never with raw
`kaggle competitions submit`. Claude Code, Codex, Cursor and Copilot read AGENTS.md. ck only creates the file, or
adds the note to an existing one if you pass `--yes`; it never rewrites what's there.

No competition joined yet? `ck init --demo` makes a practice folder on invented data that every command and the MCP
server answer without a Kaggle login.

## Claude Code

As a plugin (skill plus the MCP server, needs `uv`), from Claude Code:

```
/plugin marketplace add James-Liebel/compkeeper
/plugin install compkeeper@compkeeper
```

Or only the MCP server: `claude mcp add compkeeper -- ck mcp`. Without `--dir`, `ck mcp` uses the folder Claude Code
was opened in (`CLAUDE_PROJECT_DIR`). If `ck` is blocked on Windows, use `python -m compkeeper mcp`.

Other clients: see the MCP section of the [README](../README.md#use-with-claude-code-claude-desktop-codex-cursor-or-vs-code).

## What the agent should do

1. `get_daily_recap` at the start of a session, `get_competition_profile` once per competition. What the status numbers mean:
   [reading-ck-status.md](reading-ck-status.md).
2. `check_submission_file`, then `submit_predictions` without `confirm` to get the plan. `confirm=true` only after the person agrees.
3. After a submit or a notebook push, `get_monitor_state` every few minutes with `since=<cursor>`. While a `ck watch` or
   `ck service` keeps the state fresh, it makes no Kaggle call. `allowed_now` says whether a submit or a GPU run is
   OK right now, and why not.
4. `list_notebook_runs` with `track="owner/notebook"` after pushing a version; it says when the run ends and where the log is.
   If GPU or TPU sessions are busy, `add_to_push_queue` queues the notebook folder instead, and the person's
   `ck queue run --yes` pushes it when a slot frees. `list_push_queue` shows what waits and where outputs went.
5. `suggest_final_picks` near the deadline. Kaggle has no API to select final submissions, so the person clicks.

On any error, read `error.id` and do `error.fix`. The ids and the Kaggle messages behind them:
[docs/errors](errors/README.md).

## Keep the state fresh without an agent polling

```
ck service install --yes      # ck watch --once every 10 minutes, user scope, no window
ck service status
ck service uninstall --yes
```

Without `--yes` each one only shows the plan. Notifications (desktop or a Discord/Slack webhook), which alerts reach
you and quiet hours are set in user.toml (`ck config` shows where it is).
