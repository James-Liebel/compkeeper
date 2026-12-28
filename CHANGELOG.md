# Changelog

All notable changes. Versions follow SemVer. Store changes always ship a migration.

## 0.2.1 (unreleased)

Fixes from a first-time user walkthrough.

- A competition you haven't joined (or whose rules you haven't accepted) now says that, with a link to the rules
  page, instead of "Kaggle rejected the request: 400 ... check the names and options you gave".
- MCP: when a tool fails, the result is now an MCP tool error (`isError: true`), with ck's JSON (`error.code`,
  `error.fix`) kept as the body. Clients that only look at `isError` used to see success. The server also sends short
  instructions when a client connects: start with `recap`, plan before `confirm=true`, don't edit `ck.toml`.
- A failed `ck init` no longer leaves a `.ck/` folder behind, and the competition name is lowercased like Kaggle's
  URLs (`ck init Titanic` works and links the right page).
- `ck log` can now filter the audit trail: `--by NAME` keeps only rows sent by that name, and `--since YYYY-MM-DD`
  keeps only rows from that UTC date on. Both work with `--json` and say when nothing matches.
- The leaderboard and the data file list are read page by page through kagglesdk, like submissions already were.
  The kaggle package's leaderboard call returned one page and printed "Next Page Token = ..." to stderr.
- README: one short quick start that says to join the competition and accept its rules first, `python -m compkeeper`
  for Windows PCs that block `ck.exe` (also as an MCP config), and the duplicate sections are gone.
- The MCP Registry entry has a title and a description that start with "Kaggle", and PyPI has more keywords, so
  searching for "kaggle" finds ck.

## 0.2.0 (2026-12-28)

ck now works with any Kaggle competition, and helps with the daily routine.

- `ck profile`: ck reads each competition's rules once (kind: file, notebook, simulation or no leaderboard; which
  way scores are better; final picks; sample file and file types; notebook output file and run-time limits;
  deadlines; late submissions) and shows where each value came from. A `[profile]` table in `ck.toml` corrects any
  of them. The facts are cached in `.ck/state.db` (migration 3) and read again weekly. Also an MCP tool.
- Any competition: the sample submission is found under any name or in a subfolder, across every page of the data
  file list, and no file is refused just because ck can't tell which sample applies. Wrong shapes are still
  refused where there is a sample. Zipped, gzipped and Parquet files are compared (Parquet with a small reader of
  its own, no new dependency).
- Score direction everywhere: leaderboard gaps, best so far, `ck watch`, `ck recap` and `ck picks` know when lower
  is better. When ck can't tell, it says so instead of guessing.
- Late submissions after the deadline are allowed while Kaggle still takes them, and labelled. A lifetime cap on
  submissions gets its own message.
- An empty leaderboard is not an error, and host benchmark rows (named like `sample_submission.csv`) are no longer
  ranked as teams.
- Submissions past the first 100 are read. Failed reruns and "Replaced by Private Rerun" are told apart from
  scores (`outcome` in `ck subs`). Simulation ratings are logged once per submission, not after every game.
- New: `ck watch` waits for pending submissions to score and reports each result once, with `--once` for cron and
  agents. Optional desktop notification and Discord/Slack webhook (`[watch]` in `ck.toml`; the address is never
  printed or stored). MCP `watch` checks once and never notifies.
- New: `ck recap` (and `--json`): slots, new results since the last recap, best so far, rank change and deadline
  countdown on one screen. Also an MCP tool.
- New: `ck picks`: suggests final picks: the best by the mean of repeat reads (spread shown) and a hedge that
  disagrees most among the near-best. Kaggle has no API for this, so it says what to click. Also an MCP tool.
- New guard, the notebook commit check: a notebook version is submitted only if it finished without an error and
  wrote the output file (`check_notebook = false` turns it off).
- Tests: 10 fixtures built from public competition metadata (file, code, simulation, no-leaderboard and API-scored
  competitions) run every read command.
- Docs: a short page on the Kaggle daily submission limit (`docs/kaggle-daily-submission-limit.md`), thanks to
  @sapeya-dev.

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
