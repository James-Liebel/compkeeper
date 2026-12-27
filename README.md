<!-- mcp-name: io.github.James-Liebel/compkeeper -->
# compkeeper (`ck`)

[![PyPI](https://img.shields.io/pypi/v/compkeeper)](https://pypi.org/project/compkeeper/)
[![Python](https://img.shields.io/pypi/pyversions/compkeeper)](https://pypi.org/project/compkeeper/)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
[![CI](https://github.com/James-Liebel/compkeeper/actions/workflows/ci.yml/badge.svg)](https://github.com/James-Liebel/compkeeper/actions/workflows/ci.yml)
[![MCP Registry](https://img.shields.io/badge/MCP_Registry-io.github.James--Liebel%2Fcompkeeper-6f42c1)](https://registry.modelcontextprotocol.io/v0/servers?search=io.github.James-Liebel/compkeeper)
[![compkeeper on Glama](https://glama.ai/mcp/servers/James-Liebel/compkeeper/badges/score.svg)](https://glama.ai/mcp/servers/James-Liebel/compkeeper)

**Let your AI agent run your Kaggle competition without burning your submissions.**

compkeeper is a small open-source command-line tool, Python library and MCP server that works with Kaggle. It does
two main things.

1. Guarded submits for you and your agent (`ck submit`, `ck fill`, MCP). It can't go over the daily limit or the
   slots you reserve, it never sends the same thing twice, it checks your file first, only one ck can submit at a
   time, it logs every submit, and it only shows a plan until you say `--yes`.
2. The leaderboard history Kaggle doesn't keep (`ck lb snap`, `ck lb history`). Your rank and score over time, and
   the gap to #1 and #10.

It also covers the basics: `ck status` (slots left, reset time, pending scores, GPU/TPU quota), `ck subs`, `ck log`,
`ck export` and `ck demo`. Every command has `--json`. `ck mcp` runs an MCP server for Claude Code, Claude Desktop,
Codex, Cursor, VS Code and other agents.

## Try it in three lines

```bash
pip install compkeeper         # or skip installing: uvx compkeeper demo
ck demo                        # invented data, no Kaggle account used, nothing sent
ck init titanic                # then point it at a competition you joined
```

Here's the real output of `ck demo`:

```text
DEMO: invented competition 'example-comp'. No Kaggle account is used.

$ ck status
Competition: example-comp
Submissions today: 3 of 5 used (reserve 1)
Slots ck can use now: 1
Daily count resets at 00:00 UTC (2026-12-28 00:00 UTC), in 21h 00m
Scores still pending: 1
GPU quota left: 22.5h of 30.0h   TPU: 20.0h of 20.0h   (refreshes 2026-12-29 01:00 UTC)
Last leaderboard snapshot: 1h 00m ago

$ ck lb history --top 5
time (UTC)            rank  you       top 1     gap       top 5     gap
2026-12-24 02:00 UTC  11    0.71      0.9       0.19      0.82      0.11
2026-12-25 02:00 UTC  9     0.75      0.905     0.155     0.825     0.075
2026-12-26 02:00 UTC  8     0.79      0.91      0.12      0.83      0.04
2026-12-27 02:00 UTC  6     0.83      0.915     0.085     0.835     0.005
gap = top score minus your score; positive means the top is higher

$ ck submit -k alice/demo-notebook -v 1 -m demo     (no --yes: plan only)
notebook alice/demo-notebook v1  ->  example-comp
  message: demo
  slots today: 3 of 5 used, reserve 1, 0 left after this one
  note: Code competition: no file check.
DRY RUN: nothing was sent.
Add --yes (MCP: confirm=true) to send it.

$ ck fill     (no --yes: plan only)
ck fill: DRY RUN (nothing is sent without --yes). Slots usable now: 1 (3 of 5 used, reserve 1)
  line 1  would send notebook alice/demo-notebook v1 | sample baseline
1 would be sent. Run: ck fill --yes

Next: ck init <your-competition>
```

## Is it safe?

Read [SAFETY.md](SAFETY.md) for the plain-language version. In short:

- It only talks to Kaggle's official API, through the official `kaggle` package.
- It never reads, stores or sends your API token. The `kaggle` package handles login.
- No telemetry and no other network calls. (Tests check that only one file can reach the network, and that running
  every command never opens a Kaggle credentials file.)
- Guards are always on: the daily limit is re-checked live right before every submit, nothing is submitted twice, the
  file is checked against the competition's sample submission and must be inside your project folder, only one ck can
  submit at a time, and every submit is logged in `.ck/state.db`.
- You stay in control: `reserve = N` keeps N slots free for you; `allow_submit = false` makes ck read-only.
- It is small and readable: about 2,600 lines of Python, standard library plus the `kaggle` and `mcp` packages (`pip install compkeeper` includes the MCP server).
- Releases are built by GitHub Actions and published with PyPI Trusted Publishing and build provenance.

## Use with Claude Code, Claude Desktop, Codex, Cursor or VS Code

First set up the competition folder once:

```bash
pip install compkeeper
kaggle auth login
mkdir my-comp && cd my-comp && ck init titanic
```

The MCP server is `ck mcp --dir <folder>`. If you'd rather not install anything globally, `uvx compkeeper mcp --dir
<folder>` does the same thing (needs [uv](https://docs.astral.sh/uv/)). Replace `/path/to/my-comp` below with your
folder. On Windows, forward slashes work in JSON (`C:/Users/you/my-comp`).

Claude Code:

```bash
claude mcp add compkeeper -- uvx compkeeper mcp --dir /path/to/my-comp
# or, with pip install: claude mcp add compkeeper -- ck mcp --dir /path/to/my-comp
```

Claude Desktop (`claude_desktop_config.json`; on macOS it's in `~/Library/Application Support/Claude/`, on Windows in
`%APPDATA%\Claude\`):

```json
{
  "mcpServers": {
    "compkeeper": {
      "command": "uvx",
      "args": ["compkeeper", "mcp", "--dir", "/path/to/my-comp"]
    }
  }
}
```

Cursor (`.cursor/mcp.json` in your project, or `~/.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "compkeeper": {
      "command": "uvx",
      "args": ["compkeeper", "mcp", "--dir", "/path/to/my-comp"]
    }
  }
}
```

VS Code (`.vscode/mcp.json` in the competition folder):

```json
{
  "servers": {
    "compkeeper": {
      "type": "stdio",
      "command": "uvx",
      "args": ["compkeeper", "mcp", "--dir", "${workspaceFolder}"]
    }
  }
}
```

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.compkeeper]
command = "uvx"
args = ["compkeeper", "mcp", "--dir", "/path/to/my-comp"]
```

With `pip install compkeeper` instead of uv, use `"command": "ck"` and drop `"compkeeper"` from the args. Desktop
apps sometimes don't see your shell's PATH; if the server doesn't start, put the full path to `uvx` or `ck` in
`command` (`which uvx` on macOS/Linux, `where uvx` on Windows).

Always pass `--dir`. Desktop apps start the server in a folder of their own choosing, so without it ck can't find
your `ck.toml`. If you forget, the tools still answer, with an error that says to add `--dir`. The server runs as
you, so it uses the same Kaggle login as `ck` in your terminal; check that `ck status` works there first.

Tools: `status`, `subs`, `lb_snap`, `lb_history`, `check_submission`, `fill_plan`, `submit`, `log`. The `submit` tool
returns a plan unless the agent passes `confirm=true`; then it submits on its own, with the same guards as the CLI.
Agents can also use [skills/compkeeper/SKILL.md](skills/compkeeper/SKILL.md), [AGENTS.md](AGENTS.md) and
[llms.txt](llms.txt). To keep slots away from your agent, set `reserve = 2` in `ck.toml`; to stop all submitting,
set `allow_submit = false`.

## Try it on Glama

compkeeper is listed on [Glama](https://glama.ai/mcp/servers/James-Liebel/compkeeper). On that page you can look at
the tools ck gives an agent and their quality score, and try the server in your browser with the
[MCP Inspector](https://glama.ai/mcp/inspector) before you install anything.

## Why not just the kaggle CLI?

compkeeper doesn't replace the official `kaggle` package. It uses it for login and for every API call, and you should
keep using `kaggle` to download data and push notebooks. What ck adds is the part I wanted before letting an agent
submit for me: checks before anything is sent, and a record of what happened.

| | `kaggle competitions submit` | `ck submit` / MCP `submit` |
|---|---|---|
| Plan before sending | sends right away | shows a plan until `--yes` / `confirm=true` |
| Slots left | Kaggle refuses once you hit the limit, but nothing stops an agent using all of today's slots | re-checks the live count right before each send and never uses the `reserve` slots you keep for yourself |
| Same file sent twice | uses another slot | refused (keyed on the file's contents, or notebook + version) |
| Broken file | uses a slot, then fails scoring | checked first against the sample submission: file type, columns, row count |
| Two agents at once | both send | a lock lets only one ck submit at a time |
| Timeout while sending | you have to guess if it went through | kept pending and matched against your Kaggle submissions list |
| Who sent what | not recorded | `ck log`, with `--by` or the MCP client name |
| Leaderboard over time | today's board only | `ck lb snap` + `ck lb history`, kept in a local SQLite file |
| Agent interface | CLI text | `--json` on every command (`"schema": "ck/1"`), stable exit codes, MCP server, SKILL.md |

## 60-second quickstart

```bash
pip install compkeeper         # or: pipx install compkeeper, or run without installing: uvx compkeeper demo
kaggle auth login              # once; ck uses the official kaggle login
ck demo                        # try it on invented data first (no Kaggle account used)

mkdir my-comp && cd my-comp
ck init titanic                # the name from the competition URL; you must have joined it
ck status                      # slots left today, reset time, quota
ck lb snap                     # save a leaderboard snapshot (run it daily)
ck lb history --top 10         # your rank/score over time and the gap to #1 and #10

ck submit preds.csv -m "first try"          # shows a plan only
ck submit preds.csv -m "first try" --yes    # really sends it
```

Python 3.11 to 3.14 on Windows, macOS and Linux (3.11 because the `kaggle` package needs it). `python -m compkeeper`
works too if `ck` isn't on your PATH. Time zones: Kaggle's daily count resets at 00:00 UTC; ck stores UTC and can show
your own zone (`display_tz` in `ck.toml`).

### Logging in to Kaggle

ck never handles your token. The official `kaggle` package does the login, so any setup that works for
`kaggle competitions list` works for ck:

- `kaggle auth login` (easiest; opens the browser once), or
- an API token from [kaggle.com/settings/api](https://www.kaggle.com/settings/api), saved in `~/.kaggle/access_token`
  or set as `KAGGLE_API_TOKEN`, or
- an older `kaggle.json` (in `~/.kaggle/`, or the folder `KAGGLE_CONFIG_DIR` points to) or `KAGGLE_USERNAME` and
  `KAGGLE_KEY`.

If none of these is set up, ck stops with exit code 3 and a `Fix:` line listing them. If Kaggle answers 403, you
usually haven't joined the competition or accepted its rules yet: do that on the competition page.

## Commands

| Command | What it does | Changes anything on Kaggle? |
|---|---|---|
| `ck submit FILE -m MSG [--yes]` | one guarded submission (`-k owner/notebook -v N` for code competitions) | only with `--yes` |
| `ck fill [--yes]` | uses today's unused slots from your queue file | only with `--yes` |
| `ck lb snap` / `ck lb history [--top N]` | save / show leaderboard history | no |
| `ck status` | slots used and left, reset countdown, pending scores, GPU/TPU quota | no |
| `ck subs [--sync]` | your submissions and scores; `--sync` records new scores | no |
| `ck check FILE` | checks a file against the sample submission | no |
| `ck log` | who submitted what and when (audit trail) | no |
| `ck export [--format csv\|json]` | copy your saved history out | no |
| `ck init NAME` / `ck demo` / `ck mcp` | set up / try it / run the agent server | no |

Add `--json` to any command. JSON always has `"schema": "ck/1"` and `"ok"`. Exit codes: 0 ok, 1 unexpected bug,
2 bad usage, 3 not logged in or not joined, 4 daily limit reached, 5 Kaggle error. Every error prints a `Fix:` line
with what to do next. ck never asks questions, so it is safe in scripts and agents.

### The fill queue

`ck fill` reads `fill_queue.txt` in your project folder (set another name with `fill_queue` in `ck.toml`). One entry per
line:

```text
# a comment: only a line that STARTS with # is a comment
preds/baseline.csv | baseline
-k alice/my-notebook -v 3 | try 3
daily preds/latest.csv | refreshed every day
```

- `file | message` submits a file. `-k owner/notebook -v N | message` submits a notebook version (code competitions;
  add `-f output.csv` if the notebook writes a different file than `submission.csv`).
- ck remembers **what** was sent (the file's contents, or the notebook and version), not the file name. A normal line
  sends the same content at most once, ever. Put `daily ` in front to allow the same content again every UTC day.
  (`once ` is accepted too and means the same as a normal line.) The same content sent with `ck submit` counts as sent.
- Lines are used in order until the free slots run out. Paths are relative to the project folder, never to where you
  run ck, and cannot point outside it. File names cannot contain spaces. A `#` inside a message is just text.
- `ck fill` without `--yes` only prints the plan. To run it every day, see [docs/scheduling.md](docs/scheduling.md).

### The pre-submit file check

Before any file is sent, ck checks (and `ck check FILE` runs only the check):

- the file exists, is not empty, and is inside the project folder (people can pass `--allow-outside` to `ck submit` or
  `ck check`; agents and queue lines never can). Kaggle credential files (`kaggle.json`, `access_token`, anything in
  `~/.kaggle`) are always refused;
- the file type matches the competition's sample submission (`.csv`, `.zip`, `.gz` or `.parquet` if it has no sample);
- for CSV samples: the same column names (any order, upper/lower case ignored) and the same number of rows;
- a code competition takes a notebook (`-k`, `-v`), not a file.

ck downloads `sample_submission.csv` once (read-only) and caches it in `.ck/`; use `ck check FILE --refresh` if the host
changed it. Parquet sample files are only checked for file type in v0.1.

Re-running the same notebook version is a new submission (scores vary by host): use `--again` / `again=true`, or a `daily` queue line.

For code competitions, `output_file` in `ck.toml` names the file your notebook writes (`ck init` sets it from the sample submission, e.g. `submission.parquet`). `-f` on the command line, `output_file` in MCP, or `-f` on a queue line override it. If it is wrong Kaggle answers 400 and ck says so.

### Interrupted submits

If ck is stopped, or Kaggle does not answer, while sending, ck cannot be sure whether Kaggle accepted the file. It
never guesses: the submit stays "pending", and the next `ck submit`, `ck fill` or `ck subs --sync` looks for it in your
Kaggle submissions list (same message, allowing a 10-minute difference between your PC clock and Kaggle's). If it is
there, it counts as sent. If Kaggle lists no new submission at all around that time and 30 minutes have passed, ck lets
you retry. If some other new submission is listed there, ck keeps it pending and asks you to look (`ck subs --sync`). `ck submit --again` retries immediately. Only a clear
refusal from Kaggle (an HTTP 4xx error, or a failed upload) makes ck retry right away. `ck log` shows unclear
outcomes as `unclear: check ck subs --sync`.

## Settings (`ck.toml`)

```toml
competition = "titanic"
reserve = 0              # slots ck will never use
allow_submit = true      # false = read-only
fill_queue = "fill_queue.txt"
output_file = "submission.csv"  # code competitions: file the notebook writes
display_tz = "UTC"       # e.g. "America/Chicago"; only changes how times are shown
```

## Your data

Everything is in `.ck/state.db` (SQLite) next to `ck.toml`. `ck export` copies it out. Delete the `.ck` folder to
erase it. All times are stored in UTC.

## What's coming

compkeeper is new (0.1.0 came out on 2026-12-27) and I'm still adding to it. These are the next things I'm planning,
each with an issue where you can say what you'd want from it:

- `ck recap`: a summary of your rank and score curve at the end of a competition ([#5](https://github.com/James-Liebel/compkeeper/issues/5))
- `ck watch`: snap and sync on a timer without setting up cron ([#6](https://github.com/James-Liebel/compkeeper/issues/6))
- column and row checks for parquet sample submissions ([#7](https://github.com/James-Liebel/compkeeper/issues/7))
- short docs pages for common Kaggle questions ([#8](https://github.com/James-Liebel/compkeeper/issues/8)) and a recording of `ck demo` ([#9](https://github.com/James-Liebel/compkeeper/issues/9))

Notifications and several competitions in one project are on the list too. See [ROADMAP.md](ROADMAP.md) for what's
planned and what isn't. If you want something else, [open an issue](https://github.com/James-Liebel/compkeeper/issues/new/choose)
and tell me what you were trying to do.

## Contributing

Help is welcome, and you don't need a Kaggle account to work on ck: the tests and `ck demo` run on invented data.
Issues labelled [good first issue](https://github.com/James-Liebel/compkeeper/labels/good%20first%20issue) are a
good place to start, and [CONTRIBUTING.md](CONTRIBUTING.md) has a five-minute setup, how to add a command and the
pull request checklist.

```bash
git clone https://github.com/James-Liebel/compkeeper && cd compkeeper
pip install -e ".[dev]"
pytest && ruff check .
```

[ARCHITECTURE.md](ARCHITECTURE.md) shows how the pieces fit, the rules a change must keep, and how to add a command
or a new backend. Please follow the [Code of Conduct](CODE_OF_CONDUCT.md). Licensed under Apache-2.0.
compkeeper is an independent tool that works with Kaggle; it is not made or endorsed by Kaggle.
