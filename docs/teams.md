# Using CompKeeper with a Team

When multiple teammates use the same Kaggle competition account, they share its daily submission limit. CompKeeper checks the current Kaggle submission count before submitting, helping the team avoid exceeding that limit.

## Reserve submission slots

Use the `reserve` setting in `ck.toml` to keep submission slots available for manual use.

For example:

```toml
reserve = 1
```

This tells CompKeeper to leave one daily submission slot unused by CompKeeper.

The reserve is configured locally in each `ck.toml`; it is not a centrally shared team-wide reserve. Agree on how each CompKeeper installation should use the available daily slots, and configure its reserve accordingly.

## Identify who submitted

Use the `--by` option with `ck submit` to record the teammate's name:

```bash
ck submit submission.csv -m "Baseline model" --by alice
```

For queued submissions, use:

```bash
ck fill --by alice
```

The submitter name is recorded in the local submission history.

## View submission history

Use `ck log` to see submission activity:

```bash
ck log
```

Filter the history by teammate:

```bash
ck log --by alice
```

Choose a consistent name for each teammate so their submissions are easy to identify.

## Important: Local submission history

CompKeeper stores its submission history in `.ck/state.db` inside the project folder.

Separate CompKeeper installations do not automatically share this history. Therefore, `ck log --by NAME` only filters the history available in the current local state database.

The shared Kaggle daily submission count and CompKeeper's local submission history are two different things.
