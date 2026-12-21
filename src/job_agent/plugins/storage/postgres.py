"""Postgres storage for companies, search terms, jobs and workflow runs, through asyncpg.

Writes follow docs/PHASE1.md sections 6 and 6.1: re-ingesting jobs never touches the
user-owned columns (status, notes, applied, opened_at), and companies.jsonl only ever
flows from the file into the table. Every query is parameterized.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Self, cast

# asyncpg 0.32 ships no type hints and no py.typed marker, so mypy cannot analyse it.
import asyncpg  # type: ignore[import-untyped]

from job_agent.core.db_url import asyncpg_dsn
from job_agent.core.log import get_logger
from job_agent.core.models import (
    AtsType,
    Company,
    CompanyEntry,
    CompanyOrigin,
    JobStatus,
    MatchResult,
    OpenableJob,
    RawJob,
    SaveReport,
    SearchTerm,
    SyncReport,
    name_key,
)

_log = get_logger(__name__)

_POOL_MIN_SIZE = 1
_CONNECT_TIMEOUT_SECONDS = 10.0
_COMMAND_TIMEOUT_SECONDS = 60.0

# (company_id, source, source_job_id): the unique key of a jobs row.
_JobKey = tuple[int, str, str]

# --- companies ------------------------------------------------------------------

_SELECT_COMPANIES_FOR_SYNC = """
SELECT id, name, name_key, careers_url, ats_type, ats_slug, active, notes, origin, discovered_at
FROM companies
WHERE name_key = ANY($1::text[])
FOR UPDATE
"""

# Only new or changed rows are written, so file_synced_at marks the last sync that changed them.
_INSERT_FILE_COMPANY = """
INSERT INTO companies (
    name, name_key, careers_url, ats_type, ats_slug, active, notes, origin, file_synced_at
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, now())
"""

_UPDATE_FILE_COMPANY = """
UPDATE companies
SET careers_url = $2, ats_type = $3, ats_slug = $4, active = $5, notes = $6, origin = $7,
    file_synced_at = now()
WHERE id = $1
"""

# An existing company keeps its origin and discovered_at, and only gets ats_type/ats_slug
# when it has no slug.
_UPSERT_DISCOVERED_COMPANY = """
INSERT INTO companies (name, name_key, ats_type, ats_slug, origin, discovered_at)
VALUES ($1, $2, $3, $4, $5, now())
ON CONFLICT (name_key) DO UPDATE SET
    ats_type = CASE
        WHEN companies.ats_slug IS NULL AND EXCLUDED.ats_slug IS NOT NULL
        THEN EXCLUDED.ats_type
        ELSE companies.ats_type
    END,
    ats_slug = COALESCE(companies.ats_slug, EXCLUDED.ats_slug)
RETURNING id, name, careers_url, ats_type, ats_slug, active, notes, origin, discovered_at
"""

_LIST_COMPANIES = """
SELECT id, name, careers_url, ats_type, ats_slug, active, notes, origin, discovered_at
FROM companies
WHERE (active OR NOT $1::boolean) AND ($2::text IS NULL OR ats_type = $2::text)
ORDER BY name_key
"""

_SET_COMPANY_ATS = "UPDATE companies SET ats_type = $2, ats_slug = $3 WHERE id = $1"

_SELECT_COMPANY_IDS = "SELECT id, name_key FROM companies WHERE name_key = ANY($1::text[])"

# --- search terms ---------------------------------------------------------------

_LIST_SEARCH_TERMS = """
SELECT term, type, field, active
FROM search_terms
WHERE active OR NOT $1::boolean
ORDER BY id
"""

_DELETE_MISSING_SEARCH_TERMS = """
DELETE FROM search_terms
WHERE NOT EXISTS (
    SELECT 1
    FROM jsonb_to_recordset($1::jsonb) AS wanted(
        term text,
        type text,
        field text,
        active boolean
    )
    WHERE search_terms.term = wanted.term
      AND search_terms.type = wanted.type
      AND search_terms.field = wanted.field
)
"""

_UPSERT_SEARCH_TERM = """
INSERT INTO search_terms (term, type, field, active)
VALUES ($1, $2, $3, $4)
ON CONFLICT (term, type, field) DO UPDATE SET active = EXCLUDED.active
"""

# --- jobs -----------------------------------------------------------------------

# RawJob fields stored unchanged in the jobs column of the same name.
_JOB_SOURCE_COLUMNS: tuple[str, ...] = (
    "title",
    "url",
    "location",
    "location_verified",
    "work_mode",
    "seniority",
    "category",
    "employment_type",
    "visa_sponsorship",
    "salary_min",
    "salary_max",
    "salary_currency",
    "salary_period",
    "description",
    "posted_at",
    "posted_at_approx",
)

# Order of the upsert's parameters; _job_args builds its tuple in the same order.
_JOB_INSERT_COLUMNS: tuple[str, ...] = (
    "company_id",
    "source",
    "source_job_id",
    "via",
    *_JOB_SOURCE_COLUMNS,
    "matched",
    "filter_reasons",
    "first_seen_at",
    "last_seen_at",
)

# A freehire listing of a row Greenhouse last wrote: Greenhouse data wins.
_FREEHIRE_INTO_GREENHOUSE = "EXCLUDED.via = 'freehire' AND jobs.via = 'greenhouse'"


def _merged_source_column(column: str) -> str:
    """SET item for a source column: a freehire merge into a Greenhouse row only fills NULLs."""
    return (
        f"{column} = CASE WHEN {_FREEHIRE_INTO_GREENHOUSE} "
        f"THEN COALESCE(jobs.{column}, EXCLUDED.{column}) ELSE EXCLUDED.{column} END"
    )


def _upsert_job_sql() -> str:
    """Build the jobs upsert from the fixed column names above (never from values).

    The DO UPDATE list leaves out first_seen_at and the user-owned columns
    (status, notes, applied, opened_at), so re-ingest never writes them.
    """
    columns = ", ".join(_JOB_INSERT_COLUMNS)
    placeholders = ", ".join(f"${position}" for position in range(1, len(_JOB_INSERT_COLUMNS) + 1))
    updates = ",\n    ".join(
        (
            f"via = CASE WHEN {_FREEHIRE_INTO_GREENHOUSE} THEN jobs.via ELSE EXCLUDED.via END",
            *(_merged_source_column(column) for column in _JOB_SOURCE_COLUMNS),
            "matched = EXCLUDED.matched",
            "filter_reasons = EXCLUDED.filter_reasons",
            "last_seen_at = EXCLUDED.last_seen_at",
            "closed_at = NULL",
        )
    )
    return (
        f"INSERT INTO jobs ({columns})\n"
        f"VALUES ({placeholders})\n"
        "ON CONFLICT (company_id, source, source_job_id) DO UPDATE SET\n"
        f"    {updates}"
    )


_UPSERT_JOB = _upsert_job_sql()

_SELECT_EXISTING_JOB_KEYS = """
SELECT j.company_id, j.source, j.source_job_id
FROM jobs AS j
JOIN unnest($1::bigint[], $2::text[], $3::text[]) AS wanted(company_id, source, source_job_id)
    ON j.company_id = wanted.company_id
    AND j.source = wanted.source
    AND j.source_job_id = wanted.source_job_id
"""

_MARK_CLOSED = """
WITH closed AS (
    UPDATE jobs
    SET closed_at = $4
    WHERE company_id = $1
        AND source = $2
        AND closed_at IS NULL
        AND source_job_id <> ALL($3::text[])
    RETURNING 1
)
SELECT count(*) FROM closed
"""

_JOBS_TO_OPEN = """
SELECT j.id, j.title, c.name AS company, j.url, j.posted_at
FROM jobs AS j
JOIN companies AS c ON c.id = j.company_id
WHERE j.matched
    AND j.closed_at IS NULL
    AND j.status = $1
    AND ($2::boolean OR j.opened_at IS NULL)
    AND ($3::text IS NULL OR c.name_key = $3::text)
ORDER BY j.posted_at DESC NULLS LAST, j.first_seen_at DESC, j.id ASC
LIMIT $4
"""

_MARK_OPENED = "UPDATE jobs SET opened_at = $2 WHERE id = ANY($1::bigint[])"

# --- workflow runs --------------------------------------------------------------

_INSERT_WORKFLOW_RUN = """
INSERT INTO workflow_runs (workflow, run_id, ok, started_at, finished_at, summary)
VALUES ($1, $2, $3, $4, $5, $6::jsonb)
"""

_LAST_SUCCESSFUL_RUN = """
SELECT max(finished_at) FROM workflow_runs WHERE workflow = $1 AND ok
"""


# --- pure logic -----------------------------------------------------------------


@dataclass(frozen=True)
class _SyncPlan:
    """The writes a companies.jsonl sync needs, and the counts to report."""

    inserts: dict[str, Company]  # new companies, by name_key
    updates: list[Company]  # existing companies (with ids) whose fields changed
    report: SyncReport


def _apply_entry(current: Company | None, entry: CompanyEntry) -> Company:
    """Return the company after applying one companies.jsonl line (PHASE1.md 6.1).

    Only the fields the line sets change; the origin always becomes file.
    """
    base = current if current is not None else Company(name=entry.name, origin=CompanyOrigin.FILE)
    changes: dict[str, Any] = {"origin": CompanyOrigin.FILE}
    if entry.greenhouse_token is not None:
        changes["ats_type"] = AtsType.GREENHOUSE
        changes["ats_slug"] = entry.greenhouse_token
    if entry.ashby_org is not None:
        changes["ats_slug"] = entry.ashby_org
    if entry.lever_site is not None:
        changes["ats_slug"] = entry.lever_site
    if entry.careers_url is not None:
        changes["careers_url"] = entry.careers_url
    if entry.active is not None:
        changes["active"] = entry.active
    if entry.notes is not None:
        changes["notes"] = entry.notes
    return base.model_copy(update=changes)


def _plan_sync(stored: Mapping[str, Company], entries: Sequence[CompanyEntry]) -> _SyncPlan:
    """Work out the inserts, updates and counts for syncing `entries` over `stored`.

    Entries apply in order, so a repeated name counts as an update of the earlier one.
    """
    current = dict(stored)
    inserted = updated = unchanged = 0
    for entry in entries:
        key = name_key(entry.name)
        before = current.get(key)
        after = _apply_entry(before, entry)
        if before is None:
            inserted += 1
        elif after == before:
            unchanged += 1
        else:
            updated += 1
        current[key] = after
    return _SyncPlan(
        inserts={key: company for key, company in current.items() if key not in stored},
        updates=[
            company for key, company in current.items() if key in stored and company != stored[key]
        ],
        report=SyncReport(inserted=inserted, updated=updated, unchanged=unchanged),
    )


def _insert_company_args(key: str, company: Company) -> tuple[Any, ...]:
    """Parameters for _INSERT_FILE_COMPANY."""
    return (
        company.name,
        key,
        company.careers_url,
        company.ats_type.value,
        company.ats_slug,
        company.active,
        company.notes,
        company.origin.value,
    )


def _update_company_args(company: Company) -> tuple[Any, ...]:
    """Parameters for _UPDATE_FILE_COMPANY."""
    return (
        company.id,
        company.careers_url,
        company.ats_type.value,
        company.ats_slug,
        company.active,
        company.notes,
        company.origin.value,
    )


def _companies_wanted(jobs: Sequence[RawJob]) -> dict[str, tuple[str, str | None]]:
    """Map each job company's name_key to its name and the first ATS token seen for it."""
    wanted: dict[str, tuple[str, str | None]] = {}
    for job in jobs:
        key = name_key(job.company_name)
        name, token = wanted.get(key, (job.company_name, None))
        wanted[key] = (name, token if token is not None else job.company_ats_token)
    return wanted


def _job_args(key: _JobKey, job: RawJob, result: MatchResult, now: datetime) -> tuple[Any, ...]:
    """Parameters for _UPSERT_JOB, in _JOB_INSERT_COLUMNS order."""
    return (
        *key,
        job.via,
        *(getattr(job, column) for column in _JOB_SOURCE_COLUMNS),
        result.matched,
        list(result.reasons),
        now,
        now,
    )


def _count_saves(keys: Sequence[_JobKey], existing: set[_JobKey]) -> SaveReport:
    """Count inserts and updates for upserting `keys` in order over the `existing` rows."""
    seen = set(existing)
    inserted = 0
    for key in keys:
        if key not in seen:
            inserted += 1
            seen.add(key)
    return SaveReport(inserted=inserted, updated=len(keys) - inserted)


# --- IO helpers -----------------------------------------------------------------


async def _upsert_discovered_row(
    executor: asyncpg.Pool | asyncpg.Connection, name: str, ats_token: str | None
) -> asyncpg.Record:
    """Insert a freehire-discovered company or fill an existing one's empty ATS; return its row."""
    ats_type = AtsType.GREENHOUSE if ats_token is not None else AtsType.UNKNOWN
    return await executor.fetchrow(
        _UPSERT_DISCOVERED_COMPANY,
        name.strip(),
        name_key(name),
        ats_type.value,
        ats_token,
        CompanyOrigin.FREEHIRE.value,
    )


async def _resolve_company_ids(conn: asyncpg.Connection, jobs: Sequence[RawJob]) -> dict[str, int]:
    """Return the company id for each job company's name_key, creating missing companies."""
    wanted = _companies_wanted(jobs)
    rows = await conn.fetch(_SELECT_COMPANY_IDS, list(wanted))
    ids: dict[str, int] = {row["name_key"]: int(row["id"]) for row in rows}
    for key, (name, token) in wanted.items():
        if key not in ids:
            row = await _upsert_discovered_row(conn, name, token)
            ids[key] = int(row["id"])
    return ids


async def _existing_job_keys(conn: asyncpg.Connection, keys: Sequence[_JobKey]) -> set[_JobKey]:
    """Return which of `keys` already have a jobs row."""
    rows = await conn.fetch(
        _SELECT_EXISTING_JOB_KEYS,
        [key[0] for key in keys],
        [key[1] for key in keys],
        [key[2] for key in keys],
    )
    return {(int(row["company_id"]), row["source"], row["source_job_id"]) for row in rows}


# --- repository -----------------------------------------------------------------


class PostgresRepository:
    """Reads and writes the `app` database. Create with `connect`, release with `close`."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        """Wrap an open asyncpg pool. Use `connect` instead of calling this directly."""
        self._pool = pool

    @classmethod
    async def connect(cls, dsn: str) -> Self:
        """Open a connection pool to `dsn` (postgresql:// or postgresql+asyncpg://).

        Raises:
            ConfigError: the URL is not a Postgres URL.
            OSError, asyncpg.PostgresError: the database cannot be reached or refuses the login.
        """
        pool = await asyncpg.create_pool(
            asyncpg_dsn(dsn),
            min_size=_POOL_MIN_SIZE,
            timeout=_CONNECT_TIMEOUT_SECONDS,
            command_timeout=_COMMAND_TIMEOUT_SECONDS,
        )
        return cls(pool)

    async def close(self) -> None:
        """Close the pool, waiting for connections in use to be released."""
        await self._pool.close()

    # --- companies ----------------------------------------------------------

    async def sync_companies(self, entries: Sequence[CompanyEntry]) -> SyncReport:
        """Sync companies.jsonl entries into the table by name_key (PHASE1.md 6.1).

        New names are inserted with origin=file. Existing ones get only the fields the
        entry sets, and origin=file. Rows not in `entries` are untouched. Idempotent.

        Raises:
            asyncpg.PostgresError: the database rejected a write; nothing is written.
        """
        if not entries:
            return SyncReport()
        keys = sorted({name_key(entry.name) for entry in entries})
        async with self._pool.acquire() as conn, conn.transaction():
            rows = await conn.fetch(_SELECT_COMPANIES_FOR_SYNC, keys)
            stored = {row["name_key"]: Company.model_validate(dict(row)) for row in rows}
            plan = _plan_sync(stored, entries)
            if plan.inserts:
                await conn.executemany(
                    _INSERT_FILE_COMPANY,
                    [_insert_company_args(key, company) for key, company in plan.inserts.items()],
                )
            if plan.updates:
                await conn.executemany(
                    _UPDATE_FILE_COMPANY,
                    [_update_company_args(company) for company in plan.updates],
                )
        _log.info("companies synced", extra=plan.report.model_dump())
        return plan.report

    async def upsert_discovered_company(self, name: str, ats_token: str | None) -> Company:
        """Insert a company found by freehire discovery, or return the existing one.

        A new name_key gets origin=freehire. An existing company keeps its origin and
        only gets ats_type/ats_slug filled when it has no slug yet.

        Raises:
            asyncpg.PostgresError: the database rejected the write (for example a blank name).
        """
        row = await _upsert_discovered_row(self._pool, name, ats_token)
        return Company.model_validate(dict(row))

    async def list_companies(
        self, *, active_only: bool = True, ats_type: AtsType | None = None
    ) -> list[Company]:
        """Return companies ordered by name_key, optionally only active ones of one ATS type."""
        ats_value = ats_type.value if ats_type is not None else None
        rows = await self._pool.fetch(_LIST_COMPANIES, active_only, ats_value)
        return [Company.model_validate(dict(row)) for row in rows]

    async def set_company_ats(
        self, company_id: int, ats_type: AtsType, ats_slug: str | None
    ) -> None:
        """Set a company's ATS type and slug."""
        await self._pool.execute(_SET_COMPANY_ATS, company_id, ats_type.value, ats_slug)

    async def list_search_terms(self, *, active_only: bool = True) -> list[SearchTerm]:
        """Return the search terms, by default only the active ones."""
        rows = await self._pool.fetch(_LIST_SEARCH_TERMS, active_only)
        return [SearchTerm.model_validate(dict(row)) for row in rows]

    async def sync_search_terms(self, terms: Sequence[SearchTerm]) -> dict[str, int]:
        """Replace search_terms with the configured terms."""
        wanted = [term.model_dump(mode="json") for term in terms]
        async with self._pool.acquire() as conn, conn.transaction():
            result = await conn.execute(_DELETE_MISSING_SEARCH_TERMS, json.dumps(wanted))
            deleted = int(result.rsplit(" ", 1)[-1])
            await conn.executemany(
                _UPSERT_SEARCH_TERM,
                [(term.term, term.type.value, term.field.value, term.active) for term in terms],
            )
        return {"terms": len(terms), "deleted": deleted}

    # --- jobs ---------------------------------------------------------------

    async def save_jobs(
        self, jobs: Sequence[tuple[RawJob, MatchResult]], *, now: datetime
    ) -> SaveReport:
        """Upsert jobs by (company_id, source, source_job_id) in one transaction.

        Companies are resolved by name_key and created as freehire discoveries when
        missing. Existing rows get last_seen_at=now, closed_at cleared, matched and
        filter_reasons refreshed and source fields updated; a freehire job over a row
        Greenhouse wrote only fills NULL columns and keeps via='greenhouse'. status,
        notes, applied and opened_at are never written on an existing row.

        Raises:
            asyncpg.PostgresError: the database rejected a write; nothing is written.
        """
        if not jobs:
            return SaveReport()
        async with self._pool.acquire() as conn, conn.transaction():
            company_ids = await _resolve_company_ids(conn, [job for job, _ in jobs])
            keys: list[_JobKey] = [
                (company_ids[name_key(job.company_name)], job.source, job.source_job_id)
                for job, _ in jobs
            ]
            report = _count_saves(keys, await _existing_job_keys(conn, keys))
            await conn.executemany(
                _UPSERT_JOB,
                [
                    _job_args(key, job, result, now)
                    for key, (job, result) in zip(keys, jobs, strict=True)
                ],
            )
        _log.info("jobs saved", extra=report.model_dump())
        return report

    async def mark_closed(
        self, company_id: int, source: str, seen_ids: set[str], *, now: datetime
    ) -> int:
        """Close that company's open rows for `source` not in `seen_ids`; return how many."""
        closed = await self._pool.fetchval(_MARK_CLOSED, company_id, source, sorted(seen_ids), now)
        return int(closed)

    async def jobs_to_open(
        self,
        *,
        limit: int,
        status: JobStatus = JobStatus.NEW,
        company: str | None = None,
        reopen: bool = False,
    ) -> list[OpenableJob]:
        """Return up to `limit` open, matched jobs with `status`, newest first.

        Jobs already opened are left out unless `reopen`. `company` filters by name_key.
        """
        company_key = name_key(company) if company is not None else None
        rows = await self._pool.fetch(_JOBS_TO_OPEN, status.value, reopen, company_key, limit)
        return [OpenableJob.model_validate(dict(row)) for row in rows]

    async def mark_opened(self, job_ids: Sequence[int], *, at: datetime) -> None:
        """Set opened_at=`at` on the given job ids."""
        if not job_ids:
            return
        await self._pool.execute(_MARK_OPENED, list(job_ids), at)

    # --- workflow runs ------------------------------------------------------

    async def record_workflow_run(
        self,
        workflow: str,
        run_id: str,
        ok: bool,
        started_at: datetime,
        finished_at: datetime,
        summary: dict[str, Any],
    ) -> None:
        """Store one finished workflow run; `summary` is saved as jsonb.

        Raises:
            TypeError: `summary` is not JSON serialisable.
            asyncpg.PostgresError: the database rejected the row (finished before started).
        """
        await self._pool.execute(
            _INSERT_WORKFLOW_RUN,
            workflow,
            run_id,
            ok,
            started_at,
            finished_at,
            json.dumps(summary),
        )

    async def last_successful_run(self, workflow: str) -> datetime | None:
        """Return the latest finished_at of a successful run of `workflow`, or None."""
        finished_at = await self._pool.fetchval(_LAST_SUCCESSFUL_RUN, workflow)
        return cast("datetime | None", finished_at)
