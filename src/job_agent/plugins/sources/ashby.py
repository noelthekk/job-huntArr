"""Ashby job board source: every open job of one board in one request."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any
from urllib.parse import quote, urlsplit

from pydantic import AfterValidator, AwareDatetime, BaseModel, ValidationError, model_validator

from job_agent.core.errors import SourceError
from job_agent.core.http import HttpClient, strip_tracking
from job_agent.core.log import get_logger
from job_agent.core.models import Company, RawJob
from job_agent.plugins.sources.greenhouse import html_to_text

_log = get_logger(__name__)


def _require_parseable_url(url: str) -> str:
    try:
        urlsplit(url)
    except ValueError:
        raise ValueError("unparseable url") from None
    return url


def _to_utc(moment: datetime) -> datetime:
    try:
        return moment.astimezone(UTC)
    except OverflowError:
        raise ValueError("date out of range") from None


UtcDatetime = Annotated[AwareDatetime, AfterValidator(_to_utc)]
Url = Annotated[str, AfterValidator(_require_parseable_url)]


class _AshbyJob(BaseModel):
    """The fields this source reads from one Ashby posting."""

    id: str
    title: str
    location: str | None = None
    department: str | None = None
    team: str | None = None
    isRemote: bool | None = None
    workplaceType: str | None = None
    employmentType: str | None = None
    descriptionHtml: str | None = None
    descriptionPlain: str | None = None
    publishedAt: UtcDatetime | None = None
    jobUrl: Url | None = None
    applyUrl: Url | None = None

    @model_validator(mode="after")
    def _has_url(self) -> _AshbyJob:
        if self.jobUrl is None and self.applyUrl is None:
            raise ValueError("missing jobUrl/applyUrl")
        return self


class _AshbyBoard(BaseModel):
    """Ashby posting API response."""

    jobs: list[Any]


class AshbySource:
    """Lists a company's open jobs from its public Ashby job board."""

    name = "ashby"

    def __init__(self, client: HttpClient, base_url: str = "https://api.ashbyhq.com") -> None:
        self._base_url = base_url.rstrip("/")
        self._client = client

    async def list_jobs(self, company: Company, org: str | None = None) -> list[RawJob]:
        """Fetch every open job on the company's Ashby board.

        `org` overrides `company.ats_slug`, so callers do not need to track ATS type in the DB.
        Raises ValueError when neither value is available, and SourceError for HTTP or envelope
        failures.
        """
        token = org or company.ats_slug
        if not token:
            raise ValueError(f"company {company.name!r} has no Ashby org slug")
        url = f"{self._base_url}/posting-api/job-board/{quote(token, safe='')}"
        body = await self._client.get_json(url, params={"includeCompensation": "true"})
        board = _parse_board(body, token)
        jobs = (_parse_job(entry, token) for entry in board.jobs)
        return [_to_raw_job(job, company.name, token) for job in jobs if job is not None]


def _parse_board(body: Any, token: str) -> _AshbyBoard:
    try:
        return _AshbyBoard.model_validate(body)
    except ValidationError as exc:
        raise SourceError(
            f"unexpected response from Ashby board {token!r}: {exc.error_count()} invalid field(s)"
        ) from None


def _parse_job(entry: Any, token: str) -> _AshbyJob | None:
    try:
        return _AshbyJob.model_validate(entry)
    except ValidationError as exc:
        _log.warning(
            "ashby_job_skipped",
            extra={
                "board": token,
                "job_id": _entry_id(entry),
                "invalid_fields": _invalid_fields(exc),
            },
        )
        return None


def _entry_id(entry: Any) -> str | None:
    if isinstance(entry, dict) and isinstance(entry.get("id"), str):
        return entry["id"]
    return None


def _invalid_fields(exc: ValidationError) -> list[str]:
    return [".".join(str(part) for part in error["loc"]) or "<entry>" for error in exc.errors()]


def _description(job: _AshbyJob) -> str | None:
    if job.descriptionPlain is not None:
        return job.descriptionPlain
    if job.descriptionHtml is not None:
        return html_to_text(job.descriptionHtml)
    return None


def _work_mode(job: _AshbyJob) -> str | None:
    if job.workplaceType is not None:
        return job.workplaceType
    if job.isRemote is True:
        return "remote"
    if job.isRemote is False:
        return "onsite"
    return None


def _to_raw_job(job: _AshbyJob, company_name: str, token: str) -> RawJob:
    url = job.jobUrl or job.applyUrl
    if url is None:
        raise AssertionError("validated Ashby job has neither jobUrl nor applyUrl")
    return RawJob(
        source="ashby",
        via="ashby",
        source_job_id=job.id,
        company_name=company_name,
        company_ats_token=token,
        title=job.title,
        url=strip_tracking(url),
        location=job.location,
        work_mode=_work_mode(job),
        category=job.department or job.team,
        employment_type=job.employmentType,
        description=_description(job),
        posted_at=job.publishedAt,
        raw={},
    )
