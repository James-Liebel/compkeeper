# Is compkeeper safe?

This page explains, in plain words, what `ck` can and cannot do to your Kaggle account, and how to check each claim.

## What ck can do to your account

- **Read:** your submissions and scores, your current final picks, the public leaderboard, your competition limits,
  your GPU/TPU quota, the competition's details, pages (rules, evaluation) and data file list, its sample submission,
  for code competitions the status and output file names of the notebook version you are about to submit, and for
  `ck kernels` your notebooks' list, status, logs and output files.
- **Write (two things):** submit a file or a notebook version to the competition you named in `ck.toml`, and only
  when you (or your agent) pass `--yes` / `confirm=true`, and only if `allow_submit = true`. An agent can only send files
  that are inside your project folder and have the right file type, so keep private files out of that folder.
  And, only while you run `ck queue run --yes` (and `allow_submit = true`), push a new version of a notebook you
  queued with `ck queue add`: the copy of its `kernel-metadata.json` and code file that ck saved in `.ck/queue/`,
  like `kaggle kernels push`. Agents can add to the queue, but no MCP tool pushes. A push is never retried blindly:
  when Kaggle's answer is unclear, ck looks for the new version before pushing again.
- **Optional, off by default:** if you put a `webhook` address in the `[watch]` table of `ck.toml`, `ck watch` posts a
  one-line result there (for example "Scored: 'lgbm v3' public 0.81"). Nothing else is sent. The address is never
  printed, logged or stored outside the settings file. The MCP tools never post.
- **Downloads your own notebook outputs:** when a tracked notebook run ends, `ck kernels` saves its log and the output
  files matching `[kernels] fetch` (200 MB at most per run) from the https links Kaggle's own output listing gives.
  Before anything is saved or printed, ck masks detected tokens and keys: Kaggle tokens (`KGAT_...`) and
  `kaggle.json` keys, Hugging Face, OpenAI, Anthropic, GitHub, AWS, Google, Slack and webhook URLs, Bearer authorization
  headers with tokens of 12 or more characters, and any `NAME_KEY`, `NAME_TOKEN`, `NAME_SECRET` or `NAME_PASSWORD` set
  to a value of 16 or more characters (like `KAGGLE_KEY=...` from `!env`), in the log and in
  [supported text outputs](docs/errors/secret-in-notebook-log.md) (including CSV files, up to 5 MiB). Other files are
  saved as they are. An output name with a drive, a colon, a share, `..`,
  an absolute path or a reserved device name is skipped, and the final path must be inside `.ck/kernels`.
- **Your scheduler, if you ask:** `ck service install --yes` adds one task for your user (Task Scheduler, launchd or
  systemd `--user`) that runs `ck watch --once`. Without `--yes` it only prints the plan. It never needs admin
  rights and never replaces a file or task it didn't make.

## What ck cannot do

It cannot delete anything, cancel a notebook run, push a notebook you didn't queue, change your profile, join competitions, publish notebooks,
or touch other competitions. It has no code for those. It never reads, stores or sends your API token: login belongs
to the official `kaggle` package. It has no telemetry and makes no network calls except through that package, the
optional webhook and the notebook output downloads above.

## The guards, and the test that proves each one

| Guard | What it means | Tests (in `tests/`) |
|---|---|---|
| Daily limit | The limit comes from Kaggle, not a constant. Never exceeded. | `test_refuses_when_daily_limit_reached`, `test_limit_comes_from_the_api_not_a_constant` |
| Live re-check | The used count is read from Kaggle again right before each submit, so a second agent or a web submit can't be raced. | `test_limit_is_rechecked_live_right_before_sending`, `test_fill_stops_cleanly_when_slots_vanish` |
| Reserve | `reserve = N` slots are never used. | `test_refuses_when_only_reserve_left`, `test_allows_when_slot_beyond_reserve`, `test_fill_uses_only_free_slots_and_keeps_reserve` |
| No double submit | A submission is identified by what it is (the file's contents, or notebook + version), the same for `ck submit` and `ck fill`. A re-run, a retry or a crash can't send it twice. | `test_same_file_and_message_is_sent_once`, `test_same_content_with_a_new_message_is_still_the_same_submission`, `test_submit_and_fill_share_one_idempotency_namespace`, `test_same_content_on_two_queue_lines_is_sent_once`, `test_normal_lines_send_content_once_daily_lines_repeat_each_utc_day`, `test_crash_after_kaggle_accepted_never_double_submits`, `test_fill_rerun_and_crash_do_not_double_submit` |
| Lost replies | If a submit times out or the connection drops, ck cannot know if Kaggle took it. It stays pending and is matched against your Kaggle submissions list. Only an HTTP 4xx answer or the official package's "upload failed" message counts as definite and is retried at once. Anything else, including a cut-short or unreadable reply (a `ValueError` or JSON error), could mean Kaggle did process the submit, so it stays pending. Notebook names and versions are checked before the call, so a local input error never reaches this path. A pending submit is released after 30 minutes only if Kaggle lists no new submission of any description between 10 minutes before and 30 minutes after it; otherwise ck keeps it pending and asks you to look. If one Kaggle submission could settle two pending attempts with the same message, ck settles one, logs it, and `ck log` shows it as unclear. | `test_lost_reply_never_double_submits`, `test_unknown_outcome_that_never_reached_kaggle_is_released_after_30_minutes`, `test_definite_rejection_can_be_retried`, `test_http_errors_are_definite_only_for_4xx`, `test_real_adapter_treats_upload_failure_as_definite_and_trusts_ref`, `test_crash_before_kaggle_confirmed_asks_instead_of_guessing`, `test_cut_short_replies_and_value_errors_are_not_definite`, `test_matching_ignores_whitespace_and_tolerates_a_fast_pc_clock`, `test_unrelated_new_submission_in_the_window_blocks_the_release`, `test_nothing_new_in_the_window_still_releases_after_30_minutes`, `test_one_kaggle_submission_cannot_settle_two_pending_keys`, `test_submission_message_is_stored_trimmed` |
| One at a time | A lock file (`.ck/submit.lock`) means two ck runs can't check, claim and send at the same moment. | `test_two_ck_processes_cannot_submit_at_once`, `test_submit_holds_the_lock_while_sending` |
| File check | The file must exist, not be empty, have an allowed file type, and match the sample submission's columns (any order, any case) and row count. ck finds the sample under any name (`gender_submission.csv`, `SampleSubmissionStage2.csv`, a nested folder) across every page of the file list, and compares CSV, zipped CSV, gzipped CSV and Parquet files. When there is no single sample to compare (none, several, or a folder of agent files), only the type is checked and the result says so: no false refusals. | `test_wrong_columns_refused`, `test_wrong_row_count_refused`, `test_missing_and_empty_files_refused`, `test_columns_are_compared_as_sets_ignoring_case`, `test_only_the_sample_file_type_is_allowed`, `test_file_for_a_code_competition_is_refused`, `test_huge_cells_and_big_files_are_counted_without_error`, `test_sample_can_be_refreshed`, `test_sample_found_under_any_name_and_compared`, `test_wrong_shape_is_still_blocked_where_a_sample_exists`, `test_zipped_and_gzipped_csv_are_compared_with_a_csv_sample`, `test_parquet_sample_compares_columns_and_rows`, `test_folder_sample_accepts_an_agent_file_without_a_false_refusal`, `test_two_sample_files_check_only_the_type_until_one_is_chosen` |
| Notebook commit check | Before a notebook is submitted (`ck submit -k`, `ck fill`, MCP), the saved version must have finished without an error and written the output file. Running, failed, cancelled or missing versions, and versions that wrote a different file, are refused with a fix. Where the competition scores through its own API there is no output file to check. `check_notebook = false` in `ck.toml` turns it off. | `test_notebook_commit_check_blocks_unfinished_failed_or_missing_output`, `test_finished_notebook_with_its_output_is_sent`, `test_fill_skips_a_failed_notebook_and_sends_the_good_one`, `test_api_scored_competitions_skip_the_output_check`, `test_check_can_be_turned_off_and_unknown_runs_only_note` |
| Late submissions | After the final deadline ck sends only while Kaggle still takes submissions, uses the allowance Kaggle reports, and labels the plan and result "late" (scored, not ranked). Once Kaggle turns submissions off, ck refuses. | `test_late_submission_allowed_and_labelled_when_kaggle_still_scores`, `test_late_phase_uses_kaggles_live_allowance`, `test_not_joined_closed_and_zero_allowance_get_clear_messages` |
| Lifetime cap | Competitions that cap the total number of submissions get their own message (the cap does not reset at midnight). | `test_lifetime_cap_gets_its_own_message` |
| Only your project files | Files must be inside the project folder (people can pass `--allow-outside`; agents and queue lines never can), paths are resolved against the project folder, and Kaggle credential files are always refused. | `test_credentials_files_and_outside_files_are_refused`, `test_relative_paths_for_agents_and_queues_use_the_project_folder_not_cwd`, `test_queue_cannot_point_outside_the_project`, `test_queue_files_are_found_in_the_project_folder_even_when_run_from_elsewhere`, `test_mcp_cannot_submit_outside_the_project_or_credentials`, `test_cli_blocks_outside_files_unless_a_person_allows_it` |
| Plan first | Without `--yes` / `confirm=true`, nothing is sent. | `test_plan_without_confirm_sends_nothing`, `test_submit_dry_run_then_yes`, `test_tools_exist_and_submit_is_two_step` |
| Read-only mode | `allow_submit = false` blocks every send, from the CLI and from agents. It must be a real `true`/`false`, so `"false"` in quotes is an error, not "on". | `test_allow_submit_false_refuses_but_plans`, `test_mcp_cannot_submit_when_allow_submit_false`, `test_allow_submit_must_be_a_real_boolean` |
| Daily reset | The count resets at 00:00 UTC, exactly like Kaggle's. | `test_count_resets_at_the_utc_day_boundary` |
| Clear refusals | Not joined, competition closed, or no allowance each get their own message and fix. | `test_not_joined_closed_and_zero_allowance_get_clear_messages`, `test_message_is_required_and_code_needs_version` |
| Everything logged | Who (`--by` or the agent name), what, when, and the result, including unclear outcomes. See it with `ck log`. | `test_log_shows_who_what_result`, `test_log_shows_unclear_outcomes_clearly_labelled` |
| Notebook re-runs | The same notebook version is the same submission unless you ask (`--again` / `again=true` / a `daily` line). All other guards still apply. | `test_notebook_rerun_needs_again`, `test_mcp_submit_again_reruns_a_notebook_but_other_guards_still_apply` |
| Clean MCP stream | Anything the `kaggle` package prints goes to stderr, so it can't corrupt the MCP messages or `--json` output on stdout. kaggle also gets a stand-in stdin, so its `exit()` without a login can't close the MCP stream. A real stdio session is tested end to end. | `test_adapter_calls_never_write_to_stdout`, `test_no_login_gives_one_clear_message_and_nothing_on_stdout`, `test_kaggle_exit_without_login_does_not_close_stdin`, `test_quick_start_and_mcp_stdio_session_work_for_a_new_user` |
| No secrets, one network door | Only `adapter.py` imports `kaggle` or touches the network. While every command runs, any attempt to open a Kaggle credentials file fails the test. | `test_only_the_adapter_imports_kaggle`, `test_ck_never_reads_credentials_while_running_every_command`, `test_ck_reads_only_its_own_environment_variables`, `test_no_network_libraries_outside_the_adapter` |
| Push queue | `ck queue run` pushes only queued copies, only with `--yes` and `allow_submit = true`, one runner per folder. A "sessions full" refusal makes the job wait, not fail. An unclear push is settled by looking for the new version, never by pushing again at once. No cancel, delete or submit code. Folders outside the project, in `~/.kaggle`, or with a `code_file` outside the folder are refused. | `test_dry_run_pushes_nothing`, `test_refused_for_full_sessions_waits_and_learns_the_cap`, `test_unclear_push_is_settled_by_looking_not_by_pushing_again`, `test_only_one_runner_per_folder`, `test_read_only_project_never_pushes`, `test_folder_checks_refuse_outside_and_escaping_code_files`, `test_queue_never_cancels_deletes_or_submits` |
| Kernels are read-only | `ck kernels` only reads status, logs and outputs; there is no cancel, delete or push code. Output downloads stay inside the run's folder and under the size cap. | `test_kernels_never_cancel_delete_or_push`, `test_a_run_goes_queued_running_complete_and_is_fetched_once` |
| Secrets masked | In a notebook's log and its text outputs ck masks tokens and keys: Kaggle tokens (`KGAT_...`) and `kaggle.json` keys, Hugging Face, OpenAI, Anthropic, GitHub, AWS, Google, Slack and webhook URLs, Bearer authorization headers with tokens of 12 or more characters, and any `NAME_KEY`, `NAME_TOKEN`, `NAME_SECRET` or `NAME_PASSWORD` set to a value of 16 or more characters (like `KAGGLE_KEY=...` from `!env`), in what it saves, alerts and prints. | `test_failed_run_alert_has_the_reason_and_the_last_lines_with_secrets_masked`, `test_scan_reads_plain_text_and_json_lines_and_masks_many_kinds`, `test_env_style_keys_are_masked_and_raise_a_secret_alert`, `test_text_outputs_are_masked_too`, `test_bearer_headers_are_masked_and_reported`, `test_short_bearer_placeholders_do_not_raise_secret_alerts`, `test_multiline_key_is_reported_and_masked_in_saved_outputs`, `test_csv_text_outputs_are_also_scanned` |
| Output paths stay put | An output name that would land outside the run's folder on Windows or POSIX (drive, colon, share, `..`, absolute, reserved name) is skipped. | `test_output_names_that_would_leave_the_run_folder_are_skipped` |
| Scheduler, user scope | `ck service` writes only user-scope files, shows a plan (with each file's contents and hash) without `--yes`, and refuses to replace a file it didn't write. The competition name must be a Kaggle name and paths are escaped for each scheduler, so ck.toml can't add lines to a unit file. Tests never touch the real scheduler. | `test_plan_without_yes_changes_nothing`, `test_windows_task_is_user_scope_windowless_and_marked`, `test_never_replaces_a_file_it_did_not_write`, `test_a_hostile_competition_name_never_reaches_a_unit_file`, `test_folder_paths_are_escaped_for_each_scheduler` |
| Webhook stays private | The only other network call is the opt-in webhook: https only, never raises, and the address never appears in output or in `.ck/`. Desktop messages are passed as an argument or on stdin, never pasted into a script. | `test_the_only_other_network_calls_are_the_webhook_and_notebook_outputs`, `test_cli_watch_once_prints_and_posts_to_the_webhook_without_logging_it`, `test_webhook_refuses_plain_http_and_never_raises`, `test_desktop_message_is_never_pasted_into_a_script` |

Writes are never retried automatically, because a retry could double-submit. Reads are retried a few times with
waiting, and calls are spaced out so ck stays within Kaggle's rate limits.

Re-running the same notebook version is a new submission (scores vary by host): use `--again` / `again=true`, or a `daily` queue line.

## Where your data is stored, and how to delete it

In the `.ck/` folder next to `ck.toml`: `state.db` (leaderboard snapshots, quota snapshots, an event log, submit keys,
the competition facts `ck profile` is built from, notebook runs and the monitor's saved state), a cached copy of the
sample submission's shape, `submit.lock`, `watch.lock` and `queue.lock`, fetched notebook logs and outputs in
`kernels/`, copies of queued notebooks in `queue/`, and
`service.log` if you use `ck service`. Your user.toml is in your config folder (`ck config` shows where). Nothing is sent anywhere. Run `ck export` to copy it out, and delete
the `.ck` folder to erase it. Add `.ck/` to `.gitignore` if your project is a git repo.

## Read-only mode

Put `allow_submit = false` in `ck.toml`. Then ck only reads and shows plans. You can also keep some slots free for
yourself with `reserve = 2`.

## How to verify a release

- Releases are built by GitHub Actions and uploaded with PyPI Trusted Publishing: there is no PyPI token on anyone's
  laptop. Each release has build provenance attestations: on PyPI, open the file list and look for the provenance
  badge, or run `gh attestation verify <file> --repo James-Liebel/compkeeper`.
- Compare the version with the tag and [CHANGELOG.md](CHANGELOG.md).
- The code is small (about 7,500 lines): read `adapter.py` (the only network door) and `core.py` (the guards).
- Found a problem? See [SECURITY.md](SECURITY.md).
