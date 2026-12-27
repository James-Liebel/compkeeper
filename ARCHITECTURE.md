# How compkeeper is built

compkeeper is about 2,600 lines of plain Python. There are three front ends (the `ck` command, the MCP server and
`import compkeeper`), one layer of logic and guards, and one module that talks to Kaggle. If you read `core.py` and
`adapter.py` you've read the parts that matter.

```text
 ck (cli.py)      MCP server (mcp_server.py)      your Python code
        \                  |                          /
         `------------  core.py  --------------------'      the commands and every guard
                     /     |      \
            adapter.py  store.py  lock.py, queue.py, config.py
          (only door    (.ck/state.db,
           to Kaggle)    migrations)
```

## Module map

| File | What it does |
|---|---|
| `cli.py` | Parses arguments, calls `core`, prints. The `COMMANDS` table maps each command to its core call and its text renderer. Never prompts. |
| `mcp_server.py` | The same commands as MCP tools for agents. `build_tools()` holds the tool functions and their docs, `build_server()` registers them, `serve()` runs stdio. `CLI_COMMAND` maps each tool to its `ck` command. |
| `core.py` | The commands as plain functions: each takes a `Context` (settings, adapter, store, clock) and returns a dict. All the submit guards live here. Nothing here prints. |
| `adapter.py` | The only module that imports `kaggle` or reaches the network. `Adapter` is the interface (a `typing.Protocol`); `KaggleAdapter` is the real one; `FakeAdapter` is the offline one used by tests and `ck demo`. Turns every Kaggle failure into a `CkError` with a fix. |
| `store.py` | The SQLite file `.ck/state.db`: leaderboard and quota snapshots, an append-only event log, and `submit_keys`, the ledger that stops double submits. Schema changes are numbered migrations. |
| `lock.py` | A cross-process file lock (`.ck/submit.lock`) so only one ck can check, claim and send at a time. Standard library only, works on Windows, macOS and Linux. |
| `queue.py` | Parses the `ck fill` queue file. |
| `config.py` | Reads `ck.toml`, found by walking up from `--dir` (or the current folder). |
| `render.py` | Turns result dicts into the text people read. `--json` skips it and prints the dict. |
| `errors.py` | `CkError` and its kinds. Each maps to an exit code and carries a `fix`. |
| `timeutil.py` | Everything is stored in UTC; display zones are applied only when printing. |
| `demo.py` | Builds the invented competition behind `ck demo`. |

## What happens in a guarded submit

`ck submit preds.csv -m "v3" --yes` and the MCP call `submit(message="v3", file="preds.csv", confirm=true)` run the
same path, `core.submit()`:

1. **Read the request.** A message is required. Notebooks must look like `owner/name` with a version of 1 or more.
2. **Read-only switch.** With `allow_submit = false` in `ck.toml`, stop here.
3. **Take the lock** (`.ck/submit.lock`). A second ck waits, then gives up with a clear message.
4. **Check the file** (`check_file`): it exists, isn't empty, is inside the project folder (people can pass
   `--allow-outside`, agents never can), isn't a Kaggle credentials file, and matches the sample submission's type,
   columns and row count.
5. **Count the slots** live from Kaggle (`_live_slots`): used today, the daily limit, minus `reserve`.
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
  ck never opens credential files; the `kaggle` package does the login.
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
4. `mcp_server.py` (if agents should have it): add a tool function in `build_tools()` with a full docstring (purpose,
   when to use it, what it returns, an example) and an `Annotated[..., Field(description=...)]` for each parameter.
   Add it to the returned tuple, `CLI_COMMAND` and `HINTS`. `tests/test_mcp.py` fails if any of that is missing.
   Anything that writes to Kaggle needs an issue first.
5. Tests: core behaviour with `FakeAdapter` (copy a nearby test), the CLI in `tests/test_cli.py`. If it can submit,
   test the daily limit, the reserve and idempotency.
6. If it stores something, add a numbered migration in `store.py`.

## How to add a backend (another adapter)

The guards in `core.py` only see the `Adapter` interface, so another platform, or a different way of reaching Kaggle,
is a new adapter class.

1. In `adapter.py`, read the `Adapter` protocol: `comp_info`, `limits`, `submissions`, `leaderboard`, `quota`,
   `sample`, `sample_extension`, `submit_file`, `submit_code`. Each returns the small dataclasses at the top of the
   file (`CompInfo`, `Limits`, `Submission`, `LbRow`, `Sample`, `Quota`).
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
