# Kaggle leaderboard history

Kaggle only shows the current leaderboard, so yesterday's rank and score are gone unless you saved them. compkeeper keeps that history for you: `ck lb snap` saves a snapshot of the leaderboard, and `ck lb history` shows your rank and score over time, plus the gap to #1 and to rank N (`--top`, default 10).

```bash
ck lb snap
ck lb history --top 5
```

Run `ck lb snap` when you check the board; `ck recap` also saves a snapshot each time you run it. `ck lb history` then shows one row per snapshot, so you can see how your rank and score have moved.

To try it without an account, run `ck demo`: it uses invented data and nothing is sent anywhere.

Back to the [README](../README.md).
