"""Run one find pass: fetch configured sources, filter jobs, save them, close stale rows."""

from __future__ import annotations

import argparse
import asyncio
import os
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel

from job_agent.core.companies_file import load_companies
from job_agent.core.config import Settings, load_settings
from job_agent.core.errors import JobAgentError
from job_agent.core.http import HttpClient
from job_agent.core.log import get_logger
from job_agent.core.models import Company, CompanyEntry, RawJob, SaveReport, SearchTerm, name_key
from job_agent.core.schedule import ChildResult, FindSummary, summarize
from job_agent.plugins.filters.keyword import KeywordFilter
from job_agent.plugins.sources.ashby import AshbySource
from job_agent.plugins.sources.freehire import FreehireSource
from job_agent.plugins.sources.greenhouse import GreenhouseSource
from job_agent.plugins.sources.lever import LeverSource
from job_agent.plugins.storage.postgres import PostgresRepository

SETTINGS_PATH = Path("config/settings.yaml")
RUN_ID_PREFIX = "manual"

_log = get_logger(__name__)


class FindRunResult(BaseModel):
    """Result of one manual find pass."""

    run_id: str
    summary: FindSummary


class SourceTarget(BaseModel):
    """One configured company source target."""

    company: Company
    source: str
    slug: str


def configured_source_targets(
    entries: Sequence[CompanyEntry], stored_companies: Sequence[Company]
) -> list[SourceTarget]:
    """Return every ATS source configured in companies.jsonl, without relying on ats_type."""
    targets: list[SourceTarget] = []
    stored_by_key = {name_key(company.name): company for company in stored_companies}
    for entry in entries:
        if entry.active is False:
            continue
        company = stored_by_key.get(name_key(entry.name)) or Company(
            name=entry.name,
            origin="file",
            active=True,
        )
        if not company.active:
            continue
        if entry.greenhouse_token is not None:
            targets.append(
                SourceTarget(company=company, source="greenhouse", slug=entry.greenhouse_token)
            )
        if entry.ashby_org is not None:
            targets.append(SourceTarget(company=company, source="ashby", slug=entry.ashby_org))
        if entry.lever_site is not None:
            targets.append(SourceTarget(company=company, source="lever", slug=entry.lever_site))
    return targets


async def run_find(settings: Settings, *, run_id: str | None = None) -> FindRunResult:
    """Fetch all configured sources, save jobs and record the workflow run."""
    started_at = datetime.now(UTC)
    run_id = run_id or f"{RUN_ID_PREFIX}-{uuid4()}"
    repo = await PostgresRepository.connect(settings.app_database_url.get_secret_value())
    try:
        terms = await repo.list_search_terms()
        keyword_filter = KeywordFilter()
        async with HttpClient() as client:
            children = [
                await _run_freehire(settings, repo, client, keyword_filter, terms, started_at),
                *await _run_configured_sources(
                    settings, repo, client, keyword_filter, terms, started_at
                ),
            ]
        summary = summarize(children)
        await repo.record_workflow_run(
            "find",
            run_id,
            summary.ok,
            started_at,
            datetime.now(UTC),
            summary.model_dump(mode="json"),
        )
        return FindRunResult(run_id=run_id, summary=summary)
    finally:
        await repo.close()


async def _run_freehire(
    settings: Settings,
    repo: PostgresRepository,
    client: HttpClient,
    keyword_filter: KeywordFilter,
    terms: Sequence[SearchTerm],
    now: datetime,
) -> ChildResult:
    name = "freehire"
    try:
        jobs = await FreehireSource(settings.freehire, client).list_jobs()
        report = await _save(repo, keyword_filter, terms, jobs, now=now)
        return _child_ok(name, report)
    except Exception as exc:
        _log.warning("find_child_failed", extra={"child": name, "error": str(exc)})
        return ChildResult(name=name, ok=False, error=str(exc))


async def _run_configured_sources(
    settings: Settings,
    repo: PostgresRepository,
    client: HttpClient,
    keyword_filter: KeywordFilter,
    terms: Sequence[SearchTerm],
    now: datetime,
) -> list[ChildResult]:
    entries, errors = load_companies(settings.companies_file)
    for error in errors:
        _log.warning(
            "companies_file_line_skipped",
            extra={"line": error.line, "message": error.message},
        )
    if entries:
        await repo.sync_companies(entries)
    results: list[ChildResult] = []
    companies = await repo.list_companies(active_only=False)
    for target in configured_source_targets(entries, companies):
        results.append(
            await _run_target(settings, target, repo, client, keyword_filter, terms, now)
        )
    return results


async def _run_target(
    settings: Settings,
    target: SourceTarget,
    repo: PostgresRepository,
    client: HttpClient,
    keyword_filter: KeywordFilter,
    terms: Sequence[SearchTerm],
    now: datetime,
) -> ChildResult:
    name = f"{target.source}:{target.company.name}"
    try:
        jobs = await _list_target_jobs(settings, target, client)
        report = await _save(repo, keyword_filter, terms, jobs, now=now)
        if target.company.id is not None:
            await repo.mark_closed(
                target.company.id,
                target.source,
                {job.source_job_id for job in jobs},
                now=now,
            )
        return _child_ok(name, report)
    except Exception as exc:
        _log.warning("find_child_failed", extra={"child": name, "error": str(exc)})
        return ChildResult(name=name, ok=False, error=str(exc))


async def _list_target_jobs(
    settings: Settings, target: SourceTarget, client: HttpClient
) -> list[RawJob]:
    match target.source:
        case "greenhouse":
            company = target.company.model_copy(update={"ats_slug": target.slug})
            return await GreenhouseSource(settings.greenhouse, client).list_jobs(company)
        case "ashby":
            return await AshbySource(client).list_jobs(target.company, org=target.slug)
        case "lever":
            return await LeverSource(client).list_jobs(target.company, site=target.slug)
        case unknown:
            raise JobAgentError(f"unknown source {unknown!r}")


async def _save(
    repo: PostgresRepository,
    keyword_filter: KeywordFilter,
    terms: Sequence[SearchTerm],
    jobs: Sequence[RawJob],
    *,
    now: datetime,
) -> SaveReport:
    return await repo.save_jobs(
        [(job, keyword_filter.evaluate(job, terms)) for job in jobs],
        now=now,
    )


def _child_ok(name: str, report: SaveReport) -> ChildResult:
    return ChildResult(name=name, ok=True, inserted=report.inserted, updated=report.updated)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run one job find pass")
    parser.add_argument("--settings", type=Path, default=SETTINGS_PATH)
    parser.add_argument("--run-id")
    return parser


async def _main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    settings = load_settings(args.settings, os.environ)
    result = await run_find(settings, run_id=args.run_id)
    print(result.model_dump_json())
    return 0 if result.summary.ok else 1


def main() -> int:
    return asyncio.run(_main())


if __name__ == "__main__":
    raise SystemExit(main())
