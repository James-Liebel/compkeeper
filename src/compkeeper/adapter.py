# Copyright 2026 James Liebel
# Licensed under the Apache License, Version 2.0. See LICENSE.
"""The ONLY module that talks to the official `kaggle` package.

It returns our own small dataclasses, spaces out calls, retries transient
failures, and turns every failure into a CkError that names the fix.
compkeeper is an independent tool that works with Kaggle; it is not made or
endorsed by Kaggle.
"""

from __future__ import annotations

import contextlib
import csv
import io
import re
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from .errors import ApiError, AuthError, UsageError
from .timeutil import as_utc, utc_day, utcnow

MIN_KAGGLE_VERSION = "2.2.6"  # first release with submission limits, quota and the leaderboard `public` flag
ISSUES = "https://github.com/James-Liebel/compkeeper/issues"
LOGIN_FIX = (
    "Run: kaggle auth login. Or make an API token at https://www.kaggle.com/settings/api and save it to "
    "~/.kaggle/access_token, or set KAGGLE_API_TOKEN. Older kaggle.json files and KAGGLE_USERNAME + KAGGLE_KEY "
    "also work. ck never reads these itself: the official kaggle package does the login."
)
_KAGGLE_LOGIN_HELP = "Authentication required to call the Kaggle API."  # first line of kaggle's generic help


def _version_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", text)[:3])


def _check_kaggle_version(version_of=None) -> None:
    """A clear message instead of a confusing crash when an older kaggle package is installed."""
    from importlib import metadata

    try:
        have = (version_of or metadata.version)("kaggle")
    except metadata.PackageNotFoundError:
        return  # the import below reports it
    if _version_tuple(have) < _version_tuple(MIN_KAGGLE_VERSION):
        raise UsageError(
            f"compkeeper needs the kaggle package {MIN_KAGGLE_VERSION} or newer; you have {have}.",
            f'Run: pip install -U "kaggle>={MIN_KAGGLE_VERSION},<3"',
        )


@dataclass
class CompInfo:
    slug: str
    title: str
    deadline: datetime | None
    max_daily: int  # 0 if Kaggle did not say
    joined: bool
    code_only: bool = False  # code competition: submit a notebook, not a file


@dataclass
class Limits:
    used_today: int
    limit: int  # daily limit
    remaining_now: int  # what Kaggle says you can still send right now


@dataclass
class Submission:
    ref: int
    date: datetime  # UTC
    description: str
    file_name: str
    status: str  # "pending" | "complete" | "error"
    public_score: float | None
    private_score: float | None
    team_name: str = ""
    error: str = ""


@dataclass
class LbRow:
    rank: int
    team_name: str
    score: float | None


@dataclass
class Sample:
    """The competition's sample_submission.csv: column names and number of rows."""

    columns: list[str]
    n_rows: int
    ext: str = ".csv"  # file type of the sample; submissions must use the same type


@dataclass
class Quota:
    gpu_used_h: float
    gpu_total_h: float
    tpu_used_h: float
    tpu_total_h: float
    refresh: datetime | None


class Adapter(Protocol):
    def comp_info(self, slug: str) -> CompInfo: ...
    def limits(self, slug: str) -> Limits: ...
    def submissions(self, slug: str) -> list[Submission]: ...
    def leaderboard(self, slug: str, depth: int) -> list[LbRow]: ...
    def quota(self) -> Quota | None: ...
    def sample(self, slug: str) -> Sample | None: ...
    def sample_extension(self, slug: str) -> str | None: ...
    def submit_file(self, slug: str, path: str, message: str) -> int | None: ...
    def submit_code(self, slug: str, kernel: str, version: int, file_name: str, message: str) -> int | None: ...


def _score(text) -> float | None:
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def read_csv_shape(path: Path) -> Sample | None:
    """Header columns and data-row count of a CSV file (None if empty)."""
    csv.field_size_limit(2**31 - 1)  # allow very long cells
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if not header:
            return None
        return Sample([h.strip() for h in header], sum(1 for row in reader if row))


def rank_rows(rows: list[tuple[str, float | None]]) -> list[LbRow]:
    """Rank rows already in leaderboard order; equal scores share a rank."""
    out: list[LbRow] = []
    for i, (name, score) in enumerate(rows):
        if out and score is not None and out[-1].score == score:
            rank = out[-1].rank
        else:
            rank = i + 1
        out.append(LbRow(rank, name, score))
    return out


@contextlib.contextmanager
def _kaggle_streams(out):
    """Run kaggle code with stand-in streams. kaggle prints to stdout, and without a login it calls exit(),
    which also closes sys.stdin. In `ck mcp` both streams carry the protocol, and `--json` owns stdout.
    A stand-in stdin also means a kaggle prompt can never wait for an answer."""
    saved = sys.stdin
    sys.stdin = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            yield
    finally:
        sys.stdin = saved


class KaggleAdapter:
    """Real adapter. Imports `kaggle` lazily so the rest works without it."""

    def __init__(self, min_interval: float = 0.7, retries: int = 3):
        self.min_interval = min_interval
        self.retries = retries
        self._last_call = 0.0
        self._api = None

    # -- plumbing ---------------------------------------------------------
    def _client(self):
        if self._api is None:
            _check_kaggle_version()
            try:
                with _kaggle_streams(io.StringIO()):  # importing kaggle logs in, and may print and exit()
                    from kaggle.api.kaggle_api_extended import KaggleApi
            except ImportError as e:
                raise UsageError(
                    "The official 'kaggle' package is not installed.",
                    f'Run: pip install "kaggle>={MIN_KAGGLE_VERSION},<3"',
                ) from e
            api = KaggleApi()
            said = io.StringIO()
            try:
                with _kaggle_streams(said):
                    api.authenticate()
            except BaseException as e:  # kaggle calls sys.exit when it has no credentials
                if isinstance(e, KeyboardInterrupt):
                    raise
                detail = said.getvalue().split(_KAGGLE_LOGIN_HELP)[0].strip()  # keep specific errors, drop its help
                raise AuthError(
                    "No Kaggle login found, or Kaggle rejected it." + (f" Kaggle said: {detail}" if detail else ""),
                    LOGIN_FIX,
                ) from e
            if said.getvalue().strip():
                print(said.getvalue().strip(), file=sys.stderr)  # warnings, e.g. about file permissions
            self._api = api
        return self._api

    def _call(self, func, *args, **kwargs):
        """Run one Kaggle call: wait the minimum interval, retry transient errors."""
        delay = 1.0
        for attempt in range(self.retries + 1):
            wait = self.min_interval - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            try:
                with _kaggle_streams(sys.stderr):  # kaggle's messages go to stderr
                    return func(*args, **kwargs)
            except (KeyboardInterrupt, SystemExit):
                raise
            except (TypeError, AttributeError) as e:  # kaggle's API does not match what we call: never retry
                raise ApiError(
                    f"The kaggle package failed inside compkeeper: {str(e)[:200]}",
                    f'Update both: pip install -U compkeeper "kaggle>={MIN_KAGGLE_VERSION},<3". '
                    f"If it still happens, please report it at {ISSUES}",
                ) from e
            except Exception as e:
                self._last_call = time.monotonic()
                status = _http_status(e)
                transient = (status is None and not isinstance(e, ValueError)) or status == 429 or (status or 0) >= 500
                if transient and attempt < self.retries:
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise _translate(e, status) from e
            finally:
                self._last_call = time.monotonic()
        raise ApiError("Kaggle did not answer.", "Try again in a minute.")  # pragma: no cover

    # -- reads ------------------------------------------------------------
    def comp_info(self, slug: str) -> CompInfo:
        api = self._client()
        resp = self._call(api.competitions_list, search=slug, group="all", category="all", page_size=20)
        for c in (resp.competitions if resp else None) or []:
            if (c.ref or "").rstrip("/").split("/")[-1] == slug:
                return CompInfo(
                    slug=slug,
                    title=c.title or slug,
                    deadline=as_utc(c.deadline) if c.deadline else None,
                    max_daily=int(c.max_daily_submissions or 0),
                    joined=bool(c.user_has_entered),
                    code_only=bool(c.is_kernels_submissions_only),
                )
        raise UsageError(
            f"Kaggle has no competition called '{slug}'.",
            "Check the name in the competition URL (kaggle.com/competitions/<name>).",
        )

    def limits(self, slug: str) -> Limits:
        api = self._client()
        lim = self._call(api.competition_get_submission_limits, slug)
        info = self.comp_info(slug)
        limit = info.max_daily or (lim.num_today + lim.num_allowed_now)
        return Limits(int(lim.num_today), int(limit), int(lim.num_allowed_now))

    def submissions(self, slug: str) -> list[Submission]:
        api = self._client()
        raw = self._call(api.competition_submissions, slug, page_size=100) or []
        out = []
        for s in raw:
            if s is None:
                continue
            status = getattr(s.status, "name", str(s.status)).lower()
            out.append(
                Submission(
                    ref=int(s.ref),
                    date=as_utc(s.date),
                    description=s.description or "",
                    file_name=s.file_name or "",
                    status=status if status in ("pending", "complete", "error") else "pending",
                    public_score=_score(s.public_score),
                    private_score=_score(s.private_score),
                    team_name=s.team_name or "",
                    error=s.error_description or "",
                )
            )
        out.sort(key=lambda x: x.date, reverse=True)
        return out

    def leaderboard(self, slug: str, depth: int) -> list[LbRow]:
        api = self._client()
        raw = self._call(api.competition_leaderboard_view, slug, page_size=depth, public=True) or []
        return rank_rows([(r.team_name or "", _score(r.score)) for r in raw if r is not None])[:depth]

    def quota(self) -> Quota | None:
        api = self._client()
        try:
            q = self._call(api.quota_view)
        except ApiError:
            return None  # quota is nice-to-have; never fail status over it

        def hours(x):
            return x.total_seconds() / 3600 if x is not None else 0.0

        gpu, tpu = q.gpu_quota, q.tpu_quota
        return Quota(
            hours(gpu.time_used) if gpu else 0.0,
            hours(gpu.total_time_allowed) if gpu else 0.0,
            hours(tpu.time_used) if tpu else 0.0,
            hours(tpu.total_time_allowed) if tpu else 0.0,
            as_utc(q.quota_refresh_time) if q.quota_refresh_time else None,
        )

    def _sample_name(self, slug: str) -> str | None:
        """Name of the competition's sample_submission file (read-only file list call)."""
        listing = self._call(self._client().competition_list_files, slug, page_size=200)
        names = [f.name for f in (listing.files or [])]
        return next((n for n in names if n.lower().startswith("sample_submission")), None)

    def sample_extension(self, slug: str) -> str | None:
        name = self._sample_name(slug)
        return Path(name).suffix.lower() if name else None

    def sample(self, slug: str) -> Sample | None:
        """Download sample_submission.csv (read-only) and read its header and row count."""
        api = self._client()
        wanted = self._sample_name(slug)
        if wanted is None:
            return None
        ext = Path(wanted).suffix.lower()
        if ext != ".csv":
            return Sample([], 0, ext)  # only the file type is known; contents are not compared
        with tempfile.TemporaryDirectory() as tmp:
            self._call(api.competition_download_file, slug, wanted, tmp, True, True, True)
            path = next(Path(tmp).rglob(Path(wanted).name), None)
            shape = read_csv_shape(path) if path else None
            return Sample(shape.columns, shape.n_rows, ext) if shape else None

    # -- writes (only called after every guard has passed) -----------------
    def submit_file(self, slug: str, path: str, message: str) -> int | None:
        api = self._client()
        resp = self._call_once(api.competition_submit, path, message, slug, True)
        return _ref_or_raise(resp)

    def submit_code(self, slug: str, kernel: str, version: int, file_name: str, message: str) -> int | None:
        api = self._client()
        try:
            resp = self._call_once(api.competition_submit_code, file_name, message, slug, kernel, version, True)
        except ApiError as e:
            if e.status == 400:
                raise ApiError(
                    "Kaggle returned an error (400) for the notebook submission.",
                    "Kaggle refused the notebook submission. Most often the output file name is wrong: your notebook "
                    f"must write the file you pass with -f (now: {file_name}). "
                    "Also check the notebook version exists and finished.",
                    definite=True,
                    status=400,
                ) from e
            raise
        return _ref_or_raise(resp)

    def _call_once(self, func, *args):
        """Writes are never retried automatically: a retry could double-submit."""
        saved, self.retries = self.retries, 0
        try:
            return self._call(func, *args)
        finally:
            self.retries = saved


def _ref_or_raise(resp) -> int | None:
    """The official package reports a failed upload through this exact message; otherwise trust `ref`."""
    from kaggle.api.kaggle_api_extended import KaggleApi

    if getattr(resp, "message", None) == KaggleApi.COMPETITION_SUBMIT_UPLOAD_FAILED_MESSAGE:
        raise ApiError(
            "The file upload to Kaggle failed, so nothing was submitted.",
            "Check your internet connection, then run the same command again.",
            definite=True,
        )
    ref = getattr(resp, "ref", None)
    return int(ref) if ref else None


def _http_status(e: Exception) -> int | None:
    resp = getattr(e, "response", None)
    return getattr(resp, "status_code", None) if resp is not None else None


def _translate(e: Exception, status: int | None):
    """Turn a failure into a CkError. `definite` = Kaggle surely did not process it (4xx or a local error)."""
    definite = status is not None and 400 <= status < 500  # a ValueError may be a cut-short reply: not definite
    if status == 401:
        return AuthError("Kaggle did not accept your login (HTTP 401).", LOGIN_FIX)
    if status == 403:
        return AuthError(
            "Kaggle refused the request (HTTP 403). Most often you have not joined this competition or accepted "
            "its rules yet.",
            "Open the competition page on kaggle.com, click 'Join Competition' and accept the rules, then try again. "
            "If you already joined, log in again: kaggle auth login.",
        )
    if status == 404:
        return ApiError(
            "Kaggle could not find that competition or notebook.",
            "Check the names, and that the competition still accepts submissions.",
            definite=True,
        )
    if status == 429:
        return ApiError("Kaggle says too many requests.", "Wait a few minutes, then try again.", definite=True)
    if definite:
        return ApiError(
            f"Kaggle rejected the request: {str(e)[:200]}", "Check the names and options you gave.", True, status
        )
    return ApiError(
        f"Could not reach Kaggle, or it did not answer: {str(e)[:200]}",
        "Check your internet connection. If this was a submit, run: ck subs --sync (it may have gone through).",
    )


# ---------------------------------------------------------------------------
# Fake adapter: used by the tests and by `ck demo`. No network.
# ---------------------------------------------------------------------------
class FakeAdapter:
    def __init__(self, now=None, max_daily: int = 5, joined: bool = True, team: str = "You"):
        self.now = now or utcnow
        self.max_daily = max_daily
        self.joined = joined
        self.team = team
        self._subs: list[Submission] = []
        self.lb: list[tuple[str, float | None]] = []
        self.quota_value: Quota | None = None
        self.sample_value: Sample | None = None
        self.code_only = False
        self.deadline = datetime(2100, 1, 1, tzinfo=UTC)  # tests can set a past date
        self.sent: list[dict] = []  # every write call, for assertions
        self.next_ref = 1000
        self.fail_next_submit: Exception | None = None
        self.crash_after_submit = False  # simulate a crash right after Kaggle accepted
        self.lose_reply_after_submit: Exception | None = None  # Kaggle accepted, but the answer never arrived

    def seed_submission(self, when: datetime, description="seed", status="complete", score=0.5, file_name="s.csv"):
        self.next_ref += 1
        self._subs.append(
            Submission(self.next_ref, as_utc(when), description, file_name, status, score, None, self.team)
        )

    def comp_info(self, slug: str) -> CompInfo:
        return CompInfo(slug, "Example Competition", self.deadline, self.max_daily, self.joined, self.code_only)

    def _used_today(self) -> int:
        today = utc_day(self.now())
        return sum(1 for s in self._subs if utc_day(s.date) == today)

    def limits(self, slug: str) -> Limits:
        used = self._used_today()
        return Limits(used, self.max_daily, max(0, self.max_daily - used))

    def submissions(self, slug: str) -> list[Submission]:
        return sorted(self._subs, key=lambda s: s.date, reverse=True)

    def leaderboard(self, slug: str, depth: int) -> list[LbRow]:
        return rank_rows(self.lb)[:depth]

    def quota(self) -> Quota | None:
        return self.quota_value

    def sample(self, slug: str) -> Sample | None:
        return self.sample_value

    def sample_extension(self, slug: str) -> str | None:
        return self.sample_value.ext if self.sample_value else None

    def _accept(self, kind: str, message: str, extra: dict) -> int:
        if self.fail_next_submit is not None:
            err, self.fail_next_submit = self.fail_next_submit, None
            raise err
        self.next_ref += 1
        self.sent.append({"kind": kind, "message": message, **extra})
        self._subs.append(
            Submission(
                self.next_ref,
                as_utc(self.now()),
                message,
                extra.get("file", "submission.csv"),
                "pending",
                None,
                None,
                self.team,
            )
        )
        if self.lose_reply_after_submit is not None:
            err, self.lose_reply_after_submit = self.lose_reply_after_submit, None
            raise err
        if self.crash_after_submit:
            self.crash_after_submit = False
            raise SystemExit("simulated crash after Kaggle accepted the submission")
        return self.next_ref

    def submit_file(self, slug: str, path: str, message: str) -> int | None:
        return self._accept("file", message, {"file": path})

    def submit_code(self, slug: str, kernel: str, version: int, file_name: str, message: str) -> int | None:
        return self._accept("code", message, {"kernel": kernel, "version": version, "file": file_name})
