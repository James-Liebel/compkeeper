# Roadmap

Direction, not promises. New features need a real issue from a real user.

## v0.1
Guarded submit and fill, leaderboard history, status, MCP, JSON.

## v0.2
Works with any competition (`ck profile`), `ck watch`, `ck recap`, `ck picks`, the notebook commit check, Parquet
and zipped sample checks, late submissions.

## v0.3 (this release)
Notebook runs (`ck kernels`), quota (`ck quota`), the monitor (`ck watch`, MCP `get_monitor_state`), `ck service`,
`ck doctor`, user.toml, error ids, the demo folder, the AGENTS.md note and the Claude Code plugins.

## v0.4 candidates
- More pages for common Kaggle questions ([#8](https://github.com/James-Liebel/compkeeper/issues/8)) and a `ck demo` recording ([#9](https://github.com/James-Liebel/compkeeper/issues/9)).
- Pre-push checks for notebooks (accelerator, internet off, data sources), from the kernel metadata ck already reads.
- Several competitions in one project.
- Submitting to simulation competitions (ratings are read today; sending agents needs real-world testing first).
- A shareable end-of-competition summary of your score and rank curve ([#5](https://github.com/James-Liebel/compkeeper/issues/5)).

## Not planned
Web dashboard, model or ML code, scraping, multiple accounts, anything that submits on its own judgment of what is
best. (`ck picks` only suggests; you choose on Kaggle.)
