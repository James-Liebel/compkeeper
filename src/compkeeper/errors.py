# Copyright 2026 James Liebel
# Licensed under the Apache License, Version 2.0. See LICENSE.
"""Errors that always say what to do next, and the exit code they map to.

Every error has a coarse `code` (usage, auth, limit, api: the same since 0.1) and a fine `id` such as
`limit.daily`. Agents branch on `id`. An id never changes meaning once released; new ones are only added.
`IDS` lists them all, and docs/errors/README.md explains each one (a test keeps the two in step).
"""

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_AUTH = 3
EXIT_LIMIT = 4
EXIT_API = 5

IDS = {
    "usage": "A command or option was wrong.",
    "usage.no_config": "No ck.toml in this folder or above it.",
    "usage.exists": "ck.toml (or another file ck would write) already exists.",
    "usage.watch_running": "Another ck watch is already running for this folder.",
    "usage.queue_running": "Another ck queue run is already working on this folder's queue.",
    "config.bad": "ck.toml or user.toml has a wrong value.",
    "file.check": "The file failed the pre-submit check (missing, empty, outside the folder, wrong type or shape).",
    "notebook.not_finished": "The notebook version is still queued or running.",
    "notebook.failed": "The notebook version ended with an error or was cancelled.",
    "notebook.no_output": "The notebook version finished but didn't write the output file.",
    "notebook.missing": "Kaggle has no such notebook version (or you can't see it).",
    "notebook.folder": "A notebook folder can't be queued (kernel-metadata.json or its code file is wrong).",
    "submit.off": "allow_submit = false in ck.toml (ck also won't push notebooks then).",
    "submit.closed": "The competition takes no more submissions.",
    "submit.busy": "Another ck is submitting or watching right now (a lock is held).",
    "submit.unclear": "An earlier submit was interrupted; settle it first.",
    "auth": "A login problem.",
    "auth.missing": "No Kaggle login found.",
    "auth.rejected": "Kaggle didn't accept the login (HTTP 401).",
    "auth.forbidden": "Kaggle refused (HTTP 403): usually not joined or rules not accepted.",
    "auth.not_joined": "You haven't joined the competition or accepted its rules.",
    "limit": "A limit stops this.",
    "limit.daily": "The daily submission limit is reached.",
    "limit.reserve": "Only the slots you reserved are left.",
    "limit.lifetime": "The competition's lifetime submission cap is reached.",
    "limit.yours": "Your own daily cap (daily_submissions in user.toml) is reached.",
    "api": "Kaggle or the network failed.",
    "api.rate_limited": "Kaggle said too many requests (HTTP 429). See retry_after_s.",
    "api.unreachable": "Kaggle didn't answer. A submit may have gone through: see settle_with.",
    "api.not_found": "Kaggle couldn't find that competition, notebook or competition name.",
    "api.rejected": "Kaggle refused the request (another HTTP 4xx).",
    "api.package": "The installed kaggle package doesn't match what ck expects.",
    "offline": "CK_OFFLINE=1 is set, so ck won't call Kaggle.",
    "service.unsupported": "ck can't set up a background check on this system.",
    "service.failed": "The system scheduler refused the change.",
}


class CkError(Exception):
    """Base error. `fix` is the command or action that resolves it."""

    exit_code = EXIT_USAGE
    code = "usage"
    id = "usage"
    # True when we KNOW Kaggle did not accept a submit. Only then may a submit be retried.
    definite = True

    def __init__(self, message: str, fix: str = "", id: str | None = None, **extra):
        super().__init__(message)
        self.message = message
        self.fix = fix
        if id is not None:
            self.id = id
        self.extra = extra  # e.g. retry_after_s, settle_with

    def __str__(self) -> str:
        return self.message + (f"\n  Fix: {self.fix}" if self.fix else "")

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "id": self.id,
            "exit": self.exit_code,
            "message": self.message,
            "fix": self.fix,
            **self.extra,
        }


class UsageError(CkError):
    exit_code = EXIT_USAGE
    code = "usage"
    id = "usage"


class AuthError(CkError):
    """Not logged in to Kaggle, or has not joined the competition."""

    exit_code = EXIT_AUTH
    code = "auth"
    id = "auth"


class LimitError(CkError):
    """Daily submission limit (or the reserve) reached."""

    exit_code = EXIT_LIMIT
    code = "limit"
    id = "limit"


class ApiError(CkError):
    """Kaggle (or the network) failed."""

    exit_code = EXIT_API
    code = "api"
    id = "api"

    def __init__(
        self,
        message: str,
        fix: str = "",
        definite: bool = False,
        status: int | None = None,
        id: str | None = None,
        **extra,
    ):
        super().__init__(message, fix, id, **extra)
        self.status = status  # HTTP status when there was one
        self.definite = definite  # False: timeout / connection / 5xx, so Kaggle may have accepted it
