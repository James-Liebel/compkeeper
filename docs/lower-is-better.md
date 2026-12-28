# Lower is better: log loss, RMSE, MAE

Most Kaggle leaderboards put the highest score first, and cost metrics work the other way: the smallest log loss, RMSE or
MAE wins. ck does not assume higher is better when nothing says otherwise; when the metric name, the rules page and the
leaderboard order all fail to settle it, ck reports `unknown`. ck still needs the direction before it reads gaps, names a
best submission or suggests final picks, so a metric it cannot place needs the `[profile]` line below.

## A ck.toml for a lower-is-better competition

```toml
competition = "your-competition"   # the slug from the competition URL; ck init writes this line

[profile]
direction = "lower"          # this score is a cost: smaller is better
```

`[profile]` only corrects what ck detected, so all other settings can stay at their defaults. The value may be
`"higher"`, `"lower"` or `"unknown"`.

## What changes

With `direction = "lower"`, every "best" means the lowest score (`ck subs`, `ck recap`, `ck watch`), `ck picks`
suggests the submission with the smallest mean, and the gap in `ck lb history` is positive when the team above you has
the better (lower) score.

## Check what ck detected, and what the override did

`ck profile` shows the direction ck is using and where it came from. With the file above, the `scores` row says
`(ck.toml)` because your setting wins:

```text
$ ck profile
your-competition: Your Competition
  kind             file upload                                        (api)
  scores           lower is better                                    (ck.toml)
  ...
```

Without the override the source is `api` (a metric name such as "Log Loss", "RMSE" or "Mean Squared Error"), `page`
(an explicit "lower is better" sentence in the rules), `leaderboard` (the order of the saved rows) or `default`. When
ck cannot tell, it reports `unknown`: gaps become plain distances and `ck picks` refuses instead of guessing, so add the
`[profile]` line above.
