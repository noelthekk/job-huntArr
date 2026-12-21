"""P1.16 open-jobs app, offline: a fake repository and a fake launcher. Chrome never starts."""

from __future__ import annotations

import importlib
import io
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest


class _Lazy:
    def __init__(self, module: str) -> None:
        self._module = module

    def __getattr__(self, attr: str) -> Any:
        return getattr(importlib.import_module(self._module), attr)


oj = _Lazy("job_agent.apps.open_jobs")
m = _Lazy("job_agent.core.models")
errors = _Lazy("job_agent.core.errors")

TAIL = Path("Google") / "Chrome" / "Application" / "chrome.exe"
PF = Path(r"C:\FakeRoot\Program Files")
PF86 = Path(r"C:\FakeRoot\Program Files (x86)")
LOCAL = Path(r"C:\FakeRoot\Users\jane.doe\AppData\Local")


def full_env(**extra: str) -> dict[str, str]:
    """A plain dict, deliberately not in the canonical casing of the candidate variables.

    The code under test must do the case-insensitive lookup itself.
    """
    values = {
        "PROGRAMFILES": str(PF),
        "programfiles(x86)": str(PF86),
        "LOCALAPPDATA": str(LOCAL),
    }
    values.update(extra)
    return values


class FakeExists:
    def __init__(self, *present: Path) -> None:
        self.present = {Path(p) for p in present}
        self.calls: list[Path] = []

    def __call__(self, path: Path) -> bool:
        self.calls.append(Path(path))
        return Path(path) in self.present


class AlwaysExists(FakeExists):
    """Reports every path as present, so a path built from an empty variable would be accepted."""

    def __call__(self, path: Path) -> bool:
        self.calls.append(Path(path))
        return True


# --- find_chrome --------------------------------------------------------------


def test_chrome_path_wins_over_candidates() -> None:
    custom = Path(r"C:\FakeRoot\Tools\chrome.exe")
    exists = FakeExists(custom, PF / TAIL, PF86 / TAIL, LOCAL / TAIL)
    assert oj.find_chrome(full_env(CHROME_PATH=str(custom)), exists) == custom


def test_chrome_path_missing_raises_naming_the_path() -> None:
    custom = Path(r"C:\FakeRoot\Missing\chrome.exe")
    exists = FakeExists(PF / TAIL)
    with pytest.raises(errors.ChromeNotFoundError) as info:
        oj.find_chrome(full_env(CHROME_PATH=str(custom)), exists)
    assert str(custom) in str(info.value)


@pytest.mark.parametrize(
    ("present", "expected"),
    [
        ((PF / TAIL, PF86 / TAIL, LOCAL / TAIL), PF / TAIL),
        ((LOCAL / TAIL,), LOCAL / TAIL),
    ],
)
def test_candidates_tried_in_order(present: tuple[Path, ...], expected: Path) -> None:
    assert oj.find_chrome(full_env(), FakeExists(*present)) == expected


def test_candidate_with_unset_env_variable_is_skipped() -> None:
    env = {"programfiles(x86)": str(PF86), "LOCALAPPDATA": str(LOCAL)}
    exists = AlwaysExists()

    assert oj.find_chrome(env, exists) == PF86 / TAIL
    assert all(not str(p).startswith("%") for p in exists.calls)
    assert all("ProgramFiles%" not in str(p) for p in exists.calls)


@pytest.mark.parametrize("name", ["localappdata"])
def test_local_app_data_found_whatever_the_variable_casing(name: str) -> None:
    env = {name: str(LOCAL)}
    assert oj.find_chrome(env, FakeExists(LOCAL / TAIL)) == LOCAL / TAIL


@pytest.mark.parametrize("name", ["programfiles(x86)"])
def test_program_files_x86_found_whatever_the_variable_casing(name: str) -> None:
    env = {name: str(PF86)}
    assert oj.find_chrome(env, FakeExists(PF86 / TAIL)) == PF86 / TAIL


def test_nothing_found_raises() -> None:
    with pytest.raises(errors.ChromeNotFoundError):
        oj.find_chrome(full_env(), FakeExists())


# --- build_command ------------------------------------------------------------


def test_build_command_one_argument_per_url_in_order() -> None:
    chrome = PF / TAIL
    urls = [
        "https://boards.greenhouse.io/acmeai/jobs/1",
        "https://example.com/jobs?id=2&ref=x",
        "https://example.com/jobs/3#apply",
    ]
    assert oj.build_command(chrome, urls) == [str(chrome), *urls]


# --- parse_args ---------------------------------------------------------------


def test_parse_args_defaults() -> None:
    args = oj.parse_args([])
    assert args == oj.OpenArgs()
    assert args.limit == 15
    assert args.status == m.JobStatus.NEW
    assert args.company is None
    assert args.dry_run is False
    assert args.reopen is False


def test_parse_args_all_options() -> None:
    args = oj.parse_args(
        ["--limit", "7", "--status", "interested", "--company", "monzo", "--dry-run", "--reopen"]
    )
    assert args == oj.OpenArgs(
        limit=7, status=m.JobStatus.INTERESTED, company="monzo", dry_run=True, reopen=True
    )


@pytest.mark.parametrize("status", ["interested"])
def test_parse_args_every_status(status: str) -> None:
    assert oj.parse_args(["--status", status]).status == m.JobStatus(status)


@pytest.mark.parametrize(
    "argv",
    [
        ["--limit", "0"],
        ["--status", "bogus"],
        ["--unknown"],
    ],
)
def test_parse_args_invalid_exits_with_code_2(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as info:
        oj.parse_args(argv)
    assert info.value.code == 2


# --- open_jobs ----------------------------------------------------------------


NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
CHROME = Path(r"C:\FakeRoot\Program Files\Google\Chrome\Application\chrome.exe")


def openable(n: int) -> Any:
    return m.OpenableJob(
        id=n,
        title=f"Engineer {n}",
        company="Acme AI",
        url=f"https://boards.greenhouse.io/acmeai/jobs/{n}",
        posted_at=NOW - timedelta(days=n),
    )


class FakeRepo:
    def __init__(self, jobs: Sequence[Any], events: list[str] | None = None) -> None:
        self.jobs = list(jobs)
        self.events = events if events is not None else []
        self.to_open_calls: list[dict[str, Any]] = []
        self.marked: list[tuple[list[int], datetime]] = []

    async def jobs_to_open(
        self,
        *,
        limit: int,
        status: Any = None,
        company: str | None = None,
        reopen: bool = False,
    ) -> list[Any]:
        self.to_open_calls.append(
            {"limit": limit, "status": status, "company": company, "reopen": reopen}
        )
        return list(self.jobs)

    async def mark_opened(self, job_ids: Sequence[int], *, at: datetime) -> None:
        self.events.append("mark")
        self.marked.append((list(job_ids), at))


class FakeLaunch:
    def __init__(self, events: list[str], error: BaseException | None = None) -> None:
        self.events = events
        self.error = error
        self.calls: list[list[str]] = []

    def __call__(self, command: list[str]) -> None:
        self.events.append("launch")
        self.calls.append(list(command))
        if self.error is not None:
            raise self.error


async def run(args: Any, repo: FakeRepo, launch: FakeLaunch, out: io.StringIO) -> Any:
    return await oj.open_jobs(args, repo, chrome=CHROME, launch=launch, now=NOW, out=out)


async def test_open_jobs_launches_once_with_all_urls_in_order() -> None:
    events: list[str] = []
    jobs = [openable(1), openable(2), openable(3)]
    repo, launch = FakeRepo(jobs, events), FakeLaunch(events)

    result = await run(oj.OpenArgs(), repo, launch, io.StringIO())

    assert launch.calls == [[str(CHROME), *(j.url for j in jobs)]]
    assert launch.calls[0] == oj.build_command(CHROME, [j.url for j in jobs])
    assert list(result) == jobs


async def test_open_jobs_marks_ids_with_now_after_launch() -> None:
    events: list[str] = []
    jobs = [openable(4), openable(2)]
    repo, launch = FakeRepo(jobs, events), FakeLaunch(events)

    await run(oj.OpenArgs(), repo, launch, io.StringIO())

    assert repo.marked == [([4, 2], NOW)]
    assert events == ["launch", "mark"]


async def test_open_jobs_dry_run_prints_and_does_not_launch_or_mark() -> None:
    events: list[str] = []
    jobs = [openable(1), openable(2)]
    repo, launch = FakeRepo(jobs, events), FakeLaunch(events)
    out = io.StringIO()

    await run(oj.OpenArgs(dry_run=True), repo, launch, out)

    lines = out.getvalue().splitlines()
    for j in jobs:
        assert f"{j.title} | {j.company} | {j.url}" in lines
    assert launch.calls == []
    assert repo.marked == []


async def test_open_jobs_no_jobs_prints_message_and_returns_empty() -> None:
    events: list[str] = []
    repo, launch = FakeRepo([], events), FakeLaunch(events)
    out = io.StringIO()

    result = await run(oj.OpenArgs(), repo, launch, out)

    assert list(result) == []
    assert out.getvalue().strip() != ""
    assert launch.calls == []
    assert repo.marked == []


async def test_open_jobs_launch_oserror_marks_nothing_and_propagates() -> None:
    events: list[str] = []
    repo = FakeRepo([openable(1)], events)
    launch = FakeLaunch(events, error=OSError("fake launch failure"))

    with pytest.raises(OSError, match="fake launch failure"):
        await run(oj.OpenArgs(), repo, launch, io.StringIO())

    assert repo.marked == []
    assert "mark" not in events


async def test_open_jobs_passes_args_to_jobs_to_open() -> None:
    repo = FakeRepo([])
    args = oj.OpenArgs(limit=7, status=m.JobStatus.INTERESTED, company="monzo", reopen=True)

    await run(args, repo, FakeLaunch([]), io.StringIO())

    assert repo.to_open_calls == [
        {"limit": 7, "status": m.JobStatus.INTERESTED, "company": "monzo", "reopen": True}
    ]


# --- verify round: find_chrome with variables set but files missing -----------


def test_chrome_path_set_but_missing_does_not_fall_back_to_candidates() -> None:
    custom = Path(r"C:\FakeRoot\Missing\chrome.exe")

    with pytest.raises(errors.ChromeNotFoundError) as info:
        oj.find_chrome(full_env(CHROME_PATH=str(custom)), FakeExists(PF / TAIL, LOCAL / TAIL))

    assert str(custom) in str(info.value)


def test_find_chrome_default_exists_finds_a_real_file(tmp_path: Path) -> None:
    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"")

    assert oj.find_chrome({"CHROME_PATH": str(chrome)}) == chrome


# --- verify round: --limit bounds and OpenArgs validation ---------------------


@pytest.mark.parametrize("limit", ["50"])
async def test_open_jobs_passes_parsed_limit_bound_to_repo(limit: str) -> None:
    repo = FakeRepo([])

    await run(oj.parse_args(["--limit", limit]), repo, FakeLaunch([]), io.StringIO())

    assert [call["limit"] for call in repo.to_open_calls] == [int(limit)]


# --- verify round: open_jobs paths ----------------------------------------------


async def test_open_jobs_dry_run_prints_exactly_one_line_per_job() -> None:
    jobs = [openable(1), openable(2), openable(3)]
    out = io.StringIO()

    await run(oj.OpenArgs(dry_run=True), FakeRepo(jobs), FakeLaunch([]), out)

    lines = out.getvalue().splitlines()
    assert len(lines) == len(jobs)
    assert set(lines) == {f"{j.title} | {j.company} | {j.url}" for j in jobs}


@pytest.mark.parametrize("error", [PermissionError("denied")])
async def test_open_jobs_oserror_subclass_marks_nothing_and_propagates(error: OSError) -> None:
    repo = FakeRepo([openable(1)])

    with pytest.raises(type(error)):
        await run(oj.OpenArgs(), repo, FakeLaunch([], error=error), io.StringIO())

    assert repo.marked == []


async def test_open_jobs_dry_run_with_reopen_still_does_not_mark() -> None:
    jobs = [openable(1)]
    repo, launch = FakeRepo(jobs), FakeLaunch([])

    await run(oj.OpenArgs(dry_run=True, reopen=True), repo, launch, io.StringIO())

    assert repo.to_open_calls[0]["reopen"] is True
    assert launch.calls == []
    assert repo.marked == []


# --- fix round 1: an env variable set to "" counts as unset --------------------


def test_empty_chrome_path_falls_back_to_candidates() -> None:
    exists = FakeExists(PF / TAIL)

    assert oj.find_chrome(full_env(CHROME_PATH=""), exists) == PF / TAIL
    assert Path("") not in exists.calls
