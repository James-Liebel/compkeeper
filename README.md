<!-- mcp-name: io.github.James-Liebel/compkeeper -->
# compkeeper (`ck`)

**Let your AI agent run your Kaggle competition without burning your submissions.**

An agent with Kaggle access can spend a day's submissions in a minute, or send the same file twice. `ck` puts a guard in front of every submit (daily limit, reserved slots, no repeats, file checked first, plan before `--yes`) and keeps the leaderboard history Kaggle doesn't.

```bash
uvx compkeeper demo    # try it on invented data: no install, no Kaggle account, nothing sent
```

[![PyPI](https://img.shields.io/pypi/v/compkeeper)](https://pypi.org/project/compkeeper/)
[![Python](https://img.shields.io/pypi/pyversions/compkeeper)](https://pypi.org/project/compkeeper/)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
[![CI](https://github.com/James-Liebel/compkeeper/actions/workflows/ci.yml/badge.svg)](https://github.com/James-Liebel/compkeeper/actions/workflows/ci.yml)
[![MCP Registry](https://img.shields.io/badge/MCP_Registry-io.github.James--Liebel%2Fcompkeeper-6f42c1)](https://registry.modelcontextprotocol.io/v0/servers?search=io.github.James-Liebel/compkeeper)

![ck demo: status, leaderboard history and a guarded submit on invented data](https://raw.githubusercontent.com/James-Liebel/compkeeper/main/docs/demo.gif)

compkeeper is a small open-source command-line tool, Python library and MCP server that works with Kaggle. It does
four main things.

1. Guarded submits for you and your agent (`ck submit`, `ck fill`, MCP). It can't go over the daily limit or the
   slots you reserve, it never sends the same thing twice, it checks your file (or your notebook's run) first, only
   one ck can submit at a time, it logs every submit, and it only shows a plan until you say `--yes`.
2. A check before you push a notebook (`ck preflight`). Kaggle runs a notebook even when `kernel-metadata.json`
   leaves out a dataset, model or competition the code reads, and the run crashes hours in or quietly does without
   it. ck finds every `/kaggle/input/...` path in the code and tells you which one no attached source mounts, before
   you spend the GPU time. It also catches `pip install` with internet off and CUDA code without a GPU.
3. The leaderboard history Kaggle doesn't keep (`ck lb snap`, `ck lb history`). Your rank and score over time, and
   the gap to #1 and #10.
4. Watching everything else while you work: `ck watch` follows your scores, your notebook runs (and fetches their
   logs and outputs when they end), your GPU/TPU quota and the deadlines, and tells you in the terminal, on the
   desktop or in a Discord/Slack webhook. `ck service` runs it on a timer. `ck recap` puts the day on one screen and
   `ck picks` suggests your final picks near the deadline.

It works with any Kaggle competition: file uploads, code competitions, simulations ranked by rating, and
competitions without a leaderboard. ck reads each competition's rules once (`ck profile`), so it knows if lower
scores are better, which sample file to compare with, and how many final picks you get. It also covers the basics:
`ck status`, `ck subs`, `ck log`, `ck export`, `ck doctor` and `ck demo`. Every command has `--json`. `ck mcp` runs an MCP server
for Claude Code, Claude Desktop, Codex, Cursor, VS Code and other agents.

## Quick start

Before you start: join the competition on kaggle.com and accept its rules. Kaggle won't show your submissions or
take one until you do, and ck can't do that part for you.

```bash
pip install compkeeper         # or try it without installing: uvx compkeeper demo
ck demo                        # invented data, no Kaggle account used, nothing sent
kaggle auth login              # once; ck uses the official kaggle login

mkdir my-comp && cd my-comp
ck init titanic                # the name from the competition URL
ck profile                     # the rules ck found: kind, which way is better, picks, sample file
ck status                      # slots left today, reset time, GPU/TPU quota
ck submit preds.csv -m "first try"          # shows a plan only
ck submit preds.csv -m "first try" --yes    # really sends it
ck watch                                    # waits for the score, then prints it
```

Not joined anything yet? `ck init --demo` makes a practice folder on invented data where every command works.
Or try it in your browser: [the compkeeper notebook on Kaggle](https://www.kaggle.com/code/jamesliebel/compkeeper-tool) runs every
step on Kaggle itself (turn on Internet in the notebook settings).
`ck doctor` checks the setup and says how to fix anything missing.

If `ck` doesn't run (on some Windows PCs Application Control blocks the `ck.exe` file pip makes), use
`python -m compkeeper` instead. It's the same program: `python -m compkeeper demo`, `python -m compkeeper init titanic`.

Python 3.11 to 3.14 on Windows, macOS and Linux. Kaggle's daily count resets at 00:00 UTC; ck stores UTC and can
show your own zone (`display_tz` in `ck.toml`).

Here's the real output of `ck demo` (the recording at the top is made from it by `scripts/demo_gif.py`):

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
gap = how far you are behind (higher is better); positive means they are ahead

$ ck submit -k alice/demo-notebook -v 1 -m demo     (no --yes: plan only)
notebook alice/demo-notebook v1  ->  example-comp
  message: demo
  slots today: 3 of 5 used, reserve 1, 0 left after this one
  note: Version alice/demo-notebook v1 finished and wrote submission.csv.
DRY RUN: nothing was sent.
Add --yes (MCP: confirm=true) to send it.

$ ck fill     (no --yes: plan only)
ck fill: DRY RUN (nothing is sent without --yes). Slots usable now: 1 (3 of 5 used, reserve 1)
  line 1  would send notebook alice/demo-notebook v1 | sample baseline
1 would be sent. Run: ck fill --yes

Next: ck init <your-competition>
```

If compkeeper saved you a wasted submission, a [star](https://github.com/James-Liebel/compkeeper) helps other Kagglers find it.

## Before you push a notebook (`ck preflight`)

A notebook reads `/kaggle/input/...`, but Kaggle only mounts what `kernel-metadata.json` lists. Leave one source out
(or attach version 3 of a model while the code reads version 4) and Kaggle still runs the notebook: it crashes when it
gets to that path, or code with a fallback carries on without it and scores badly. Kaggle gives no warning.
`ck preflight` checks before you push:

```text
$ ck preflight infer
infer: infer.py (script, gpu NvidiaTeslaT4, internet off)
Sources in kernel-metadata.json:
  competition  example-comp                                 2 paths
  dataset      alice/example-features                       1 path
  dataset      alice/old-folds                              not read
  model        alice/example-encoder/pytorch/large/3        not read
/kaggle/input paths in the code: 3 attached, 2 missing, 0 not checked
FAIL  missing input (infer.py:9, infer.py:12): /kaggle/input/models/alice/example-encoder/pytorch/large/4 (and 1 more path under it) is read, but no attached source mounts it. Attached: alice/example-encoder/pytorch/large/3, a different version.
      fix: Add "alice/example-encoder/pytorch/large/4" to model_sources in kernel-metadata.json.
warn  unused source: dataset alice/old-folds is attached but no path in the code reads it (it mounts at /kaggle/input/datasets/alice/old-folds).
      fix: Remove it from dataset_sources, or check the path the code uses.
...
warn  internet (infer.py:7): `pip install peft` needs the internet, but enable_internet is false: it fails and the run goes on without it.
      fix: Attach the wheels as a dataset and use pip install --no-index --find-links /kaggle/input/..., or set enable_internet true.
1 problem to fix before you push. Kaggle would run it anyway, without the missing input.
```

- **What it reads.** The code file (`.py`, or the code cells of a `.ipynb`, including `!pip` and `%%bash` lines) and
  the local `.py` modules it imports. It follows literal paths, `os.path.join(...)`, `Path(...) / "x"`, f-strings and
  `+`, and names assigned once (`MODEL_DIR = os.path.join(INPUT, "enc")`). A path it can't work out without running the
  code (`f"/kaggle/input/{name}"`) is listed as not checked; ck never guesses.
- **How sources map to folders.** `competition_sources: ["titanic"]` mounts at `/kaggle/input/competitions/titanic`,
  `dataset_sources: ["alice/data"]` at `/kaggle/input/datasets/alice/data`, `model_sources:
  ["alice/enc/pytorch/base/2"]` at `/kaggle/input/models/alice/enc/pytorch/base/2` and `kernel_sources:
  ["alice/nb"]` at `/kaggle/input/notebooks/alice/nb`. Older notebooks use the short folders (`/kaggle/input/titanic`,
  `/kaggle/input/data`, `/kaggle/input/enc/pytorch/base/2`, `/kaggle/input/nb`); ck accepts both.
- **What it reports.** Missing inputs (a fail), attached sources nothing reads, `pip install`, `git clone` or
  Hugging Face downloads with `enable_internet` false (when it isn't set, the kaggle CLI sends true), CUDA or TPU code
  on the wrong accelerator, and the `kernel-metadata.json` fields the kaggle CLI needs (id, title, code_file,
  language, kernel_type, source names).
- **`--remote`** also asks Kaggle (read-only) that each source exists and that you can read it (for a competition:
  that you joined and accepted the rules), and lists the files of the attached version to check that each exact file
  the code reads is there. Without a Kaggle login the local checks still run and it says why the remote part was
  skipped.
- **In scripts and CI.** Exit code 0 when nothing is missing, 2 when an input is missing or the push would be refused
  (`--strict`: warnings too). `--json` gives every path, source and finding. For example:
  `ck preflight infer && kaggle kernels push -p infer`. No `ck.toml` is needed; agents get the same check as the MCP
  tool `check_notebook_inputs`.

## Is it safe?

Read [SAFETY.md](SAFETY.md) for the plain-language version. In short:

- It only talks to Kaggle's official API, through the official `kaggle` package.
- It never reads, stores or sends your API token. The `kaggle` package handles login.
- No telemetry. Besides the `kaggle` package, ck makes two kinds of network call: a webhook you set up yourself,
  and downloading your own notebook outputs from the links Kaggle gives (`ck kernels`). (Tests check that only one
  file can reach the network, and that running every command never opens a Kaggle credentials file.)
- Guards are always on: the daily limit is re-checked live right before every submit, nothing is submitted twice, the
  file is checked against the competition's sample submission and must be inside your project folder, only one ck can
  submit at a time, and every submit is logged in `.ck/state.db`.
- You stay in control: `reserve = N` keeps N slots free for you; `allow_submit = false` makes ck read-only. ck
  never cancels, deletes or pushes a notebook, and `ck service` only shows its plan until you add `--yes`.
- It is small and readable: about 9,000 lines of Python, standard library plus the `kaggle` and `mcp` packages (`pip install compkeeper` includes the MCP server).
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

Claude Code, as a plugin (the skill plus the MCP server; the server uses the folder Claude Code was opened in):

```
/plugin marketplace add James-Liebel/compkeeper
/plugin install compkeeper@compkeeper
```

Claude Code, just the server:

```bash
claude mcp add compkeeper -- uvx compkeeper mcp --dir /path/to/my-comp
# or, with pip install: claude mcp add compkeeper -- ck mcp --dir /path/to/my-comp
```

More for agents (the AGENTS.md note, the monitor tool, what to do on each error): [docs/agents.md](docs/agents.md).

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

With `pip install compkeeper` instead of uv, use `"command": "ck"` and drop `"compkeeper"` from the args. If
Windows blocks `ck.exe` or `uvx.exe`, run it through Python instead:

```json
{
  "mcpServers": {
    "compkeeper": {
      "command": "python",
      "args": ["-m", "compkeeper", "mcp", "--dir", "C:/Users/you/my-comp"]
    }
  }
}
```

For Claude Code that's `claude mcp add compkeeper -- python -m compkeeper mcp --dir C:/Users/you/my-comp`. Desktop
apps sometimes don't see your shell's PATH; if the server doesn't start, put the full path to `uvx` or `ck` in
`command` (`which uvx` on macOS/Linux, `where uvx` on Windows).

Always pass `--dir`. Desktop apps start the server in a folder of their own choosing, so without it ck can't find
your `ck.toml`. If you forget, the tools still answer, with an error that says to add `--dir`. The server runs as
you, so it uses the same Kaggle login as `ck` in your terminal; check that `ck status` works there first.

Tools, and the `ck` command each one matches:

| Tool | ck command | What it does |
|---|---|---|
| `get_daily_recap` | `ck recap` | The day on one screen: slots, new results, rank change, deadlines |
| `get_submission_budget` | `ck status` | Slots used and usable today, and when they reset |
| `get_competition_profile` | `ck profile` | Kind of competition, score direction, picks, sample and output file |
| `get_monitor_state` | `ck watch --state` | Alerts since a cursor and what's allowed now, from saved state |
| `fetch_submission_results` | `ck watch --once` | Asks Kaggle now for new scores of your submissions |
| `list_submissions` | `ck subs` | Your submissions and scores |
| `list_notebook_runs` | `ck kernels` | Notebook runs, their logs and outputs |
| `get_accelerator_quota` | `ck quota` | GPU and TPU hours left this week |
| `check_submission_file` | `ck check` | Checks a file against the sample submission |
| `submit_predictions` | `ck submit` | Plan, then submit with `confirm=true` |
| `preview_fill_queue` | `ck fill` | What the fill queue would send (people run the fill) |
| `list_submit_attempts` | `ck log` | Every submit sent, refused or unclear, and who sent it |
| `save_leaderboard_snapshot` | `ck lb snap` | Saves the leaderboard in the local history |
| `get_leaderboard_history` | `ck lb history` | Rank, score and gap over time |
| `suggest_final_picks` | `ck picks` | Suggested final picks and how to select them |
| `check_setup` | `ck doctor` | Each setup check with its fix |
| `check_notebook_inputs` | `ck preflight` | Before a push: every `/kaggle/input` path the code reads is attached |

`submit_predictions` returns a plan unless the agent passes `confirm=true`; then it submits on its own, with the same
guards as the CLI. It is the only tool that changes anything on Kaggle. `fetch_submission_results` checks once and
returns; it never waits or notifies.

The tools had shorter names up to 0.3.0 (`status`, `subs`, `lb_snap`, `monitor` and so on). If an agent prompt or
config still uses them, set `CK_MCP_LEGACY_NAMES=1` in the server's environment and the old names are listed too.
Without it only the new names are listed.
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

| | `kaggle competitions submit` | `ck submit` / MCP `submit_predictions` |
|---|---|---|
| Plan before sending | sends right away | shows a plan until `--yes` / `confirm=true` |
| Slots left | Kaggle refuses once you hit the limit, but nothing stops an agent using all of today's slots | re-checks the live count right before each send and never uses the `reserve` slots you keep for yourself |
| Same file sent twice | uses another slot | refused (keyed on the file's contents, or notebook + version) |
| Broken file | uses a slot, then fails scoring | checked first against the sample submission: file type, columns, row count |
| Notebook that crashed | uses a slot, then fails | refused until the saved version has finished and written the output file |
| Two agents at once | both send | a lock lets only one ck submit at a time |
| Timeout while sending | you have to guess if it went through | kept pending and matched against your Kaggle submissions list |
| Who sent what | not recorded | `ck log`, with `--by` or the MCP client name |
| Leaderboard over time | today's board only | `ck lb snap` + `ck lb history`, kept in a local SQLite file |
| Agent interface | CLI text | `--json` on every command (`"schema": "ck/1"`), stable exit codes, MCP server, SKILL.md |

## Logging in to Kaggle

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
| [`ck status`](docs/reading-ck-status.md) | slots used and left, reset countdown, pending scores, GPU/TPU quota | no |
| `ck profile [--refresh]` | the competition's rules as ck sees them, where each came from, how to correct one | no |
| `ck watch [--once\|--forever\|--state]` | follows scores, notebook runs, quota and deadlines; `--state` prints the saved state | no |
| `ck kernels [track\|untrack\|fetch\|history]` | your notebook runs; logs and outputs fetched when they end | no |
| `ck quota` | GPU and TPU hours left this week, after running sessions and your reserve | no |
| `ck preflight [FOLDER] [--remote] [--strict]` | before a push: every `/kaggle/input` path the notebook reads is attached in kernel-metadata.json; internet and GPU settings fit the code. Exit 2 when an input is missing | no |
| `ck service install\|uninstall\|status [--yes]` | runs `ck watch --once` on a timer (user scope) | no |
| `ck doctor [--save]` | checks the install, login, joined rules, settings and timer | no |
| `ck config` | every setting, its value and where it came from | no |
| `ck recap [--no-snap]` | slots, new results, best so far, rank change and deadlines on one screen | no |
| `ck picks` | suggests your final picks and says what to click on Kaggle | no |
| `ck subs [--sync] [--since YYYY-MM-DD] [--status pending,failed] [--sort date\|score]` | newest first by default. `--status` accepts pending, failed, done, scored or replaced (comma-separated, case-insensitive) before sorting and limiting. `--sort score` puts the best public scores first and unscored rows last. `--sync` records new scores, `--since` keeps recent UTC dates | no |
| `ck check FILE` | checks a file against the sample submission | no |
| `ck log` | who submitted what and when (audit trail) | no |
| `ck export [--format csv\|json] [--since YYYY-MM-DD]` | copy saved history from a UTC date (inclusive) or all dates | no |
| `ck init NAME [--agents]` / `ck init --demo` / `ck demo` / `ck mcp` | set up / practice folder / try it / run the agent server | no |

After your first `ck init`, ck prints one line asking for a star, once ever and only in a terminal (never with `--json`, in CI or in the MCP server). Set `CK_NO_TIPS=1` to turn it off.

Add `--json` to any command (or set `CK_JSON=1`). JSON always has `"schema": "ck/1"` and `"ok"`. Exit codes: 0 ok,
1 unexpected bug (or `ck doctor` found a failure), 2 bad usage, 3 not logged in or not joined, 4 daily limit reached,
5 Kaggle error. Every error prints a `Fix:` line with what to do next, and in JSON has a stable `id` like
`limit.daily` ([list](docs/errors/README.md)). The only question ck ever asks is at `ck init` in a terminal (whether
to add the AGENTS.md note), so it is safe in scripts and agents.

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
- the file type is one the competition takes (`.csv`, `.zip`, `.gz` or `.parquet` unless its sample says otherwise);
- the same column names as the sample submission (any order, upper/lower case ignored) and the same number of rows.
  This works for CSV, a CSV inside a `.zip` or `.gz`, and Parquet;
- a code competition takes a notebook (`-k`, `-v`), not a file.

ck finds the sample submission whatever it is called (`gender_submission.csv`, `SampleSubmissionStage2.csv`, a file
in a subfolder), downloads it once (read-only) and caches its shape in `.ck/`; use `ck check FILE --refresh` if the
host changed it. If a competition has several sample files, ck checks only the file type and says so in the result.
Set `sample = "..."` in the `[profile]` table to pick one. If the sample is a folder (agent competitions), ck checks
only the file type.

### The notebook check

For code competitions, Kaggle reruns the notebook version you submit on its hidden data. Before sending one, ck asks
Kaggle whether that version finished and which files it wrote. It refuses a version that is still running, failed,
was cancelled or doesn't exist, and one that didn't write the output file, and says how to fix it. Competitions that
score through their own API have no output file, so ck only checks that the version finished. Set
`check_notebook = false` in `ck.toml` if the check is wrong for a competition.

Re-running the same notebook version is a new submission (scores vary by host): use `--again` / `again=true`, or a `daily` queue line.

For code competitions, `output_file` in `ck.toml` names the file your notebook writes (`ck init` sets it from the sample submission, e.g. `submission.parquet`). `-f` on the command line, `output_file` in MCP, or `-f` on a queue line override it. If it is wrong Kaggle answers 400 and ck says so.

### Late submissions

Many competitions keep scoring submissions after the final deadline, but they don't count on the leaderboard. ck
allows them while Kaggle does, uses the allowance Kaggle reports, and labels the plan "Late submission". Once Kaggle
turns submissions off, ck refuses with a clear message.

### Interrupted submits

If ck is stopped, or Kaggle does not answer, while sending, ck cannot be sure whether Kaggle accepted the file. It
never guesses: the submit stays "pending", and the next `ck submit`, `ck fill` or `ck subs --sync` looks for it in your
Kaggle submissions list (same message, allowing a 10-minute difference between your PC clock and Kaggle's). If it is
there, it counts as sent. If Kaggle lists no new submission at all around that time and 30 minutes have passed, ck lets
you retry. If some other new submission is listed there, ck keeps it pending and asks you to look (`ck subs --sync`). `ck submit --again` retries immediately. Only a clear
refusal from Kaggle (an HTTP 4xx error, or a failed upload) makes ck retry right away. `ck log` shows unclear
outcomes as `unclear: check ck subs --sync`.

## Every competition is different (`ck profile`)

Kaggle competitions don't all work the same way. Some take a CSV, some a notebook, some an agent that plays games
and gets a rating. In some a lower score is better. Some let you pick one final submission, some two, some none.
`ck init` reads the competition's details, its rules and evaluation pages, its data file list and the leaderboard
(all read-only), and `ck profile` shows what it found:

```text
$ ck profile
santa-2026: Santa 2026 - The Elf Calculator
  kind             file upload                                        (api)
  scores           lower is better                                    (page)
  metric           Santa 2026 Metric                                  (api)
  daily limit      100                                                (api)
  final picks      2                                                  (page)
  final deadline   2027-01-28 23:59 UTC                               (api)
  sample file      sample_submission.csv                              (api)
  file types       .csv .gz .zip                                      (api)
  ...
```

Each value says where it came from: `ck.toml`, `api`, `page` (the rules text), `leaderboard` (the order of the
scores) or `default`. If one is wrong, set it in the `[profile]` table of `ck.toml` and it wins over everything else.
ck reads the competition again once a week, or now with `ck profile --refresh`.

## Watching (`ck watch`, `ck kernels`, `ck quota`)

`ck watch` checks your submissions, your notebook runs, your GPU/TPU quota (every 30 minutes) and the deadlines,
prints each change as it comes in, and stops when no submission is scoring and no tracked run is queued or running.
`--forever` keeps going, `--once` checks one time (for timers and agents), `--only subs,kernels` picks parts.
Only one `ck watch` runs per folder.

Notebook runs: ck watches the versions you track. With `discover = true` under `[kernels]` in one folder's ck.toml it
also picks up your notebooks that ran in the last day (it covers the whole account, so turn it on in one folder
only). When a run ends it saves the log and the outputs you want under `.ck/kernels/<owner>__<notebook>/v<N>/`,
masks detected tokens and keys in the log and in [supported text outputs](docs/errors/secret-in-notebook-log.md), and tells you
if it found errors or a secret. It never cancels or deletes a run.

```text
$ ck kernels track alice/demo-notebook
Tracking alice/demo-notebook v2. ck kernels shows it; ck watch tells you when it ends.

$ ck kernels
notebook                                    status    acc  time                    fetched
alice/demo-notebook v2                      running   gpu  running about 0h 04m    -
alice/demo-notebook v1                      complete  -    ran 0h 21m              .ck\kernels\alice__demo-notebook\v1
Times are what ck saw at its checks, so they're about right, not exact (Kaggle gives no run times).

$ ck quota
GPU: 7.5h used, 22.5h left of 30h
TPU: 0h used, 20h left of 20h
Resets 2027-01-01 04:17 UTC, in 3d 23h
```

`ck kernels history owner/notebook` lists every version ck has seen, which Kaggle doesn't show anywhere.

Use `ck kernels --status queued,running` to see only waiting or running notebooks. To filter saved runs without a refresh,
use `ck kernels list --no-check --status queued`. The filter applies before the 20-row limit. In JSON, `total` counts
all matching runs. A live check still refreshes all active runs and reports their alerts.

`ck watch --state` prints what ck saved at its last check without asking Kaggle (the MCP `get_monitor_state` tool gives the
same), including whether a submit or a GPU run is OK right now:

```text
$ ck watch --state
example-comp: state as of 2026-12-28 04:22 UTC (checked just now)
Submit now: yes  slots 1/5 used, 4 usable
GPU run now: yes  22.5h usable, 1/2 sessions free
TPU run now: yes  20h usable, 1/1 sessions free
Scoring: 1
Notebook: alice/demo-notebook v2 running
2026-12-28 04:22 UTC  Running: alice/demo-notebook v2
cursor 14
```

To be told elsewhere, set it in `ck.toml` or, for every competition at once, in your user.toml:

```toml
[watch]
desktop = true       # a desktop notification (Windows, macOS, or Linux with notify-send)
webhook = "https://discord.com/api/webhooks/..."   # or a Slack incoming webhook
notify = ["submission", "kernel.error", "kernel.complete", "quota.low", "deadline"]
quiet_hours = "23:00-07:00"   # your computer's own time; held, then sent as one message
```

The webhook address works like a password: ck never prints or logs it, so keep it out of public repos. `--quiet`
skips notifications for one run.

### Running it on a timer (`ck service`)

```
ck service install          # shows the plan, changes nothing
ck service install --yes    # Windows Task Scheduler, macOS launchd or a Linux systemd user timer
ck service status
ck service uninstall --yes
```

It runs `ck watch --once` every 10 minutes (`[watch] interval`) for your user only, with no window on Windows, and
writes to `.ck/service.log`. It never touches a file or task it didn't make. Without systemd it prints the crontab
line to add yourself. Install ck for good first (`pip install compkeeper` or `uv tool install compkeeper`):
it refuses to point a timer at uvx's temporary copy. More in [docs/scheduling.md](docs/scheduling.md).

## The day on one screen (`ck recap`)

`ck recap` shows today's slots, new results since your last recap (the first one covers 24 hours), your best score
so far (the right way round for the competition), your rank change since the last recap, and how long until each
deadline. It saves a leaderboard snapshot as it goes; `--no-snap` skips that. `ck recap --json` gives the same as one
object.

## Final picks (`ck picks`)

Near the deadline, `ck picks` suggests what to choose for the final score. The first pick is your best by the mean
score: if the same file or notebook version was scored more than once (through ck, or a notebook version you sent
again on Kaggle's website), ck averages those reads and shows how much they varied. The second is a hedge: among submissions about as good as the best, the one whose predictions differ most
from it (ck compares the CSV files if they are still on disk). Kaggle has no API for choosing final submissions, so
ck tells you which ones to tick on the competition's Submissions page, and says when your current picks already
match.

## Settings (`ck.toml`)

```toml
competition = "titanic"
reserve = 0              # slots ck will never use
allow_submit = true      # false = read-only
fill_queue = "fill_queue.txt"
output_file = "submission.csv"  # code competitions: file the notebook writes
check_notebook = true    # code competitions: check the notebook version before sending it
display_tz = "UTC"       # e.g. "America/Chicago"; only changes how times are shown

[watch]
desktop = false          # true: desktop notification for each result from ck watch
# webhook = "https://..."  # Discord or Slack; keep this file private

[quota]
reserve_gpu_h = 0        # GPU hours to keep for yourself (the stricter of ck.toml and user.toml wins)

[profile]                # only to correct what ck detected (see ck profile)
# direction = "lower"    # "higher" or "lower" is better
# picks = 1              # how many final submissions you may select
# sample = "SampleSubmissionStage2.csv"
# file_types = [".csv", ".zip"]
```

[docs/lower-is-better.md](docs/lower-is-better.md) walks through the `direction` override on a cost metric such as
log loss, RMSE or MAE, where the smallest score wins.

Settings that are about you, not one competition, go in user.toml in your config folder (`%APPDATA%\compkeeper` on
Windows, `~/Library/Application Support/compkeeper` on macOS, `~/.config/compkeeper` on Linux): notifications, quiet
hours, quota reserves, what `ck kernels` fetches, and account limits ck can't read from Kaggle (sessions at once,
whether your phone is verified, your own daily cap). `ck doctor --save` creates it with every setting explained.
`ck.toml` wins over user.toml, a flag wins over both, and for the quota reserves and your daily cap the strictest
value wins. `ck config` shows every value and where it came from.

## Your data

Everything is in `.ck/state.db` (SQLite) next to `ck.toml`. `ck export` copies it out. Delete the `.ck` folder to
erase it. All times are stored in UTC.

## What's coming

compkeeper is new (0.1.0 came out on 2026-12-27; 0.2.0 added `ck profile`, `ck watch`, `ck recap`, `ck picks` and
the notebook check; 0.3.0 added notebook runs, quota, the monitor, `ck service` and `ck doctor`; 0.4.0 renamed the MCP tools and made
the practice folder easier to try) and I'm still adding
to it. Next on the list:

- more pages for common Kaggle questions ([#8](https://github.com/James-Liebel/compkeeper/issues/8)); the first ones
  are in [docs/errors](docs/errors/README.md)
- several competitions in one project
- writing to simulation competitions (ck reads their ratings today, but sending agents is not tested yet) See [ROADMAP.md](ROADMAP.md) for what's
planned and what isn't. If you want something else, [open an issue](https://github.com/James-Liebel/compkeeper/issues/new/choose)
and tell me what you were trying to do.

## More Kaggle tools

[Awesome Kaggle Tools](https://github.com/James-Liebel/awesome-kaggle-tools) is a curated list of tools for Kaggle competitions, from the official CLI to MCP servers and agent skills.

## Listed on

[![compkeeper on Glama](https://glama.ai/mcp/servers/James-Liebel/compkeeper/badges/score.svg)](https://glama.ai/mcp/servers/James-Liebel/compkeeper)
[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-james-liebel-compkeeper-61bccb3e/badge.svg)](https://www.tensorblock.co/mcp/servers/github-james-liebel-compkeeper-61bccb3e)
[![Listed in Awesome MCP Servers](https://sagargupta.online/awesome-mcp-servers/badge.svg)](https://github.com/Sagargupta16/awesome-mcp-servers)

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

Questions, ideas or "how do I...": ask in [Discussions](https://github.com/James-Liebel/compkeeper/discussions).

**Thanks to everyone who has contributed:** [@SaltGardenia](https://github.com/SaltGardenia), [@YousufJumani](https://github.com/YousufJumani), [@hamim7xa-eng](https://github.com/hamim7xa-eng), [@sapeya-dev](https://github.com/sapeya-dev), [@wilsonccccc](https://github.com/wilsonccccc), [@Vishalattri2110](https://github.com/Vishalattri2110), [@4onv](https://github.com/4onv), [@p3xz](https://github.com/p3xz), [@jsksjosk199-lang](https://github.com/jsksjosk199-lang), [@EricJunior1](https://github.com/EricJunior1), [@saikattanti](https://github.com/saikattanti), [@Beehtrix](https://github.com/Beehtrix). Every merged pull request gets you added here.

[ARCHITECTURE.md](ARCHITECTURE.md) shows how the pieces fit, the rules a change must keep, and how to add a command
or a new backend. Please follow the [Code of Conduct](CODE_OF_CONDUCT.md). Licensed under Apache-2.0.
compkeeper is an independent tool that works with Kaggle; it is not made or endorsed by Kaggle.

If ck saved you a submission (or a late night), a star helps other Kagglers find it.
