# Kaggle errors and what to do

One page per message or question people (and their agents) hit while running a Kaggle competition. Each says what
it means and how to fix it, with and without ck.

| Message or question | Page |
|---|---|
| 429 Too Many Requests / You have been rate limited | [429-too-many-requests.md](429-too-many-requests.md) |
| 401 Unauthorized | [401-unauthorized.md](401-unauthorized.md) |
| 403 Forbidden / you may need to accept its rules first | [403-forbidden-accept-rules.md](403-forbidden-accept-rules.md) |
| How many submissions do I have left today | [submissions-left-today.md](submissions-left-today.md) |
| What each line of `ck status` means | [../reading-ck-status.md](../reading-ck-status.md) |
| Daily submission limit reached | [../kaggle-daily-submission-limit.md](../kaggle-daily-submission-limit.md) |
| Maximum batch GPU session count of N reached | [maximum-batch-gpu-session-count.md](maximum-batch-gpu-session-count.md) |
| How much GPU quota do I have left | [gpu-quota-left.md](gpu-quota-left.md) |
| Notebook Threw Exception | [notebook-threw-exception.md](notebook-threw-exception.md) |
| Submission Scoring Error | [submission-scoring-error.md](submission-scoring-error.md) |
| Notebook stuck on Queued | [notebook-stuck-queued.md](notebook-stuck-queued.md) |
| The log is empty | [log-is-empty.md](log-is-empty.md) |
| Notebook stopped at the time limit | [notebook-timeout.md](notebook-timeout.md) |
| Notebook ran out of memory (CUDA out of memory or the session restarted) | [notebook-out-of-memory.md](notebook-out-of-memory.md) |
| A token or key printed in a notebook log | [secret-in-notebook-log.md](secret-in-notebook-log.md) |

## ck error ids

With `--json` (and in MCP tool errors) every ck error has a coarse `code`, a stable `id` from the list below, a
`message` and a `fix`. Some add `retry_after_s` (seconds until it makes sense to try again) or `settle_with` (the
command that finds out whether an interrupted submit went through). Agents should branch on `id` and do the `fix`.

```json
{"schema": "ck/1", "ok": false, "error": {"code": "limit", "id": "limit.daily", "exit": 4,
  "message": "Daily limit reached: 5 of 5 submissions used today.",
  "fix": "Wait for the reset at 00:00 UTC (in 6h 12m). Check with: ck status",
  "retry_after_s": 22320}}
```

| id | meaning |
|---|---|
| `usage` | A command or option was wrong. |
| `usage.no_config` | No ck.toml in this folder or above it. |
| `usage.exists` | ck.toml (or another file ck would write) already exists. |
| `usage.watch_running` | Another ck watch is already running for this folder. |
| `usage.queue_running` | Another ck queue run is already working on this folder's queue. |
| `config.bad` | ck.toml or user.toml has a wrong value. |
| `file.check` | The file failed the pre-submit check (missing, empty, outside the folder, wrong type or shape). |
| `notebook.not_finished` | The notebook version is still queued or running. |
| `notebook.failed` | The notebook version ended with an error or was cancelled. |
| `notebook.no_output` | The notebook version finished but didn't write the output file. |
| `notebook.missing` | Kaggle has no such notebook version (or you can't see it). |
| `notebook.folder` | A notebook folder can't be queued (kernel-metadata.json or its code file is wrong). |
| `submit.off` | allow_submit = false in ck.toml (ck also won't push notebooks then). |
| `submit.closed` | The competition takes no more submissions. |
| `submit.busy` | Another ck is submitting or watching right now (a lock is held). |
| `submit.unclear` | An earlier submit was interrupted; settle it first. |
| `auth` | A login problem. |
| `auth.missing` | No Kaggle login found. |
| `auth.rejected` | Kaggle didn't accept the login (HTTP 401). |
| `auth.forbidden` | Kaggle refused (HTTP 403): usually not joined or rules not accepted. |
| `auth.not_joined` | You haven't joined the competition or accepted its rules. |
| `limit` | A limit stops this. |
| `limit.daily` | The daily submission limit is reached. |
| `limit.reserve` | Only the slots you reserved are left. |
| `limit.lifetime` | The competition's lifetime submission cap is reached. |
| `limit.yours` | Your own daily cap (daily_submissions in user.toml) is reached. |
| `api` | Kaggle or the network failed. |
| `api.rate_limited` | Kaggle said too many requests (HTTP 429). See retry_after_s. |
| `api.unreachable` | Kaggle didn't answer. A submit may have gone through: see settle_with. |
| `api.not_found` | Kaggle couldn't find that competition, notebook or competition name. |
| `api.rejected` | Kaggle refused the request (another HTTP 4xx). |
| `api.package` | The installed kaggle package doesn't match what ck expects. |
| `offline` | CK_OFFLINE=1 is set, so ck won't call Kaggle. |
| `service.unsupported` | ck can't set up a background check on this system. |
| `service.failed` | The system scheduler refused the change. |

Missing a message you hit? Open an issue with the exact text: https://github.com/James-Liebel/compkeeper/issues
