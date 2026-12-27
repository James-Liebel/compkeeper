# Changelog

All notable changes. Versions follow SemVer. Store changes always ship a migration.

## Unreleased

- Docs: a short page on the Kaggle daily submission limit (`docs/kaggle-daily-submission-limit.md`).
- README: badges, a three-line start, real `ck demo` output, MCP setup for Claude Code, Claude Desktop, Cursor,
  VS Code and Codex, a comparison with the kaggle CLI, and a "What's coming" section.
- CONTRIBUTING: a guide for your first pull request.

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
