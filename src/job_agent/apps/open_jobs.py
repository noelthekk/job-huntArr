"""Open job links in Chrome as tabs, in bulk, and stamp them as opened.

This only launches Chrome with the posting URLs. It never clicks, fills or submits anything.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import NamedTuple, Protocol, TextIO

from pydantic import BaseModel, ConfigDict, Field

from job_agent.core.errors import ChromeNotFoundError
from job_agent.core.models import JobStatus, OpenableJob

CHROME_PATH_VARIABLE = "CHROME_PATH"
MIN_LIMIT = 1
MAX_LIMIT = 50
DEFAULT_LIMIT = 15
NO_JOBS_MESSAGE = "No jobs to open."

_CHROME_EXE = Path("Google") / "Chrome" / "Application" / "chrome.exe"


class ChromeCandidate(NamedTuple):
    """A standard Chrome install location: an environment variable's value plus a relative path."""

    variable: str
    relative_path: Path


CHROME_CANDIDATES: tuple[ChromeCandidate, ...] = (
    ChromeCandidate("ProgramFiles", _CHROME_EXE),
    ChromeCandidate("ProgramFiles(x86)", _CHROME_EXE),
    ChromeCandidate("LocalAppData", _CHROME_EXE),
)


class JobsToOpenRepository(Protocol):
    """The part of the job repository this app uses."""

    async def jobs_to_open(
        self,
        *,
        limit: int,
        status: JobStatus = JobStatus.NEW,
        company: str | None = None,
        reopen: bool = False,
    ) -> list[OpenableJob]:
        """Return the jobs to open, newest first, at most `limit`."""
        ...

    async def mark_opened(self, job_ids: Sequence[int], *, at: datetime) -> None:
        """Stamp the given jobs as opened at `at`."""
        ...


def _lookup_env(env: Mapping[str, str], name: str) -> str | None:
    """Return the non-empty value of `name` in `env`, matching the name case-insensitively."""
    wanted = name.casefold()
    for key, value in env.items():
        if key.casefold() == wanted and value:
            return value
    return None


def find_chrome(env: Mapping[str, str], exists: Callable[[Path], bool] = Path.exists) -> Path:
    """Return the Chrome executable: CHROME_PATH if set, else the first standard location found.

    Raises ChromeNotFoundError if CHROME_PATH is set but does not exist, or if no candidate exists.
    """
    override = _lookup_env(env, CHROME_PATH_VARIABLE)
    if override is not None:
        chrome = Path(override)
        if not exists(chrome):
            raise ChromeNotFoundError(f"{CHROME_PATH_VARIABLE} points to a missing file: {chrome}")
        return chrome

    for candidate in CHROME_CANDIDATES:
        root = _lookup_env(env, candidate.variable)
        if root is None:
            continue
        chrome = Path(root) / candidate.relative_path
        if exists(chrome):
            return chrome

    raise ChromeNotFoundError(
        f"Chrome was not found in its standard install locations; set {CHROME_PATH_VARIABLE}."
    )


def build_command(chrome: Path, urls: Sequence[str]) -> list[str]:
    """Return the Chrome command line: the executable, then each URL as its own argument."""
    return [str(chrome), *urls]


class OpenArgs(BaseModel):
    """Options for one open-jobs run."""

    model_config = ConfigDict(frozen=True)

    limit: int = Field(default=DEFAULT_LIMIT, ge=MIN_LIMIT, le=MAX_LIMIT)
    status: JobStatus = JobStatus.NEW
    company: str | None = None
    dry_run: bool = False
    reopen: bool = False


def _limit(value: str) -> int:
    """Parse --limit, rejecting anything outside MIN_LIMIT..MAX_LIMIT."""
    try:
        limit = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {value!r}") from None
    if not MIN_LIMIT <= limit <= MAX_LIMIT:
        raise argparse.ArgumentTypeError(f"must be between {MIN_LIMIT} and {MAX_LIMIT}: {limit}")
    return limit


def _build_parser() -> argparse.ArgumentParser:
    """Return the command-line parser for open-jobs."""
    parser = argparse.ArgumentParser(
        prog="open-jobs", description="Open the newest unopened matching jobs as Chrome tabs."
    )
    parser.add_argument("--limit", type=_limit, default=DEFAULT_LIMIT, help="jobs to open (1-50)")
    parser.add_argument(
        "--status",
        type=JobStatus,
        choices=list(JobStatus),
        default=JobStatus.NEW,
        help="open jobs with this status",
    )
    parser.add_argument("--company", default=None, help="only jobs from this company")
    parser.add_argument("--dry-run", action="store_true", help="print the links only")
    parser.add_argument("--reopen", action="store_true", help="include jobs already opened")
    return parser


def parse_args(argv: Sequence[str]) -> OpenArgs:
    """Parse command-line options. Invalid values exit with code 2 (argparse's usage error)."""
    namespace = _build_parser().parse_args(list(argv))
    return OpenArgs(
        limit=namespace.limit,
        status=namespace.status,
        company=namespace.company,
        dry_run=namespace.dry_run,
        reopen=namespace.reopen,
    )


def _format_job(job: OpenableJob) -> str:
    """Return the dry-run line for a job."""
    return f"{job.title} | {job.company} | {job.url}"


async def open_jobs(
    args: OpenArgs,
    repo: JobsToOpenRepository,
    *,
    chrome: Path,
    launch: Callable[[list[str]], None],
    now: datetime,
    out: TextIO,
) -> list[OpenableJob]:
    """Open the selected jobs in one Chrome launch, then mark them opened at `now`.

    With no jobs, writes a message and returns []. With dry_run, writes one line per job and
    neither launches nor marks. If `launch` raises OSError, nothing is marked and it propagates.
    """
    jobs = await repo.jobs_to_open(
        limit=args.limit, status=args.status, company=args.company, reopen=args.reopen
    )
    if not jobs:
        print(NO_JOBS_MESSAGE, file=out)
        return []

    if args.dry_run:
        for job in jobs:
            print(_format_job(job), file=out)
        return jobs

    launch(build_command(chrome, [job.url for job in jobs]))
    await repo.mark_opened([job.id for job in jobs], at=now)
    return jobs
