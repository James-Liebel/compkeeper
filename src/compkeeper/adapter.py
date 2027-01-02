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
import io
import re
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from .errors import ApiError, AuthError, UsageError
from .fileshape import Sample, read_csv_shape, read_shape  # noqa: F401  (Sample and read_csv_shape are re-exported)
from .timeutil import as_utc, parse_iso, utc_day, utcnow

MIN_KAGGLE_VERSION = "2.2.6"  # first release with submission limits, quota and the leaderboard `public` flag
ISSUES = "https://github.com/James-Liebel/compkeeper/issues"
LOGIN_FIX = (
    "Run: kaggle auth login. Or make an API token at https://www.kaggle.com/settings/api and save it to "
    "~/.kaggle/access_token, or set KAGGLE_API_TOKEN. Older kaggle.json files and KAGGLE_USERNAME + KAGGLE_KEY "
    "also work. ck never reads these itself: the official kaggle package does the login."
)
_KAGGLE_LOGIN_HELP = "Authentication required to call the Kaggle API."  # first line of kaggle's generic help


def not_joined(slug: str) -> AuthError:
    """The one message for "you can't read or send here yet": not joined, or the rules not accepted."""
    slug = slug.lower()
    return AuthError(
        f"You have not joined '{slug}' yet, or not accepted its rules, so Kaggle won't show your submissions.",
        f"Open https://www.kaggle.com/competitions/{slug}/rules, click 'Join Competition' and accept the rules, "
        "then run the command again.",
        id="auth.not_joined",
    )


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
            id="api.package",
        )


@dataclass
class CompInfo:
    slug: str
    title: str
    deadline: datetime | None  # final submission deadline
    max_daily: int  # 0 if Kaggle did not say
    joined: bool
    code_only: bool = False  # code competition: submit a notebook, not a file
    submissions_disabled: bool = False  # Kaggle takes no more submissions (after the close, unless late ones are on)
    merger_deadline: datetime | None = None
    entry_deadline: datetime | None = None
    metric: str = ""  # evaluation metric name; empty for competitions without a leaderboard
    team_size: int = 0  # 0 if Kaggle did not say
    tags: list[str] = field(default_factory=list)


@dataclass
class Limits:
    used_today: int
    limit: int  # daily limit
    remaining_now: int  # what Kaggle says you can still send right now
    total: int = 0  # submissions so far, all days
    limited_by_total: bool = False  # Kaggle's lifetime cap is what stops you now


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
class Quota:
    gpu_used_h: float
    gpu_total_h: float
    tpu_used_h: float
    tpu_total_h: float
    refresh: datetime | None
    gpu_reserved_h: float = 0.0  # hours held by running or queued sessions (charged when they end)
    tpu_reserved_h: float = 0.0
    gpu_min_h: float = 0.0  # Kaggle's guaranteed weekly minimum (the total floats above it)
    tpu_min_h: float = 0.0
    pay_to_scale: bool = False


@dataclass
class NotebookRun:
    """One saved version of a notebook, as Kaggle reports it."""

    status: str  # complete | running | queued | error | cancelled | missing (no such version)
    failure: str = ""  # Kaggle's failure message, if any
    output_files: list[str] = field(default_factory=list)


@dataclass
class KernelInfo:
    """One of your notebooks, as Kaggle lists it."""

    ref: str  # owner/slug
    title: str
    version: int  # the newest version number (0 if Kaggle didn't say)
    last_run: datetime | None
    accelerator: str  # gpu | tpu | cpu
    private: bool = True


@dataclass
class OutputFile:
    name: str  # path inside /kaggle/working
    url: str


@dataclass
class KernelOutput:
    log: str  # Kaggle's raw log (JSON lines); empty while a version is queued or running
    files: list[OutputFile] = field(default_factory=list)


@dataclass
class InputFiles:
    """The files in one source a notebook attaches (dataset, model, competition or notebook output)."""

    status: str  # ok | missing (no such source, or you can't see it) | forbidden (you may not read it yet)
    files: list[str] = field(default_factory=list)  # paths inside the source, as Kaggle lists them
    truncated: bool = False  # Kaggle had more files than ck listed


def accelerator_of(machine_shape: str | None, gpu: bool = False, tpu: bool = False) -> str:
    """gpu, tpu or cpu from a notebook's settings (machine_shape such as NvidiaTeslaT4 or TpuV5E8 wins)."""
    shape = (machine_shape or "").lower()
    if shape.startswith("tpu") or (not shape and tpu):
        return "tpu"
    if shape.startswith(("nvidia", "gpu")) or (not shape and gpu):
        return "gpu"
    return "cpu"


class Adapter(Protocol):
    def comp_info(self, slug: str) -> CompInfo: ...
    def notebook_run(self, kernel: str, version: int) -> NotebookRun | None: ...
    def limits(self, slug: str) -> Limits: ...
    def submissions(self, slug: str, all_pages: bool = False) -> list[Submission]: ...
    def selected(self, slug: str) -> list[int]: ...
    def leaderboard(self, slug: str, depth: int) -> list[LbRow]: ...
    def quota(self) -> Quota | None: ...
    def data_files(self, slug: str) -> list[str]: ...
    def pages(self, slug: str) -> dict[str, str]: ...
    def sample(self, slug: str, name: str) -> Sample | None: ...
    def submit_file(self, slug: str, path: str, message: str) -> int | None: ...
    def submit_code(self, slug: str, kernel: str, version: int, file_name: str, message: str) -> int | None: ...
    def kernel_status(self, ref: str, version: int) -> NotebookRun: ...
    def kernel_info(self, ref: str) -> KernelInfo | None: ...
    def my_kernels(self, limit: int = 20) -> list[KernelInfo]: ...
    def kernel_output(self, ref: str, version: int) -> KernelOutput: ...
    def download(self, url: str, dest: Path, max_bytes: int) -> int: ...
    def input_files(self, kind: str, ref: str) -> InputFiles: ...


def _score(text) -> float | None:
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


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
                    id="api.package",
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
                    id="auth.missing",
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
                    id="api.package",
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
    def _sdk(self, fn):
        """Run fn(kaggle_client) through _call: the same spacing, retries and error messages as other reads."""
        api = self._client()

        def run():
            with api.build_kaggle_client() as kaggle:
                return fn(kaggle)

        return self._call(run)

    def comp_info(self, slug: str) -> CompInfo:
        from kagglesdk.competitions.types.competition_api_service import ApiGetCompetitionRequest

        req = ApiGetCompetitionRequest()
        req.competition_name = slug
        try:
            c = self._sdk(lambda k: k.competitions.competition_api_client.get_competition(req))
        except ApiError as e:
            if e.status == 404:
                raise UsageError(
                    f"Kaggle has no competition called '{slug}'.",
                    "Check the name in the competition URL (kaggle.com/competitions/<name>).",
                    id="api.not_found",
                ) from e
            raise

        def when(x):
            return as_utc(x) if x else None

        return CompInfo(
            slug=slug,
            title=c.title or slug,
            deadline=when(c.deadline),
            max_daily=int(c.max_daily_submissions or 0),
            joined=bool(c.user_has_entered),
            code_only=bool(c.is_kernels_submissions_only),
            submissions_disabled=bool(c.submissions_disabled),
            merger_deadline=when(c.merger_deadline),
            entry_deadline=when(c.new_entrant_deadline),
            metric=c.evaluation_metric or "",
            team_size=int(c.max_team_size or 0),
            tags=[t.name for t in (c.tags or []) if t is not None and t.name],
        )

    def _why_refused(self, slug: str, e) -> Exception:
        """Kaggle answers a submissions read with 400 or 403 when you haven't joined: say that, not "bad options"."""
        if getattr(e, "status", None) not in (400, 403):
            return e
        try:
            joined = self.comp_info(slug).joined
        except (ApiError, AuthError, UsageError):
            return e
        return e if joined else not_joined(slug)

    def limits(self, slug: str) -> Limits:
        api = self._client()
        try:
            lim = self._call(api.competition_get_submission_limits, slug)
        except (ApiError, AuthError) as e:
            raise self._why_refused(slug, e) from e
        info = self.comp_info(slug)
        limit = info.max_daily or (lim.num_today + lim.num_allowed_now)
        return Limits(
            int(lim.num_today),
            int(limit),
            int(lim.num_allowed_now),
            int(lim.num_total or 0),
            bool(lim.limited_by_total),
        )

    def _submission_pages(self, slug: str, all_pages: bool, group=None, max_pages: int = 50):
        """Raw submissions, newest first: one page of 100, or every page (up to 5,000)."""
        from kagglesdk.competitions.types.competition_api_service import ApiListSubmissionsRequest
        from kagglesdk.competitions.types.competition_enums import SubmissionGroup

        out, token = [], ""
        for _ in range(max_pages if all_pages else 1):
            req = ApiListSubmissionsRequest()
            req.competition_name = slug
            req.group = group or SubmissionGroup.SUBMISSION_GROUP_ALL
            req.page_size = 100
            req.page_token = token
            try:
                resp = self._sdk(lambda k, req=req: k.competitions.competition_api_client.list_submissions(req))
            except (ApiError, AuthError) as e:
                raise self._why_refused(slug, e) from e
            out += [s for s in (resp.submissions or []) if s is not None]
            token = resp.next_page_token
            if not token:
                break
        return out

    def notebook_run(self, kernel: str, version: int) -> NotebookRun | None:
        """Did version N of owner/notebook finish, and what files did it write? (read-only)"""
        from kagglesdk.kernels.types.kernels_api_service import (
            ApiGetKernelSessionStatusRequest,
            ApiListKernelSessionOutputRequest,
        )

        owner, slug = kernel.split("/", 1)
        req = ApiGetKernelSessionStatusRequest()
        req.user_name, req.kernel_slug, req.version_label = owner, slug, f"v{version}"
        try:
            st = self._sdk(lambda k: k.kernels.kernels_api_client.get_kernel_session_status(req))
        except ApiError as e:
            if e.status == 404:
                return NotebookRun("missing")
            raise
        name = getattr(st.status, "name", str(st.status)).lower()
        status = {"cancel_requested": "cancelled", "cancel_acknowledged": "cancelled", "new_script": "queued"}.get(
            name, name
        )
        run = NotebookRun(status, st.failure_message or "")
        if status != "complete":
            return run
        token = ""
        for _ in range(10):  # output pages
            out = ApiListKernelSessionOutputRequest()
            out.user_name, out.kernel_slug, out.version_label, out.page_token = owner, slug, f"v{version}", token
            resp = self._sdk(lambda k, out=out: k.kernels.kernels_api_client.list_kernel_session_output(out))
            run.output_files += [f.file_name for f in (resp.files or []) if f is not None and f.file_name]
            token = resp.next_page_token
            if not token:
                break
        return run

    def kernel_status(self, ref: str, version: int) -> NotebookRun:
        """Queued, running, complete, error, cancelled, or missing, for version N of owner/slug. Read-only."""
        from kagglesdk.kernels.types.kernels_api_service import ApiGetKernelSessionStatusRequest

        owner, slug = ref.split("/", 1)
        req = ApiGetKernelSessionStatusRequest()
        req.user_name, req.kernel_slug, req.version_label = owner, slug, f"v{version}"
        try:
            st = self._sdk(lambda k: k.kernels.kernels_api_client.get_kernel_session_status(req))
        except ApiError as e:
            if e.status == 404:
                return NotebookRun("missing")
            raise
        name = getattr(st.status, "name", str(st.status)).lower()
        status = {"cancel_requested": "cancelled", "cancel_acknowledged": "cancelled", "new_script": "queued"}.get(
            name, name
        )
        return NotebookRun(status, st.failure_message or "")

    def _kernel_info(self, m) -> KernelInfo:
        return KernelInfo(
            ref=m.ref or "",
            title=m.title or "",
            version=int(m.current_version_number or 0),
            last_run=as_utc(m.last_run_time) if m.last_run_time else None,
            accelerator=accelerator_of(m.machine_shape, bool(m.enable_gpu), bool(m.enable_tpu)),
            private=bool(m.is_private),
        )

    def kernel_info(self, ref: str) -> KernelInfo | None:
        """The notebook's settings and newest version number. None if Kaggle has no such notebook. Read-only."""
        from kagglesdk.kernels.types.kernels_api_service import ApiGetKernelRequest

        owner, slug = ref.split("/", 1)
        req = ApiGetKernelRequest()
        req.user_name, req.kernel_slug = owner, slug
        try:
            resp = self._sdk(lambda k: k.kernels.kernels_api_client.get_kernel(req))
        except ApiError as e:
            if e.status == 404:
                return None
            raise
        info = self._kernel_info(resp.metadata)
        info.ref = info.ref or ref
        return info

    def my_kernels(self, limit: int = 20) -> list[KernelInfo]:
        """Your notebooks, the most recently run first (one page). Read-only."""
        api = self._client()
        raw = self._call(api.kernels_list, page_size=limit, mine=True, sort_by="dateRun") or []
        return [self._kernel_info(m) for m in raw if m is not None and m.ref]

    def kernel_output(self, ref: str, version: int, max_pages: int = 20) -> KernelOutput:
        """Version N's log and output file list (names and download links). Read-only."""
        from kagglesdk.kernels.types.kernels_api_service import ApiListKernelSessionOutputRequest

        owner, slug = ref.split("/", 1)
        out, token = KernelOutput(""), ""
        for page in range(max_pages):
            req = ApiListKernelSessionOutputRequest()
            req.user_name, req.kernel_slug, req.version_label, req.page_token = owner, slug, f"v{version}", token
            resp = self._sdk(lambda k, req=req: k.kernels.kernels_api_client.list_kernel_session_output(req))
            if page == 0:
                out.log = resp.log or ""
            out.files += [OutputFile(f.file_name, f.url) for f in (resp.files or []) if f is not None and f.file_name]
            token = resp.next_page_token
            if not token:
                break
        return out

    def download(self, url: str, dest: Path, max_bytes: int) -> int:
        """Save one output file from the link Kaggle gave. Stops (and removes the part) past max_bytes.
        Returns the bytes written, or -1 when the file was bigger than max_bytes."""
        return _download(url, dest, max_bytes)

    def input_files(self, kind: str, ref: str, max_pages: int = 20) -> InputFiles:
        """The files in one source of a notebook (kind: dataset, model, competition or notebook), for `ck preflight
        --remote`. `ref` is written as in kernel-metadata.json. Read-only. A 404 is "missing", a 403 "forbidden"."""
        try:
            if kind == "competition":
                return InputFiles("ok", self.data_files(ref))
            if kind == "notebook":
                parts = ref.split("/")
                name = "/".join(parts[:2])
                version = int(parts[2]) if len(parts) > 2 else 0
                if not version:
                    info = self.kernel_info(name)
                    if info is None:
                        return InputFiles("missing")
                    version = info.version
                out = self.kernel_output(name, version)
                return InputFiles("ok", [f.name for f in out.files])
            if kind == "dataset":
                return self._dataset_files(ref, max_pages)
            if kind == "model":
                return self._model_files(ref, max_pages)
        except AuthError as e:
            if getattr(e, "status", None) == 403:
                return InputFiles("forbidden")
            raise
        except ApiError as e:
            if e.status == 404:
                return InputFiles("missing")
            if e.status == 403:
                return InputFiles("forbidden")
            raise
        raise UsageError(f"Unknown source kind: {kind}", "Use dataset, model, competition or notebook.")

    def _dataset_files(self, ref: str, max_pages: int) -> InputFiles:
        from kagglesdk.datasets.types.dataset_api_service import ApiListDatasetFilesRequest

        parts = ref.split("/")
        names: list[str] = []
        token = ""
        for _ in range(max_pages):
            req = ApiListDatasetFilesRequest()
            req.owner_slug, req.dataset_slug = parts[0], parts[1]
            req.dataset_version_number = int(parts[2]) if len(parts) > 2 else None
            req.page_size = 200
            req.page_token = token
            resp = self._sdk(lambda k, req=req: k.datasets.dataset_api_client.list_dataset_files(req))
            if resp.error_message:
                return InputFiles("missing")
            names += [f.name for f in (resp.dataset_files or []) if f is not None and f.name]
            token = resp.next_page_token
            if not token:
                return InputFiles("ok", names)
        return InputFiles("ok", names, truncated=True)

    def _model_files(self, ref: str, max_pages: int) -> InputFiles:
        from kagglesdk.models.types.model_api_service import ApiListModelInstanceVersionFilesRequest
        from kagglesdk.models.types.model_enums import ModelFramework

        owner, model, framework, variation, version = ref.split("/")
        try:
            fw = self._client().lookup_enum(ModelFramework, ModelFramework.MODEL_FRAMEWORK_API, framework)
        except KeyError:
            return InputFiles("missing")  # no such framework, so no such model variation
        names: list[str] = []
        token = ""
        for _ in range(max_pages):
            req = ApiListModelInstanceVersionFilesRequest()
            req.owner_slug, req.model_slug, req.framework, req.instance_slug = owner, model, fw, variation
            req.version_number = int(version)
            req.page_size = 200
            req.page_token = token
            resp = self._sdk(lambda k, req=req: k.models.model_api_client.list_model_instance_version_files(req))
            names += [f.name for f in (resp.files or []) if f is not None and f.name]
            token = resp.next_page_token
            if not token:
                return InputFiles("ok", names)
        return InputFiles("ok", names, truncated=True)

    def selected(self, slug: str) -> list[int]:
        """The submissions currently chosen for the final score (read-only; Kaggle has no API to choose them)."""
        from kagglesdk.competitions.types.competition_enums import SubmissionGroup

        return [int(s.ref) for s in self._submission_pages(slug, True, SubmissionGroup.SUBMISSION_GROUP_SELECTED, 5)]

    def submissions(self, slug: str, all_pages: bool = False) -> list[Submission]:
        out = []
        for s in self._submission_pages(slug, all_pages):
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

    def leaderboard(self, slug: str, depth: int, page_size: int = 200, max_pages: int = 50) -> list[LbRow]:
        """The public leaderboard from rank 1, `depth` rows deep. Paged through kagglesdk directly: the kaggle
        package's competition_leaderboard_view returns one page and prints "Next Page Token = ..." instead."""
        from kagglesdk.competitions.types.competition_api_service import ApiGetLeaderboardRequest

        raw, token = [], ""
        for _ in range(max_pages):
            req = ApiGetLeaderboardRequest()
            req.competition_name = slug
            req.override_public = True  # the public board, also after the competition closes
            req.page_size = min(page_size, depth)
            req.page_token = token
            resp = self._sdk(lambda k, req=req: k.competitions.competition_api_client.get_leaderboard(req))
            raw += [r for r in (resp.submissions or []) if r is not None]
            token = resp.next_page_token
            if not token or len(raw) >= depth:
                break
        return rank_rows([(r.team_name or "", _score(r.score)) for r in raw])[:depth]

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
            as_utc(q.quota_refresh_time) if q.quota_refresh_time else None,  # naive UTC from the SDK: tag it
            hours(gpu.time_reserved) if gpu else 0.0,
            hours(tpu.time_reserved) if tpu else 0.0,
            hours(gpu.minimum_time_allowed) if gpu else 0.0,
            hours(tpu.minimum_time_allowed) if tpu else 0.0,
            bool((gpu and gpu.is_pay_to_scale_enabled) or (tpu and tpu.is_pay_to_scale_enabled)),
        )

    def data_files(self, slug: str, max_pages: int = 10) -> list[str]:
        """Names of the competition's data files (paths inside the data), up to max_pages x 200. Read-only."""
        from kagglesdk.competitions.types.competition_api_service import ApiListDataFilesRequest

        names: list[str] = []
        token = ""
        for _ in range(max_pages):
            req = ApiListDataFilesRequest()
            req.competition_name = slug
            req.page_size = 200
            req.page_token = token
            listing = self._sdk(lambda k, req=req: k.competitions.competition_api_client.list_data_files(req))
            names += [f.name for f in (listing.files or []) if f is not None and f.name]
            token = listing.next_page_token
            if not token:
                break
        return names

    def pages(self, slug: str) -> dict[str, str]:
        """The competition's pages (rules, evaluation, code requirements...) as plain text. {} if unavailable."""
        try:
            raw = self._call(self._client().competition_list_pages, slug) or []
        except ApiError:
            return {}  # nice-to-have: the profile falls back to defaults
        out = {}
        for page in raw:
            if page is not None and page.name:
                text = re.sub(r"<[^>]+>", " ", page.content or "")
                out[page.name.strip()] = re.sub(r"\s+", " ", text).strip()
        return out

    def sample(self, slug: str, name: str) -> Sample | None:
        """Download one sample file (read-only) and read its columns and row count.

        Returns Sample([], 0, ext, name) when ck can't read that type: only the file type is compared then.
        """
        api = self._client()
        ext = Path(name).suffix.lower()
        with tempfile.TemporaryDirectory() as tmp:
            self._call(api.competition_download_file, slug, name, tmp, True, True, True)
            path = next((p for p in Path(tmp).rglob("*") if p.is_file()), None)
            shape, _ = read_shape(path) if path else (None, "")
        if shape is None:
            return Sample([], 0, ext, name)
        return Sample(shape.columns, shape.n_rows, ext, name)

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
                    id="api.rejected",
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
            id="api.rejected",
        )
    ref = getattr(resp, "ref", None)
    return int(ref) if ref else None


def post_webhook(url: str, text: str, timeout: float = 10.0) -> bool:
    """Post one short message to a chat webhook (Discord, Slack, or anything that takes the same JSON).

    The only network call ck makes outside the kaggle package, and only when ck.toml sets [watch] webhook.
    Returns False on any failure and never raises. The URL is a secret: it is never printed, logged or stored.
    """
    import json
    import urllib.request

    if not url.startswith("https://"):
        return False
    key = "content" if "discord" in url.lower() else "text"  # Discord reads "content"; Slack and most others "text"
    body = json.dumps({key: text[:1900]}).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json", "User-Agent": "compkeeper"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def _download(url: str, dest: Path, max_bytes: int, timeout: float = 120.0) -> int:
    """Stream one notebook output file from the https link Kaggle's output listing gave. The second (and last)
    network call outside the kaggle package. Never sends credentials: the link itself is the permission."""
    import urllib.request

    if not url.startswith("https://"):
        raise ApiError("Kaggle gave an output link that isn't https, so ck skipped it.", "Fetch it on Kaggle's page.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    written = 0
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "compkeeper"})
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(part, "wb") as f:
            size = resp.headers.get("Content-Length")
            if size and size.isdigit() and int(size) > max_bytes:
                written = -1
            while written >= 0:
                block = resp.read(1 << 16)
                if not block:
                    break
                written += len(block)
                if written > max_bytes:
                    written = -1
                    break
                f.write(block)
    except OSError as e:
        part.unlink(missing_ok=True)
        raise ApiError(f"Could not download {dest.name}: {str(e)[:120]}", "Try again later: ck kernels fetch") from e
    if written < 0:
        part.unlink(missing_ok=True)
        return -1
    part.replace(dest)
    return written


def _http_status(e: Exception) -> int | None:
    resp = getattr(e, "response", None)
    return getattr(resp, "status_code", None) if resp is not None else None


def _translate(e: Exception, status: int | None):
    """Turn a failure into a CkError. `definite` = Kaggle surely did not process it (4xx or a local error)."""
    definite = status is not None and 400 <= status < 500  # a ValueError may be a cut-short reply: not definite
    if status == 401:
        return AuthError("Kaggle did not accept your login (HTTP 401).", LOGIN_FIX, id="auth.rejected")
    if status == 403:
        err = AuthError(
            "Kaggle refused the request (HTTP 403). Most often you have not joined this competition or accepted "
            "its rules yet.",
            "Open the competition page on kaggle.com, click 'Join Competition' and accept the rules, then try again. "
            "If you already joined, log in again: kaggle auth login.",
            id="auth.forbidden",
        )
        err.status = 403
        return err
    if status == 404:
        return ApiError(
            "Kaggle could not find that competition or notebook.",
            "Check the names, and that the competition still accepts submissions.",
            definite=True,
            status=404,
            id="api.not_found",
        )
    if status == 429:
        wait = _retry_after(e)
        return ApiError(
            "Kaggle says too many requests (HTTP 429).",
            f"Wait {wait // 60 or 1} minute(s), then try again. Another tool may be using the same login.",
            True,
            429,
            id="api.rate_limited",
            retry_after_s=wait,
        )
    if definite:
        return ApiError(
            f"Kaggle rejected the request: {str(e)[:200]}",
            "Check the names and options you gave.",
            True,
            status,
            id="api.rejected",
        )
    return ApiError(
        f"Could not reach Kaggle, or it did not answer: {str(e)[:200]}",
        "Check your internet connection. If this was a submit, run: ck subs --sync (it may have gone through).",
        id="api.unreachable",
        settle_with="ck subs --sync",
    )


def _retry_after(e: Exception, default: int = 300) -> int:
    """Seconds from Kaggle's Retry-After header, when it sent one."""
    resp = getattr(e, "response", None)
    try:
        return max(1, int(float(resp.headers.get("Retry-After"))))
    except (AttributeError, TypeError, ValueError):
        return default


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
        self.title = "Example Competition"
        self.metric = ""
        self.submissions_disabled = False
        self.merger_deadline: datetime | None = None
        self.entry_deadline: datetime | None = None
        self.team_size = 0
        self.tags: list[str] = []
        self.files: list[str] | None = None  # None: made up from sample_value
        self.pages_value: dict[str, str] = {}
        self.limits_value: Limits | None = None  # None: worked out from the seeded submissions
        self.selected_refs: list[int] = []  # the final picks chosen on Kaggle's website
        self.notebooks: dict[tuple[str, int], NotebookRun] = {}  # (kernel, version) -> run; others: can't check
        # notebook runs: (ref, version) -> FakeRun. Tests move a run along with .status, like Kaggle would.
        self.runs: dict[tuple[str, int], FakeRun] = {}
        self.mine: list[KernelInfo] = []  # what my_kernels lists
        self.calls: list[str] = []  # every read and write by name, so tests can count Kaggle calls
        self.downloaded: list[str] = []
        # sources a notebook can attach: (kind, ref) -> InputFiles. Others are "missing", like an unknown slug.
        self.inputs: dict[tuple[str, str], InputFiles] = {}

    @classmethod
    def from_fixture(cls, path) -> FakeAdapter:
        """A fake Kaggle that answers like a real competition, from tests/fixtures/profiles/<slug>.json."""
        import json

        d = json.loads(Path(path).read_text(encoding="utf-8"))
        c = d["competition"]
        now = parse_iso(d["now"])
        fake = cls(now=lambda: now, max_daily=c["max_daily"], team="")

        def when(text):
            return parse_iso(text) if text else None

        fake.title, fake.metric, fake.tags = c["title"], c["metric"], list(c["tags"])
        fake.deadline, fake.merger_deadline, fake.entry_deadline = (
            when(c["deadline"]),
            when(c["merger_deadline"]),
            when(c["entry_deadline"]),
        )
        fake.team_size, fake.code_only, fake.submissions_disabled = (
            c["team_size"],
            c["code_only"],
            c["submissions_disabled"],
        )
        fake.files, fake.pages_value = list(d["files"]), dict(d["pages"])
        fake.lb = [(name, score) for name, score in d["leaderboard"]]
        lim = d["limits"]
        fake.limits_value = Limits(lim["used_today"], c["max_daily"], lim["remaining_now"], len(d["submissions"]))
        for s in d["submissions"]:
            fake._subs.append(
                Submission(
                    s["ref"],
                    parse_iso(s["date"]),
                    s["description"],
                    s["file_name"],
                    s["status"],
                    s["public_score"],
                    s["private_score"],
                    "",
                    s["error"],
                )
            )
        return fake

    def seed_submission(self, when: datetime, description="seed", status="complete", score=0.5, file_name="s.csv"):
        self.next_ref += 1
        self._subs.append(
            Submission(self.next_ref, as_utc(when), description, file_name, status, score, None, self.team)
        )

    def comp_info(self, slug: str) -> CompInfo:
        self.calls.append("comp_info")
        return CompInfo(
            slug,
            self.title,
            self.deadline,
            self.max_daily,
            self.joined,
            self.code_only,
            self.submissions_disabled,
            self.merger_deadline,
            self.entry_deadline,
            self.metric,
            self.team_size,
            list(self.tags),
        )

    def data_files(self, slug: str) -> list[str]:
        if self.files is not None:
            return list(self.files)
        sample = [f"sample_submission{self.sample_value.ext}"] if self.sample_value else []
        return [*sample, "test.csv", "train.csv"]

    def pages(self, slug: str) -> dict[str, str]:
        return dict(self.pages_value)

    def _used_today(self) -> int:
        today = utc_day(self.now())
        return sum(1 for s in self._subs if utc_day(s.date) == today)

    def limits(self, slug: str) -> Limits:
        self.calls.append("limits")
        if self.limits_value is not None:
            return self.limits_value
        used = self._used_today()
        return Limits(used, self.max_daily, max(0, self.max_daily - used), len(self._subs))

    def selected(self, slug: str) -> list[int]:
        return list(self.selected_refs)

    def notebook_run(self, kernel: str, version: int) -> NotebookRun | None:
        return self.notebooks.get((kernel, version))

    def submissions(self, slug: str, all_pages: bool = False) -> list[Submission]:
        self.calls.append("submissions")
        return sorted(self._subs, key=lambda s: s.date, reverse=True)

    def leaderboard(self, slug: str, depth: int) -> list[LbRow]:
        self.calls.append("leaderboard")
        return rank_rows(self.lb)[:depth]

    def quota(self) -> Quota | None:
        self.calls.append("quota")
        return self.quota_value

    def sample(self, slug: str, name: str) -> Sample | None:
        return self.sample_value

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

    # -- notebook runs ---------------------------------------------------------
    def add_run(self, ref: str, version: int, status: str = "queued", accelerator: str = "gpu", **kw) -> FakeRun:
        run = FakeRun(status, accelerator=accelerator, **kw)
        self.runs[(ref, version)] = run
        return run

    def kernel_status(self, ref: str, version: int) -> NotebookRun:
        self.calls.append("kernel_status")
        run = self.runs.get((ref, version))
        return NotebookRun(run.status, run.failure) if run else NotebookRun("missing")

    def kernel_info(self, ref: str) -> KernelInfo | None:
        self.calls.append("kernel_info")
        versions = [v for (r, v) in self.runs if r == ref]
        if not versions:
            return None
        newest = max(versions)
        return KernelInfo(ref, ref.split("/")[1], newest, self.now(), self.runs[(ref, newest)].accelerator)

    def my_kernels(self, limit: int = 20) -> list[KernelInfo]:
        self.calls.append("my_kernels")
        return list(self.mine)[:limit]

    def kernel_output(self, ref: str, version: int) -> KernelOutput:
        self.calls.append("kernel_output")
        run = self.runs.get((ref, version))
        if run is None or run.status in ("queued", "running"):
            return KernelOutput("")
        files = [OutputFile(name, f"https://fake.kaggle/{ref}/v{version}/{name}") for name in run.files]
        return KernelOutput(run.log, files)

    def download(self, url: str, dest: Path, max_bytes: int) -> int:
        self.calls.append("download")
        self.downloaded.append(url)
        ref_v, name = url.removeprefix("https://fake.kaggle/").rsplit("/", 1)
        ref, v = ref_v.rsplit("/v", 1)
        data = self.runs[(ref, int(v))].files[name]
        if len(data) > max_bytes:
            return -1
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return len(data)

    def input_files(self, kind: str, ref: str) -> InputFiles:
        self.calls.append("input_files")
        return self.inputs.get((kind, ref), InputFiles("missing"))


class OfflineAdapter:
    """CK_OFFLINE=1: every Kaggle call is refused, so only saved data answers (ck log, lb history, watch --state)."""

    def __getattr__(self, name):
        def refuse(*args, **kwargs):
            raise ApiError(
                "CK_OFFLINE=1 is set, so ck won't call Kaggle.",
                "Unset CK_OFFLINE, or use what reads saved data: ck log, ck lb history, ck watch --state.",
                True,
                None,
                id="offline",
            )

        return refuse


@dataclass
class FakeRun:
    """A notebook version in the fake Kaggle: queued -> running -> complete / error, with a log and outputs."""

    status: str = "queued"
    failure: str = ""
    log: str = ""
    files: dict = field(default_factory=dict)  # name -> bytes
    accelerator: str = "gpu"
