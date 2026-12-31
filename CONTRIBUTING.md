# Contributing

Thanks for helping. compkeeper stays small on purpose: few features, each one boringly reliable. New contributors are
welcome, and there are issues set aside for a first pull request.

Please follow the [Code of Conduct](CODE_OF_CONDUCT.md). For how the modules fit together and where to extend them,
see [ARCHITECTURE.md](ARCHITECTURE.md).

## Set up in five minutes

You need Python 3.11 or newer and git. You don't need a Kaggle account: the tests and `ck demo` use invented data.

```bash
git clone https://github.com/James-Liebel/compkeeper && cd compkeeper
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest && ruff check . && ruff format --check .
ck demo
```

If all tests pass and `ck demo` prints a status screen, you're set up.

Tests never touch the network: they use `FakeAdapter`. Please keep it that way, and use invented data only
(competition `example-comp`, made-up teams). Never put real submissions or leaderboards in fixtures.

## Rules of the road

- Plain code: short functions, plain-English names, no clever abstractions, no new dependencies without an issue first.
- Only `adapter.py` may import `kaggle`. A submit must never be retried unless Kaggle clearly refused it.
- Every refusal or error says what to do next (`fix`).
- Anything that can submit needs a test for the limit, the reserve and idempotency.
- A change to the store needs a new numbered migration (never edit a shipped one).
- New features need an issue from a real user first. See [ROADMAP.md](ROADMAP.md).

## Your first pull request

Issues labelled [`good first issue`](https://github.com/James-Liebel/compkeeper/labels/good%20first%20issue) are small
and don't touch the submit path, so you can't break anyone's slots with them. Issues labelled
[`help wanted`](https://github.com/James-Liebel/compkeeper/labels/help%20wanted) are bigger, and I'd like to talk
about the approach in the issue before you write code.

How I'd go about one:

1. Comment on the issue to claim it, and wait until it's assigned to you, so two people don't do the same work. I'll reply
   within 48 hours. Pull requests for an issue someone else has claimed are closed as duplicates. A claim with no pull
   request after 7 days goes back to the pool.
2. Run `ck demo` to see how the output looks today. `src/compkeeper/demo.py` builds the fake competition it uses,
   which is handy for trying changes without a Kaggle account.
3. Write the test first in `tests/`, using `FakeAdapter`. Look at a nearby test and copy its shape.
4. Keep the change small. One feature or fix per pull request is much easier to review.
5. Run the checks and open the pull request. The template asks what you changed and how you checked it.

If you get stuck, ask in the issue. A half-done pull request with a question is fine.

AI-assisted pull requests (Codex, Claude Code, Copilot, Cursor...) are welcome. You are still the author: run
`pytest`, `ruff check .` and `ruff format --check .` yourself before opening it, read the diff, and be ready to explain
any line. Pull requests that don't run, or change things the issue didn't ask for, are closed.

## Adding a new command

Every command has the same four pieces. Look at `log` as a small example and copy its shape.

1. **The logic** goes in `src/compkeeper/core.py` as a plain function that takes a `Context` and returns a `dict`.
   It doesn't print anything. If it needs Kaggle, it calls a method on `ctx.adapter`; if the adapter doesn't have
   one yet, add it to both `KaggleAdapter` and `FakeAdapter` in `adapter.py`.
2. **The text output** goes in `src/compkeeper/render.py`: a function that turns that dict into what a person reads.
3. **The CLI** goes in `src/compkeeper/cli.py`: one `add("name", "help text")` in `build_parser()`, plus a row in
   the `COMMANDS` table that names your core function and its render function. `--json` then works for free.
4. **The agent tool**, if agents should have it, goes in `build_tools()` in `src/compkeeper/mcp_server.py`. Read-only
   tools are easy. Anything that writes to Kaggle needs an issue first.

Then add tests (core behaviour with `FakeAdapter`, and the CLI in `tests/test_cli.py`), a row in the README's
command table, and a line under "Unreleased" in `CHANGELOG.md`. If the command writes anything to `.ck/state.db`,
that needs a new numbered migration in `store.py`.

## Pull request checklist

- [ ] `pytest`, `ruff check .` and `ruff format --check .` pass.
- [ ] New behaviour has a test that uses `FakeAdapter` and invented data. No network in tests.
- [ ] Errors and refusals say what to do next.
- [ ] If it can submit: tests for the daily limit, the reserve and idempotency.
- [ ] If the store changed: a new numbered migration.
- [ ] README and `CHANGELOG.md` updated if users will notice the change.
- [ ] No new dependencies, or there's an issue where we agreed on it.

## License

By contributing you agree your work is licensed under Apache-2.0 (section 5 of the licence); there is no CLA.
I aim to reply to new issues and pull requests within 48 hours.
