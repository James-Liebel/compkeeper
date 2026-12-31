# Run ck on a schedule

## Watching: `ck service`

`ck service install --yes` sets up `ck watch --once` every 10 minutes with your system's own scheduler: a Task
Scheduler task on Windows (run with pythonw, so no window), a launchd agent on macOS, or a systemd user timer on
Linux. It's for your user only and needs no admin rights. Without `--yes` it only prints the plan.

```
ck service install          # the plan: which file it writes and which command it runs
ck service install --yes
ck service status           # installed or not, the last check, the end of .ck/service.log
ck service uninstall --yes
```

Each check reads Kaggle a few times at most and sends the alerts your [watch] settings ask for. Change how often
with `interval = "15m"` under `[watch]` in ck.toml or user.toml, then install again.

## Daily jobs: cron or Task Scheduler

`ck fill` and `ck lb snap` aren't part of `ck service`, because `ck fill --yes` sends submissions and that should be
your own choice. Let your computer run them every day. All of them are safe to run twice.

## Linux / macOS (cron)

`crontab -e`, then (adjust the path; times are your computer's local time):

```cron
5 0 * * *  cd /path/to/my-comp && ck lb snap
30 0 * * * cd /path/to/my-comp && ck fill --yes --by cron
0 12 * * * cd /path/to/my-comp && ck subs --sync
```

Kaggle's daily count resets at 00:00 UTC, so schedule `ck fill` a little after that in UTC. Run `ck fill` (no `--yes`)
by hand for a week first and read the plan.

## Windows (Task Scheduler)

```powershell
schtasks /Create /SC DAILY /ST 19:05 /TN "ck lb snap" /TR "cmd /c cd /d C:\path\to\my-comp && ck lb snap"
```

Use the same pattern for `ck fill --yes --by scheduler`.

## GitHub Actions (daily `ck lb snap`)

If your competition folder is a GitHub repo, Actions can take the daily leaderboard snapshot for you. Add your Kaggle API token as a repository secret named `KAGGLE_API_TOKEN` (Settings, then Secrets and variables, then Actions), and save this as `.github/workflows/ck-lb-snap.yml`:

```yaml
name: ck lb snap
on:
  schedule:
    - cron: "5 0 * * *" # daily at 00:05 UTC, just after the daily reset
  workflow_dispatch:
permissions:
  contents: write
jobs:
  snap:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install compkeeper
      - run: ck lb snap
        env:
          KAGGLE_API_TOKEN: ${{ secrets.KAGGLE_API_TOKEN }}
      - name: Commit the snapshot
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "github-actions[bot]@users.noreply.github.com"
          git add -A
          git diff --cached --quiet || git commit -m "ck lb snap"
          git push
```

The snapshot is safe to run twice, so an extra manual run from the Actions tab does no harm. Keep `ck fill` on your own machine: it sends submissions, and that stays your choice.
