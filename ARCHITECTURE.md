# How compkeeper is built

compkeeper is about 4,500 lines of plain Python. There are three front ends (the `ck` command, the MCP server and
`import compkeeper`), one layer of logic and guards, and one module that talks to Kaggle. If you read `core.py` and
`adapter.py` you've read the parts that matter.

```text
 ck (cli.py)      MCP server (mcp_server.py)      your Python code
        \                  |                          /
         `------------  core.py  --------------------'      the commands and every guard
                     /     |      \
            adapter.py  store.py  profile.py, fileshape.py, notify.py,
          (only door    (.ck/state.db,  lock.py, queue.py, config.py
           to Kaggle)    migrations)
```

## Module map

| File | What it does |
|---|---|
| `cli.py` | Parses arguments, calls `core`, prints. The `COMMANDS` table maps each command to its core call and its text renderer. Prompts only once, at `ck init` in a terminal (the AGENTS.md note). |
| `mcp_server.py` | The same commands as MCP tools for agents. `build_tools()` holds the tool functions and their docs, `build_server()` registers them, `serve()` runs stdio. `CLI_COMMAND` maps each tool to its `ck` command. Tool names are snake_case verb_noun (`get_`, `list_`, `check_`, ...). `LEGACY_NAMES` holds the names up to 0.3.0, listed only with `CK_MCP_LEGACY_NAMES=1`. |
| `core.py` | The commands as plain functions: each takes a `Context` (settings, adapter, store, clock) and returns a dict. All the submit guards live here. Nothing here prints. |
| `adapter.py` | The only module that imports `kaggle` or reaches the network. `Adapter` is the interface (a `typing.Protocol`); `KaggleAdapter` is the real one; `FakeAdapter` is the offline one used by tests and `ck demo`. Turns every Kaggle failure into a `CkError` with a fix and an id. Also the two other network calls: the opt-in webhook and `_download` for notebook outputs. `OfflineAdapter` refuses every call (`CK_OFFLINE=1`). |
| `store.py` | The SQLite file `.ck/state.db`: leaderboard and quota snapshots, an append-only event log (the monitor's alerts are events too; their id is the `since` cursor), `submit_keys`, the ledger that stops double submits, `kernels` (one row per notebook version) and `monitor_state` (the cached state agents read). Schema changes are numbered migrations. |
| `lock.py` | A cross-process file lock (`.ck/submit.lock`) so only one ck can check, claim and send at a time. Standard library only, works on Windows, macOS and Linux. |
| `queue.py` | Parses the `ck fill` queue file. |
| `profile.py` | What differs between competitions. Pure functions: the facts ck read from Kaggle (details, pages, file list, leaderboard) plus the `[profile]` table of `ck.toml` go in, a `Profile` (kind, direction, picks, sample, file types, output file, deadlines, and a source for each) comes out. `Context.profile()` caches the facts in the store and re-reads them weekly. |
| `fileshape.py` | Reads the columns and row count of CSV, zipped or gzipped CSV and Parquet files (a small Parquet footer reader, no pyarrow), and compares two prediction files for `ck picks`. |
| `notify.py` | Desktop notifications for `ck watch`, with what the system already has. Best effort; never fails a command. |
| `config.py` | Reads `ck.toml`, found by walking up from `--dir` (or the current folder), and merges it with user.toml and flags through `userconf`. |
| `userconf.py` | Every setting besides the top of ck.toml (`SPECS`), user.toml in the platform config folder, and `resolve()`: flag > ck.toml > user.toml > default, with the strictest value winning for quota reserves and the personal daily cap. |
| `monitor.py` | One check over submissions, notebook runs, quota and deadlines (`check`), notifications with quiet hours (`deliver`), the `ck watch` loop (`run`) and the cached view agents read (`view`, `allowed_now`). |
| `kernels.py` | `ck kernels`: tracking notebook versions, discovery of recent runs, fetching logs and outputs when a run ends, version history. Read-only on Kaggle. |
| `pushqueue.py` | `ck queue`: notebook folders waiting to be pushed (`push_queue` table, copies in `.ck/queue/<id>/`), session counting per accelerator, the push with its hold and unclear-answer handling, and the `ck queue run` loop. Its pushed versions are tracked through `kernels.py`, which fetches their outputs. The only caller of `Adapter.push_kernel`. |
| `scan.py` | Pure functions over a notebook log: decode Kaggle's JSON lines, find error lines, find and mask secrets. |
| `service.py` | `ck service`: the Task Scheduler XML, launchd plist or systemd units for `ck watch --once`. The runner is injectable so tests never touch a real scheduler. |
| `doctor.py` | `ck doctor`: setup checks, each with a status and a fix. |
| `render.py` | Turns result dicts into the text people read. `--json` skips it and prints the dict. |
| `errors.py` | `CkError` and its kinds. Each maps to an exit code and carries a `fix` and a stable `id` from `IDS` (a test checks every id used is listed). |
| `timeutil.py` | Everything is stored in UTC; display zones are applied only when printing. |
| `demo.py` | Builds the invented competition behind `ck demo`, and `demo_adapter()` behind a `demo = true` folder (`ck init --demo`). |

## What happens in a guarded submit

`ck submit preds.csv -m "v3" --yes` and the MCP call `submit(message="v3", file="preds.csv", confirm=true)` run the
same path, `core.submit()`:

1. **Read the request.** A message is required. Notebooks must look like `owner/name` with a version of 1 or more.
2. **Read-only switch.** With `allow_submit = false` in `ck.toml`, stop here.
3. **Take the lock** (`.ck/submit.lock`). A second ck waits, then gives up with a clear message.
4. **Check the file** (`check_file`): it exists, isn't empty, is inside the project folder (people can pass
   `--allow-outside`, agents never can), isn't a Kaggle credentials file, has a type the profile allows, and matches
   the sample submission's columns and row count. For a notebook, `check_notebook` asks Kaggle whether that version
   finished and wrote the output file.
5. **Count the slots** live from Kaggle (`_live_slots`): used today, the daily limit, minus `reserve`. After the
   deadline, only while Kaggle still takes submissions, and the plan is marked late.
6. **Work out the key** (`_key`): competition plus what is sent (a hash of the file's contents, or notebook +
   version + output file). Plus the UTC day for `daily` queue lines, plus a random part for `--again`.
7. **Without `--yes` / `confirm=true`**, return the plan and stop. Nothing has been sent.
8. **Send** (`_send`):
   - settle any earlier attempt with the same key against Kaggle's submissions list (`_settle`);
   - re-read the slot count right before sending;
   - claim the key as `pending` in `submit_keys`;
   - call the adapter once. Writes are never retried;
   - on success mark the key `sent`. If Kaggle clearly refused (HTTP 4xx), mark it `failed` so a retry is allowed.
     On anything unclear (timeout, 5xx, cut-off reply) leave it `pending`; a later run matches it against Kaggle's
     list before anything is sent again;
   - log an event (who, what, result) for `ck log`.

## Rules a change must keep

These are what make it safe to let an agent submit. Each has tests; [SAFETY.md](SAFETY.md) lists them.

- **One door to Kaggle.** Only `adapter.py` imports `kaggle` or does network I/O (`tests/test_safety.py` checks it).
  The one other network call, the opt-in `post_webhook` for `ck watch`, lives there too. ck never opens credential
  files; the `kaggle` package does the login.
- **No competition is special.** Never hard-code a score direction, a sample file name, a file type or a pick count:
  read them from `ctx.profile()`. When ck can't tell, it says so (`direction = "unknown"`) instead of guessing.
- **Never double-submit.** Every send goes through `_send` with a key from `_key`. A write is never retried unless
  Kaggle clearly refused it. An unclear outcome stays `pending` until it's matched against Kaggle's list.
- **Live limits.** The used count is re-read from Kaggle right before each send, and `reserve` slots are never used.
- **One sender at a time.** Anything that sends holds the file lock from the check through the send.
- **Plan first.** Nothing is sent without `--yes` / `confirm=true`, and `allow_submit = false` blocks every send.
- **Clean stdout.** In `--json` and MCP mode stdout carries only JSON. Kaggle calls run inside `_kaggle_streams()`,
  which sends kaggle's printing to stderr and gives it a stand-in stdin (its `exit()` would otherwise close the MCP
  stream).
- **Migrations only grow.** Never edit a migration that has shipped; append a new function to `MIGRATIONS` in
  `store.py`.
- **Errors say what to do.** Raise a `CkError` subclass with a `fix`. People never see a traceback.

## How to add a command

Take `log` as the model; it's small.

1. `core.py`: write `def my_command(ctx: Context, ...) -> dict`. No printing. If it needs Kaggle, call a method on
   `ctx.adapter` (see the next section to add one).
2. `render.py`: write `def my_command(d: dict, tz: str) -> str` for the text people see.
3. `cli.py`: add a row to `COMMANDS`, `"my-command": (lambda ctx, a: core.my_command(ctx, a.n), render.my_command)`,
   and a subparser with `add("my-command", "help text")` in `build_parser()`. `--json` works for free.
4. `mcp_server.py` (if agents should have it): add a tool function in `build_tools()`, named verb_noun like the
   others, with a full docstring (purpose, when to use it instead of its neighbours, what it returns, an example) and
   an `Annotated[..., Field(description=...)]` for each parameter. Add it to the returned tuple, `CLI_COMMAND` and
   `HINTS`. `tests/test_mcp.py` fails if any of that is missing.
   Anything that writes to Kaggle needs an issue first.
5. Tests: core behaviour with `FakeAdapter` (copy a nearby test), the CLI in `tests/test_cli.py`. If it can submit,
   test the daily limit, the reserve and idempotency.
6. If it stores something, add a numbered migration in `store.py`.

## How to add a backend (another adapter)

The guards in `core.py` only see the `Adapter` interface, so another platform, or a different way of reaching Kaggle,
is a new adapter class.

1. In `adapter.py`, read the `Adapter` protocol: `comp_info`, `notebook_run`, `limits`, `submissions`, `selected`,
   `leaderboard`, `quota`, `data_files`, `pages`, `sample`, `submit_file`, `submit_code`. Each returns the small
   dataclasses at the top of the file (`CompInfo`, `NotebookRun`, `Limits`, `Submission`, `LbRow`, `Sample`,
   `Quota`).
2. Write a class with those methods. Return `None` for things the platform doesn't have (for example `quota`).
3. Turn every failure into a `CkError`. For submits this matters most: raise `ApiError(..., definite=True)` only when
   you know the platform did not accept it. Anything unclear must stay `definite=False`, so ck checks before retrying.
4. Never retry a write inside the adapter.
5. Add it to `test_both_adapters_implement_the_adapter_interface` in `tests/test_adapter.py`, and give it its own
   tests with a fake HTTP layer (no network in tests).
6. Choosing an adapter: today `cli.make_context()` builds `KaggleAdapter()`. A second backend would add a setting
   in `ck.toml` that `make_context()` reads. Please open an issue first so we can agree on the setting's name.

## Tests and checks

```bash
pip install -e ".[dev]"
pytest && ruff check . && ruff format --check .
python scripts/smoke.py python -m compkeeper   # the README quick start + a real MCP stdio session
```

Tests never touch the network: they use `FakeAdapter` and invented data. `scripts/smoke.py` runs ck in empty
temporary folders with no Kaggle login, so it is safe anywhere. CI runs the tests on Windows, macOS and Linux with
Python 3.11 to 3.14, again with the oldest dependency versions `pyproject.toml` allows, and installs the built wheel
in a clean environment to run the smoke test.
