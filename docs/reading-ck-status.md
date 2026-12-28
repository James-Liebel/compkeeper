# Reading ck status

Run `ck demo` to try the status screen with invented data, without a Kaggle account. Here is its output for the status part of the demo (the dates vary):

```text
DEMO: invented competition 'example-comp'. No Kaggle account is used.

$ ck status
Competition: example-comp
Submissions today: 3 of 5 used (reserve 1)
Slots ck can use now: 1
Daily count resets at 00:00 UTC (2026-12-29 00:00 UTC), in 21h 00m
Scores still pending: 1
GPU quota left: 22.5h of 30.0h   TPU: 20.0h of 20.0h   (refreshes 2026-12-30 01:00 UTC)
Last leaderboard snapshot: 1h 00m ago
```

What each line means:

- **Competition:** the configured competition slug.
- **Submissions today:** Kaggle's reported count for the current UTC day and its daily limit; all accepted submissions count toward the limit, including ones still scoring, regardless of whether you sent them with ck or elsewhere.
- **Slots ck can use now:** the smaller of the remaining daily slots after your reserve and the slots Kaggle currently allows (never less than zero).
- **Daily count resets:** midnight UTC, with the reset time in your configured display time zone and a countdown; the time zone never changes the UTC day boundary.
- **Scores still pending:** the number of returned submissions whose outcome is still pending, so the score may not be available yet.
- **GPU quota left / TPU:** unused notebook compute hours out of each reported allowance, with the refresh time when Kaggle provides it; these are separate from submission slots.
- **Last leaderboard snapshot:** how long ago ck saved the latest leaderboard snapshot for this competition locally.

Use `ck subs` to see individual submission outcomes and available public/private scores (a dash means no score); `ck subs --sync` also records newly finished outcomes in ck's local history. A pending submission is not a free slot or a failed submission to send again.

See the [README](../README.md) for the other commands.
