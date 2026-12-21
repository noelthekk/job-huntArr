"""Lever job board source: paged postings from global or EU Lever API."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any
from urllib.parse import quote, urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from job_agent.core.errors import SourceError
from job_agent.core.http import HttpClient, strip_tracking
from job_agent.core.log import get_logger
from job_agent.core.models import Company, RawJob

_log = get_logger(__name__)

_DEFAULT_LIMIT = 100
_MAX_POSTINGS = 10_000
_GLOBAL_BASE_URL = "https://api.lever.co/v0"
_EU_BASE_URL = "https://api.eu.lever.co/v0"


def _require_parseable_url(url: str) -> str:
    try:
        urlsplit(url)
    except ValueError:
        raise ValueError("unparseable url") from None
    return url


Url = Annotated[str, AfterValidator(_require_parseable_url)]


class _LeverCategories(BaseModel):
    """Lever posting categories used by the app."""

    location: str | None = None
    team: str | None = None
    commitment: str | None = None


class _LeverPosting(BaseModel):
    """The fields this source reads from one Lever posting."""

    id: str
    text: str
    categories: _LeverCategories = Field(default_factory=_LeverCategories)
    workplaceType: str | None = None
    createdAt: int | None = None
    hostedUrl: Url | None = None
    applyUrl: Url | None = None
    descriptionPlain: str | None = None

    @field_validator("createdAt")
    @classmethod
    def _valid_created_at(cls, value: int | None) -> int | None:
        if value is None:
            return value
        try:
            datetime.fromtimestamp(value / 1000, UTC)
        except (OSError, OverflowError, ValueError):
            raise ValueError("createdAt out of range") from None
        return value

    @model_validator(mode="after")
    def _has_url(self) -> _LeverPosting:
        if self.hostedUrl is None and self.applyUrl is None:
            raise ValueError("missing hostedUrl/applyUrl")
        return self


class LeverSource:
    """Lists a company's open jobs from its public Lever job board."""

    name = "lever"

    def __init__(
        self,
        client: HttpClient,
        *,
        base_url: str = _GLOBAL_BASE_URL,
        eu_base_url: str = _EU_BASE_URL,
        limit: int = _DEFAULT_LIMIT,
    ) -> None:
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._eu_base_url = eu_base_url.rstrip("/")
        self._limit = limit

    async def list_jobs(self, company: Company, site: str | None = None) -> list[RawJob]:
        """Fetch every open job on the company's Lever board.

        `site` overrides `company.ats_slug`, so callers do not need to track ATS type in the DB.
        A 404 from the global API retries the EU API once. Raises ValueError when no site slug is
        available, and SourceError for HTTP or envelope failures.
        """
        token = site or company.ats_slug
        if not token:
            raise ValueError(f"company {company.name!r} has no Lever site slug")
        postings = await self._list_from_base(self._base_url, token)
        if postings is None:
            postings = await self._list_from_base(self._eu_base_url, token)
        if postings is None:
            return []
        return [_to_raw_job(posting, company.name, token) for posting in postings]

    async def _list_from_base(self, base_url: str, token: str) -> list[_LeverPosting] | None:
        postings: list[_LeverPosting] = []
        skip = 0
        while skip < _MAX_POSTINGS:
            url = f"{base_url}/postings/{quote(token, safe='')}"
            try:
                body = await self._client.get_json(
                    url,
                    params={"mode": "json", "limit": self._limit, "skip": skip},
                )
            except SourceError as exc:
                if exc.status_code == 404 and skip == 0:
                    return None
                raise
            page = _parse_page(body, token)
            postings.extend(page)
            if len(page) < self._limit:
                break
            skip += self._limit
        return postings


def _parse_page(body: Any, token: str) -> list[_LeverPosting]:
    if not isinstance(body, list):
        raise SourceError(f"unexpected response from Lever board {token!r}: expected a list")
    postings = [_parse_posting(entry, token) for entry in body]
    return [posting for posting in postings if posting is not None]


def _parse_posting(entry: Any, token: str) -> _LeverPosting | None:
    try:
        return _LeverPosting.model_validate(entry)
    except ValidationError as exc:
        _log.warning(
            "lever_job_skipped",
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


def _posted_at(created_at: int | None) -> datetime | None:
    return None if created_at is None else datetime.fromtimestamp(created_at / 1000, UTC)


def _to_raw_job(posting: _LeverPosting, company_name: str, token: str) -> RawJob:
    url = posting.hostedUrl or posting.applyUrl
    if url is None:
        raise AssertionError("validated Lever posting has neither hostedUrl nor applyUrl")
    return RawJob(
        source="lever",
        via="lever",
        source_job_id=posting.id,
        company_name=company_name,
        company_ats_token=token,
        title=posting.text,
        url=strip_tracking(url),
        location=posting.categories.location,
        work_mode=posting.workplaceType,
        category=posting.categories.team,
        employment_type=posting.categories.commitment,
        description=posting.descriptionPlain,
        posted_at=_posted_at(posting.createdAt),
        posted_at_approx=posting.createdAt is None,
        raw={},
    )
