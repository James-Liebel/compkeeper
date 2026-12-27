# Changelog

All notable changes. Versions follow SemVer. Store changes always ship a migration.

## Unreleased

- Docs: a short page on the Kaggle daily submission limit (`docs/kaggle-daily-submission-limit.md`).

## 0.1.1 (2026-12-28)

Fixes for problems a new user could hit on the first run.

- No Kaggle login: one clear `Fix:` line that lists every login method, and nothing extra on stdout (it used to
  break `--json`). 401 and 403 now give different messages. An old or mismatched kaggle package is reported as
  that instead of being retried as a network error.
- MCP: the server no longer stops answering on mcp 1.x after a Kaggle call without a login. A missing `ck.toml`
  returns ck's normal JSON error with a `--dir` fix instead of a bare tool error. `server.json` asks clients for
  `--dir`.
- Windows: team names a console can't show no longer crash it, `ck.toml` and the queue file saved with a BOM
  (Notepad) load fine, and a read-only folder gives a clear error. `tzdata` is now declared on Windows.
- Dependencies: `kaggle>=2.2.6,<3` and `mcp>=1.22,<3`, both tested at the lowest and newest versions. Python
  3.11 to 3.14. New `dev` extra (`pip install -e ".[dev]"`).
- Every MCP tool and parameter has a full description, and a test fails if one is missing.
- CI installs the built wheel in a clean environment on Windows, macOS and Linux and runs the quick start plus a
  real MCP session. Releases run the same check before publishing.
- Docs: ARCHITECTURE.md, every Kaggle login method in the README, a Glama listing section, CONTRIBUTING,
  CODE_OF_CONDUCT and a PR template.

## 0.1.0 (2026-12-27)

First release, on PyPI and in the MCP Registry as `io.github.James-Liebel/compkeeper`.


- `ck init`, `status`, `subs [--sync]`, `lb snap`, `lb history`, `submit`, `fill`, `check`, `log`, `export`, `demo`, `mcp`.
- Guarded submits: live limit re-check, `reserve`, idempotency keys, pre-submit file check, audit log, plan unless `--yes`.
- `--json` output (`"schema": "ck/1"`) and exit codes 0/1/2/3/4/5.
- MCP server (stdio) with `status`, `subs`, `lb_snap`, `lb_history`, `check_submission`, `fill_plan`, `submit`, `log`.
- SQLite store with numbered migrations.
- Safety rules: one idempotency key per submission content (shared by `submit` and `fill`), unknown outcomes stay
  pending until matched against Kaggle's list (`ck subs --sync`), a lock so only one ck submits at a time, files must
  be inside the project folder and match the sample file type, credential files are always refused.
- `daily` prefix in the fill queue; `ck check --refresh`; `ck submit --allow-outside` (people only).
- `mcp` is a normal dependency, so `pip install compkeeper` includes the MCP server.
