---
name: compkeeper
description: "Kaggle competition helper: use it whenever you work on a Kaggle competition, and before you run `kaggle competitions submit`. It covers submissions left today and the daily limit (including after a 429), checking a file against the sample, code competition notebook submits, notebook runs on Kaggle (queued, failed, their logs), GPU or TPU quota, leaderboard history and choosing final submissions, through the `ck` (compkeeper) command or its MCP tools. Not made by Kaggle."
---

# compkeeper (`ck`)

Use `ck` instead of raw `kaggle competitions submit` in a Kaggle competition folder. It never goes over the daily
limit, never sends the same thing twice, checks the file first, keeps the person's reserve slots free and logs every
submit. Safety details: https://github.com/James-Liebel/compkeeper/blob/main/SAFETY.md

## Setup (once per competition)

If `ck` isn't installed, ask the person to install it with `pip install compkeeper` (it's on PyPI; source and safety notes are linked above).

```bash
kaggle auth login               # ck uses the official kaggle login
ck init <competition-name>      # name from the competition URL; join and accept the rules on Kaggle first
ck init --demo                  # or: a practice folder on invented data, no login needed
ck doctor                       # anything missing, with the fix for each
```

If `ck` isn't on PATH (Windows Application Control blocks it sometimes), use `python -m compkeeper` the same way.

## Workflow

0. `ck profile --json` once per competition: kind (file, notebook, simulation, no_leaderboard), `direction`
   (higher/lower/unknown), `picks`, `sample`, `file_types`, `output_file`, deadlines. Every competition differs. If
   a value looks wrong, tell the person (they fix it in `[profile]` in `ck.toml`).
1. `ck recap --json` at the start of a session: slots left, new results, best so far, rank change, deadlines.
2. `ck check preds.csv --json`: does the file match the sample submission? Fix problems before submitting.
3. `ck submit preds.csv -m "what this is" --by <your-name> --json` shows the plan (nothing is sent). Add `--yes`
   to send, only after the person agrees. Code competitions: `ck submit -k owner/notebook -v 3 -m "msg" --yes`.
4. After a submit or a notebook push: `ck watch --state --json` (MCP: `get_monitor_state`). It answers from saved state
   without calling Kaggle while fresh. Pass `--since <cursor>` from the last answer to get only new alerts.
   `allowed_now` says whether a submit or a GPU/TPU run is OK right now and why not.
5. Notebook runs: `ck kernels track owner/notebook` after you push a version, then `ck kernels --json`. When a run
   ends ck saves its log (secrets masked) and outputs under `.ck/kernels/`. ck never cancels or deletes a run.
6. `ck quota --json` before a GPU or TPU push: hours left after running sessions and the person's reserve.
   When sessions are busy, `ck queue add <notebook-folder> --json` queues the folder instead; the person's
   `ck queue run --yes` pushes it when a slot frees and fetches its outputs. `ck queue list --json` shows the queue.
7. `ck lb snap` daily, then `ck lb history --top 10 --json`: rank, score and gap over time.
8. Near the deadline, `ck picks --json`: suggested final picks and `how_to_select`. Kaggle has no API for choosing
   them, so pass the instructions to the person; never say the picks were made.

`ck log --json` shows who sent what. `ck fill` sends the person's queue file (people only; agents use submit).
Re-running the same notebook version is a new submission: use `--again` / `again=true`.

## MCP tools (`ck mcp`)

`get_monitor_state`, `get_daily_recap`, `get_submission_budget`, `get_competition_profile`, `list_submissions`,
`fetch_submission_results`, `list_notebook_runs`, `get_accelerator_quota`, `suggest_final_picks`,
`save_leaderboard_snapshot`, `get_leaderboard_history`, `check_submission_file`, `preview_fill_queue`,
`submit_predictions`, `list_submit_attempts`, `list_push_queue`, `add_to_push_queue`, `check_setup`. Call `submit_predictions` without `confirm` to get the
plan; call it again with `confirm=true` to send. Pass `by` with your agent name. In Claude Code, `ck mcp` without `--dir` uses the
project folder.

## Rules for agents

- Every JSON result has `"schema": "ck/1"` and `"ok"`. Errors have `error.id` (like `limit.daily`,
  `auth.not_joined`, `api.rate_limited`), `error.message` and `error.fix`. Do the fix; don't work around a refusal.
  Error list: https://github.com/James-Liebel/compkeeper/blob/main/docs/errors/README.md
- Exit codes: 0 ok, 1 unexpected bug or `ck doctor` found a failure, 2 usage, 3 not logged in / not joined,
  4 limit or reserve reached, 5 Kaggle error.
- Don't edit `ck.toml` or `user.toml` (reserve, allow_submit, quota reserves, [watch], [profile]). Those are the
  person's controls.
- Files must be inside the project folder and match the sample file type; Kaggle credential files are always
  refused.
- If `ck` says an earlier run was interrupted, run `ck subs --sync` first. Use `--again` only if the submission is
  really missing on Kaggle.
