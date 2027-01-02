# Changelog

All notable changes. Versions follow SemVer. Store changes always ship a migration.

## Unreleased

- `ck preflight [FOLDER]` checks a notebook folder before you push it. Kaggle runs a notebook even when
  `kernel-metadata.json` leaves out a dataset, model, competition or notebook the code reads; the run then crashes when
  it gets there or carries on without it. ck reads the code (`.py`, or the code cells of a `.ipynb`, and the local
  modules it imports), finds every `/kaggle/input/...` path it can work out (literals, `os.path.join`, `Path / "x"`,
  f-strings, names assigned once), and maps each source to its mount folder, in the current layout
  (`/kaggle/input/datasets/<owner>/<slug>`, `/kaggle/input/models/<owner>/<model>/<framework>/<variation>/<version>`,
  ...) and the older short one. It reports missing inputs, attached sources nothing reads, `pip install` or Hugging
  Face downloads with internet off, CUDA or TPU code on the wrong accelerator, and `kernel-metadata.json` fields the
  kaggle CLI would refuse. Paths it can't work out are listed as not checked. `--remote` also asks Kaggle (read-only)
  that each source exists, that you can read it, and that each file the code reads is in the attached version.
  Exit code 2 when an input is missing (`--strict`: warnings too), so it can gate a push in a script or CI. No
  `ck.toml` needed. MCP: `check_notebook_inputs`.
- Docs: a help page for notebooks that can't find a file in `/kaggle/input`.

## 0.5.0 (2027-01-01)

New filters for long histories; nothing changes unless you use the new flags.

- `ck subs --status pending,failed` filters submissions before sorting and applying the row limit.
- `ck export --since YYYY-MM-DD` filters CSV and JSON history from midnight UTC, including that day.
- `ck subs --sort score` shows the best public scores first, including in lower-is-better competitions.
- `ck kernels --status queued,running` filters notebook runs by one or more statuses in text and JSON.
- Docs: a help page for notebooks that run out of memory. A new test keeps the README Commands table in step with the CLI.

## 0.4.1 (2026-12-31)

- `ck subs` accepts `--since YYYY-MM-DD` to show only submissions from that UTC date on; it works with `--json` too.
- After your first successful `ck init`, ck prints one line asking for a GitHub star. It shows once ever, only in a terminal,
  never with `--json`, in CI or in the MCP server, and `CK_NO_TIPS=1` turns it off. The README also has a short star line at the top.
- `ck kernels` masks Bearer authorization tokens of 12 or more characters, reports secrets assigned across line breaks,
  and scans fetched CSV text outputs within the existing size limit. The secret-alert help page lists the scanned file extensions.

## 0.4.0 (2026-12-28)

Check this if an agent prompt names ck's MCP tools: they have new names (first item).

- MCP tool names changed; set `CK_MCP_LEGACY_NAMES=1` for the old ones. Every tool is now snake_case verb_noun
  with no short forms: `status` is `get_submission_budget`, `subs` is `list_submissions`, `lb_snap` is
  `save_leaderboard_snapshot`, `watch` is `fetch_submission_results`, `monitor` is `get_monitor_state`, `submit` is
  `submit_predictions` and so on (the full table is in the README). Each description now says when to use the tool
  instead of its neighbours, and `submit_predictions` is marked destructive for MCP clients because a sent
  submission uses a daily slot. The guards are the same.
- `ck log` can now filter the audit trail: `--by NAME` keeps only rows sent by that name, and `--since YYYY-MM-DD`
  keeps only rows from that UTC date on. Both work with `--json` and say when nothing matches. (#31, thanks
  @SaltGardenia)
- With `reserve` equal to the daily limit, `ck status` and the blocked `ck submit` plan now say plainly that the
  reserve covers every slot and to lower it, instead of telling you to wait for a reset that won't help. (#29,
  thanks @SaltGardenia)
- `ck init --demo` now also writes `preds_example.csv`, a file that matches the practice competition's sample, so
  `ck check` and the `ck submit` plan can be tried right away. On Windows it no longer crashes when nothing is typed
  at the AGENTS.md question (an agent's shell, or input from NUL); it answers no. The demo banner on a submit plan
  no longer says something "went" anywhere.
- The licence files said "Copyright 2018 Kaggle Inc" in the appendix, copied by mistake from the template. They
  now say "Copyright 2026 James Liebel". compkeeper is independent and not made by Kaggle (see NOTICE).
- Docs: the README opens with a short recording of `ck demo` (made by `scripts/demo_gif.py` from the real output),
  and `docs/lower-is-better.md` shows a `ck.toml` for a lower-is-better metric (#32, thanks @SaltGardenia).
- Plugins: the skill-only plugin (`compkeeper-skill`) no longer mentions `ck mcp` or the MCP tools, since it
  declares no server; the full plugin and the skills.sh copy keep them. The skill asks the person to install `ck`
  instead of offering to, its description is a plain one-line string, and its README has example prompts, a
  no-account way to try it, what it runs, sends and stores, and troubleshooting.
- Tests: the daily UTC reset is covered across display time zones (#28, thanks @YousufJumani), and a flaky clock
  comparison in the MCP quota test is fixed.

## 0.3.0 (2026-12-28)

ck now watches everything around your submissions too: notebook runs, GPU/TPU quota and deadlines, on a timer if you
want, with one saved state that agents read without calling Kaggle.

- `ck kernels`: track notebook versions (`ck kernels track owner/notebook`), and with `[kernels] discover = true` in
  one folder, your runs from the last day. See queued, running and ended, how long each waited or ran, and
  `ck kernels history` for every version ck has seen. When a run ends ck fetches its log and the outputs you choose
  (`[kernels] fetch`, up to `fetch_max_mb`) into `.ck/kernels/<owner>__<notebook>/v<N>/`, keeps the newest
  `keep_versions`, scans the log for errors, and masks tokens and keys (the list is in SAFETY.md) in the log and in
  text outputs. It never cancels, deletes or pushes a notebook.
- `ck quota`: GPU and TPU hours used, held by running sessions, left, your reserve and what's usable, the weekly
  reset in UTC and your zone, this week's hours per notebook and whether you run out before the reset.
- `ck watch` is now the monitor: submissions, notebook runs, quota (every 30 minutes) and deadlines (48, 24 and 3
  hours before, with a final picks reminder) in one check. Each alert is logged once. `--forever`, `--only`, and one
  watcher per folder. `[watch] notify` picks which alerts reach the desktop or webhook, and `quiet_hours` holds them
  for one message later (in your computer's own time). Alerts reach the notifier even when `ck kernels` or an agent's
  `monitor` call saw them first. `ck watch --state` prints the saved state, alerts after a cursor and `allowed_now`.
- `ck service install|uninstall|status`: `ck watch --once` on a timer with Windows Task Scheduler (no window),
  macOS launchd or a Linux systemd user timer (or the crontab line to add). User scope only, plan unless `--yes`,
  never touches a file or task it didn't make. Closes #6.
- MCP: `monitor` (saved state, alerts since a cursor, `allowed_now` for submits and GPU/TPU runs; no Kaggle call while
  fresh), `quota`, `kernels` and `doctor` tools. `ck mcp` without `--dir` uses `CLAUDE_PROJECT_DIR`, so Claude Code
  starts it in the right folder.
- `ck doctor`: install, PATH, user.toml, the clock and when Kaggle's day starts in your zone, ck.toml, login, joined
  and rules accepted, account settings ck can't read, the state folder and the timer, each with its fix.
  `ck doctor --save` writes user.toml once.
- user.toml: settings about you, shared by every competition folder (notifications, quiet hours, quota reserves, what
  to fetch, account limits Kaggle doesn't report). ck.toml can override it, a flag overrides both, and for quota
  reserves and your own daily cap (`daily_submissions`) the strictest value wins. `ck config` shows every value and
  where it came from. Also `--tz`, `CK_JSON=1`, `CK_STATE_DIR` and `CK_OFFLINE=1`.
- Errors have a stable `id` next to `code` (`limit.daily`, `auth.not_joined`, `api.rate_limited`,
  `notebook.not_finished`, ...), plus `retry_after_s` or `settle_with` where they help. The list is in
  docs/errors/README.md.
- `ck init --demo` makes a practice folder on invented data that every command and the MCP server answer without
  joining or logging in. `ck init --agents` (or yes at the prompt) adds a short AGENTS.md note so agents in the folder
  submit through ck; an existing AGENTS.md is only added to with `--yes`.
- Claude Code plugins in the repo's own marketplace: `compkeeper` (skill + MCP server) and `compkeeper-skill` (skill
  only). The skill now triggers on Kaggle work, not only on "compkeeper".
- Docs: one page per Kaggle error or question in docs/errors, docs/agents.md, and `ck service` in
  docs/scheduling.md.
- Store migration 4: kernels, monitor state and held quota hours. A 0.2 database upgrades on first run.

## 0.2.1 (2026-12-28)

Fixes from a first-time user walkthrough.

- A competition you haven't joined (or whose rules you haven't accepted) now says that, with a link to the rules
  page, instead of "Kaggle rejected the request: 400 ... check the names and options you gave".
- MCP: when a tool fails, the result is now an MCP tool error (`isError: true`), with ck's JSON (`error.code`,
  `error.fix`) kept as the body. Clients that only look at `isError` used to see success. The server also sends short
  instructions when a client connects: start with `recap`, plan before `confirm=true`, don't edit `ck.toml`.
- A failed `ck init` no longer leaves a `.ck/` folder behind, and the competition name is lowercased like Kaggle's
  URLs (`ck init Titanic` works and links the right page).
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
