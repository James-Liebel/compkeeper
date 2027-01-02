# AGENTS.md

compkeeper (`ck`) is a small Python CLI and library for running a Kaggle competition safely. Independent tool; works with Kaggle.

## For agents using ck
- Start with `ck profile --json` once per competition: kind, which way scores are better, final picks, sample file
  and output file. Every competition differs; if a value looks wrong, tell the person instead of editing `ck.toml`.
- Then `ck status --json` (or `ck recap --json`): slots left, the reset time, pending scores and quota in one object.
- Check a file first: `ck check preds.csv --json`.
- Plan, then send: `ck submit preds.csv -m "what this is" --by <your-name>` shows a plan; add `--yes` to send.
  Over MCP: call `submit_predictions` without `confirm`, read the plan, then call again with `confirm=true`.
- Every error has an `id` (like `limit.daily`), a `fix` field (or a `Fix:` line). Do the fix, then retry. Do not
  work around a refusal. Ids: [docs/errors/README.md](docs/errors/README.md).
- After a submit fails with exit code 5, run `ck subs --sync` before trying again: Kaggle may have accepted it.
- After a submit or a notebook push, `ck watch --state --json` (MCP `get_monitor_state`) says what changed and whether a
  submit or GPU run is OK now. It makes no Kaggle call while the saved state is fresh; pass `--since <cursor>`.
- Before `kaggle kernels push -p <folder>`: `ck preflight <folder> --json` (MCP `check_notebook_inputs`). Status
  `fail` means a `/kaggle/input` path the code reads isn't attached; fix it first, or the run goes without it.
- Notebook runs: `ck kernels track owner/notebook`, then `ck kernels --json`. Logs land in `.ck/kernels/`. ck never
  cancels or deletes a run. `ck quota --json` before a GPU or TPU push.
- Something not working: `ck doctor --json` lists each check with its fix.
- Code competitions: ck refuses a notebook version that hasn't finished or didn't write the output file. Follow the fix.
- Near the deadline, `ck picks --json` suggests final picks. Kaggle has no API to select them: pass `how_to_select`
  to the person.
- Files must be inside the project folder. Never try to submit anything from `~/.kaggle`; ck refuses it.
- Save history daily: `ck lb snap`; read it with `ck lb history --json`. Audit what was sent with `ck log --json`.
- Exit codes: 0 ok, 2 usage, 3 not logged in / not joined, 4 daily limit or reserve reached, 5 Kaggle error.
- Details: [skills/compkeeper/SKILL.md](skills/compkeeper/SKILL.md), [SAFETY.md](SAFETY.md).

## For agents changing this repo
- Setup and rules: [CONTRIBUTING.md](CONTRIBUTING.md). Run `pytest` and `ruff check .` before finishing.
- Only `src/compkeeper/adapter.py` imports `kaggle` or touches the network (plus the opt-in webhook and the
  notebook output download there).
  Commands are plain functions in `core.py`; `cli.py` and `mcp_server.py` stay thin and share one registry
  (`COMMANDS` in cli.py, `CLI_COMMAND` and `HINTS` in mcp_server.py).
- Competition differences live in `profile.py` (pure: facts in, profile out). Use `ctx.profile()` instead of
  hard-coding a direction, sample name or pick count.
- Tests use `FakeAdapter` and invented data. Never submit to Kaggle from tests or examples. Tests never install a
  real scheduler task (`service._run` is stubbed in conftest).
- The three SKILL.md copies (skills/, plugins/compkeeper/, plugins/compkeeper-skill/) must stay identical; edit
  skills/compkeeper/SKILL.md and copy it (tests/test_plugin.py checks).
