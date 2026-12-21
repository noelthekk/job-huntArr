"""P1.11 PostgresRepository against a real, migrated database (needs Postgres).

Only fake data. job_agent is imported lazily so a missing module fails each
test instead of breaking collection of the whole suite.
"""

from __future__ import annotations

import importlib
import json
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

import pytest

pytestmark = pytest.mark.db


class _Lazy:
    def __init__(self, module: str) -> None:
        self._module = module

    def __getattr__(self, attr: str) -> Any:
        return getattr(importlib.import_module(self._module), attr)


m = _Lazy("job_agent.core.models")


# --- helpers ------------------------------------------------------------------


@pytest.fixture
async def conn(db_url: str, repo: Any, asyncpg_dsn: Callable[[str], str]) -> AsyncIterator[Any]:
    """Raw connection for setting and reading columns the repository API does not expose.

    Depends on `repo` so the tables are already emptied.
    """
    import asyncpg

    c = await asyncpg.connect(asyncpg_dsn(db_url))
    try:
        yield c
    finally:
        await c.close()


def job(**overrides: Any) -> Any:
    data: dict[str, Any] = {
        "source": "greenhouse",
        "source_job_id": "1001",
        "via": "greenhouse",
        "company_name": "Acme AI",
        "company_ats_token": "acmeai",
        "title": "Backend Engineer",
        "url": "https://boards.greenhouse.io/acmeai/jobs/1001",
        "location": "London",
        "posted_at": datetime(2026, 11, 20, 8, 0, tzinfo=UTC),
    }
    data.update(overrides)
    if "url" not in overrides:
        data["url"] = f"https://boards.greenhouse.io/acmeai/jobs/{data['source_job_id']}"
    return m.RawJob(**data)


def matched() -> Any:
    return m.MatchResult(matched=True, reasons=[])


def unmatched(*reasons: str) -> Any:
    return m.MatchResult(matched=False, reasons=list(reasons) or ["no include match in title"])


async def job_row(conn: Any, source_job_id: str, source: str = "greenhouse") -> Any:
    return await conn.fetchrow(
        "SELECT * FROM jobs WHERE source = $1 AND source_job_id = $2", source, source_job_id
    )


async def job_id(conn: Any, source_job_id: str, source: str = "greenhouse") -> int:
    row = await job_row(conn, source_job_id, source)
    assert row is not None
    return int(row["id"])


async def set_user_fields(conn: Any, row_id: int, opened_at: datetime) -> None:
    """Set the user-owned columns to non-default values (applied is boolean per the contract)."""
    await conn.execute(
        "UPDATE jobs SET status = 'applied', notes = 'fake note', applied = true, opened_at = $2 "
        "WHERE id = $1",
        row_id,
        opened_at,
    )


async def companies_by_key(repo: Any) -> dict[str, Any]:
    rows = await repo.list_companies(active_only=False)
    return {m.name_key(c.name): c for c in rows}


CompanyTimestamp = Literal["discovered_at", "file_synced_at"]

# A fixed instant far from the database clock, so "left unchanged" is unambiguous.
_OLD_INSTANT = datetime(2020, 1, 1, tzinfo=UTC)

# How far a database-set timestamp may lag the later `SELECT now()` on a slow machine.
_CLOCK_TOLERANCE = timedelta(seconds=5)


async def company_timestamp(conn: Any, key: str, column: CompanyTimestamp) -> datetime | None:
    value: datetime | None = await conn.fetchval(
        f"SELECT {column} FROM companies WHERE name_key = $1", key
    )
    return value


async def set_company_timestamp(
    conn: Any, key: str, column: CompanyTimestamp, value: datetime
) -> None:
    await conn.execute(f"UPDATE companies SET {column} = $2 WHERE name_key = $1", key, value)


async def assert_near_database_now(conn: Any, value: datetime | None) -> None:
    database_now: datetime = await conn.fetchval("SELECT now()")
    assert value is not None
    assert timedelta(0) <= database_now - value <= _CLOCK_TOLERANCE


# --- sync_companies -----------------------------------------------------------


async def test_sync_inserts_new_names_with_origin_file(repo: Any) -> None:
    report = await repo.sync_companies(
        [m.CompanyEntry(name="Monzo", greenhouse_token="monzo"), m.CompanyEntry(name="Wise")]
    )
    assert report == m.SyncReport(inserted=2, updated=0, unchanged=0)
    companies = await companies_by_key(repo)
    assert set(companies) == {"monzo", "wise"}
    assert all(c.origin == m.CompanyOrigin.FILE for c in companies.values())


async def test_sync_greenhouse_token_sets_ats_type_and_slug(repo: Any) -> None:
    await repo.sync_companies(
        [m.CompanyEntry(name="Monzo", greenhouse_token="monzo"), m.CompanyEntry(name="Wise")]
    )
    companies = await companies_by_key(repo)
    assert companies["monzo"].ats_type == m.AtsType.GREENHOUSE
    assert companies["monzo"].ats_slug == "monzo"
    assert companies["wise"].ats_type == m.AtsType.UNKNOWN
    assert companies["wise"].ats_slug is None


async def test_sync_greenhouse_token_on_existing_company(repo: Any) -> None:
    await repo.upsert_discovered_company("Acme AI", None)
    report = await repo.sync_companies([m.CompanyEntry(name="Acme AI", greenhouse_token="acmeai")])
    assert report.updated == 1
    acme = (await companies_by_key(repo))["acme ai"]
    assert acme.ats_type == m.AtsType.GREENHOUSE
    assert acme.ats_slug == "acmeai"


async def test_sync_stores_careers_url_and_notes(repo: Any) -> None:
    await repo.sync_companies(
        [
            m.CompanyEntry(
                name="Acme AI",
                careers_url="https://careers.example.com/acme",
                notes="fake note",
            )
        ]
    )
    acme = (await companies_by_key(repo))["acme ai"]
    assert acme.careers_url == "https://careers.example.com/acme"
    assert acme.notes == "fake note"
    assert acme.active is True


async def test_sync_updates_only_the_fields_the_entry_sets(repo: Any) -> None:
    await repo.sync_companies(
        [
            m.CompanyEntry(
                name="Acme AI",
                greenhouse_token="acmeai",
                careers_url="https://careers.example.com/acme",
                notes="first note",
            )
        ]
    )
    report = await repo.sync_companies([m.CompanyEntry(name="  acme   AI ", notes="second note")])
    assert report == m.SyncReport(inserted=0, updated=1, unchanged=0)
    companies = await companies_by_key(repo)
    assert len(companies) == 1
    acme = companies["acme ai"]
    assert acme.notes == "second note"
    assert acme.careers_url == "https://careers.example.com/acme"
    assert acme.ats_type == m.AtsType.GREENHOUSE
    assert acme.ats_slug == "acmeai"
    assert acme.active is True


async def test_sync_existing_freehire_company_becomes_origin_file(repo: Any) -> None:
    await repo.upsert_discovered_company("Acme AI", "acmeai")
    report = await repo.sync_companies([m.CompanyEntry(name="acme ai", notes="fake note")])
    assert report.inserted == 0
    assert report.updated == 1
    acme = (await companies_by_key(repo))["acme ai"]
    assert acme.origin == m.CompanyOrigin.FILE
    assert acme.notes == "fake note"
    assert acme.ats_type == m.AtsType.GREENHOUSE
    assert acme.ats_slug == "acmeai"


async def test_sync_active_false_switches_off_and_keeps_jobs(
    repo: Any, conn: Any, now: datetime
) -> None:
    await repo.sync_companies([m.CompanyEntry(name="Old Co")])
    await repo.save_jobs([(job(company_name="Old Co", source_job_id="501"), matched())], now=now)
    row_id = await job_id(conn, "501")
    await set_user_fields(conn, row_id, now)

    report = await repo.sync_companies([m.CompanyEntry(name="Old Co", active=False)])

    assert report.updated == 1
    old = (await companies_by_key(repo))["old co"]
    assert old.active is False
    assert "old co" not in {m.name_key(c.name) for c in await repo.list_companies()}
    row = await job_row(conn, "501")
    assert row is not None
    assert row["status"] == "applied"
    assert row["notes"] == "fake note"
    assert row["applied"] is True


async def test_sync_leaves_rows_not_in_entries_untouched(repo: Any) -> None:
    await repo.sync_companies([m.CompanyEntry(name="Monzo", notes="keep me")])
    discovered = await repo.upsert_discovered_company("Other Co", "otherco")
    before = await companies_by_key(repo)

    await repo.sync_companies([m.CompanyEntry(name="Wise")])

    after = await companies_by_key(repo)
    assert after["monzo"] == before["monzo"]
    assert after["other co"] == before["other co"]
    assert after["other co"].origin == m.CompanyOrigin.FREEHIRE
    assert after["other co"].id == discovered.id


async def test_sync_second_identical_run_reports_unchanged(repo: Any) -> None:
    entries = [
        m.CompanyEntry(name="Monzo", greenhouse_token="monzo"),
        m.CompanyEntry(name="Wise", careers_url="https://careers.example.com/wise"),
        m.CompanyEntry(name="Old Co", active=False, notes="fake note"),
    ]
    first = await repo.sync_companies(entries)
    snapshot = await companies_by_key(repo)
    second = await repo.sync_companies(entries)

    assert first == m.SyncReport(inserted=3, updated=0, unchanged=0)
    assert second == m.SyncReport(inserted=0, updated=0, unchanged=3)
    assert await companies_by_key(repo) == snapshot


async def test_sync_insert_sets_file_synced_at(repo: Any, conn: Any) -> None:
    await repo.sync_companies([m.CompanyEntry(name="Monzo")])

    await assert_near_database_now(conn, await company_timestamp(conn, "monzo", "file_synced_at"))


async def test_sync_update_sets_file_synced_at(repo: Any, conn: Any) -> None:
    await repo.sync_companies([m.CompanyEntry(name="Monzo")])
    await set_company_timestamp(conn, "monzo", "file_synced_at", _OLD_INSTANT)

    await repo.sync_companies([m.CompanyEntry(name="Monzo", notes="fake note")])

    await assert_near_database_now(conn, await company_timestamp(conn, "monzo", "file_synced_at"))


async def test_sync_unchanged_row_keeps_file_synced_at(repo: Any, conn: Any) -> None:
    entries = [m.CompanyEntry(name="Monzo", greenhouse_token="monzo", notes="fake note")]
    await repo.sync_companies(entries)
    await set_company_timestamp(conn, "monzo", "file_synced_at", _OLD_INSTANT)

    report = await repo.sync_companies(entries)

    assert report == m.SyncReport(inserted=0, updated=0, unchanged=1)
    assert await company_timestamp(conn, "monzo", "file_synced_at") == _OLD_INSTANT


# --- upsert_discovered_company ------------------------------------------------


async def test_upsert_discovered_new_company_gets_origin_freehire(repo: Any) -> None:
    company = await repo.upsert_discovered_company("Acme AI", "acmeai")
    assert company.id is not None
    assert company.name == "Acme AI"
    assert company.origin == m.CompanyOrigin.FREEHIRE
    assert company.ats_type == m.AtsType.GREENHOUSE
    assert company.ats_slug == "acmeai"


async def test_upsert_discovered_new_company_without_token(repo: Any) -> None:
    company = await repo.upsert_discovered_company("Wise", None)
    assert company.origin == m.CompanyOrigin.FREEHIRE
    assert company.ats_type == m.AtsType.UNKNOWN
    assert company.ats_slug is None


async def test_upsert_discovered_existing_keeps_origin_and_fields(repo: Any) -> None:
    await repo.sync_companies(
        [
            m.CompanyEntry(
                name="Monzo",
                greenhouse_token="monzo",
                careers_url="https://careers.example.com/monzo",
                notes="fake note",
            )
        ]
    )
    company = await repo.upsert_discovered_company("  MONZO ", "monzo-other")

    assert company.origin == m.CompanyOrigin.FILE
    assert company.ats_slug == "monzo"
    stored = await companies_by_key(repo)
    assert len(stored) == 1
    monzo = stored["monzo"]
    assert monzo.origin == m.CompanyOrigin.FILE
    assert monzo.ats_type == m.AtsType.GREENHOUSE
    assert monzo.ats_slug == "monzo"
    assert monzo.careers_url == "https://careers.example.com/monzo"
    assert monzo.notes == "fake note"


async def test_upsert_discovered_existing_fills_only_empty_ats(repo: Any) -> None:
    await repo.sync_companies([m.CompanyEntry(name="Wise", notes="fake note")])
    company = await repo.upsert_discovered_company("wise", "wise")

    assert company.ats_type == m.AtsType.GREENHOUSE
    assert company.ats_slug == "wise"
    wise = (await companies_by_key(repo))["wise"]
    assert wise.ats_type == m.AtsType.GREENHOUSE
    assert wise.ats_slug == "wise"
    assert wise.origin == m.CompanyOrigin.FILE
    assert wise.notes == "fake note"


async def test_upsert_discovered_existing_freehire_keeps_origin(repo: Any) -> None:
    first = await repo.upsert_discovered_company("Acme AI", None)
    second = await repo.upsert_discovered_company("acme ai", None)
    assert second.id == first.id
    assert second.origin == m.CompanyOrigin.FREEHIRE
    assert len(await companies_by_key(repo)) == 1


async def test_upsert_discovered_new_company_sets_discovered_at(repo: Any, conn: Any) -> None:
    await repo.upsert_discovered_company("Acme AI", "acmeai")

    await assert_near_database_now(conn, await company_timestamp(conn, "acme ai", "discovered_at"))


async def test_upsert_discovered_existing_keeps_discovered_at(repo: Any, conn: Any) -> None:
    await repo.upsert_discovered_company("Acme AI", None)
    await set_company_timestamp(conn, "acme ai", "discovered_at", _OLD_INSTANT)

    await repo.upsert_discovered_company("acme ai", "acmeai")

    assert await company_timestamp(conn, "acme ai", "discovered_at") == _OLD_INSTANT


# --- list_companies, set_company_ats, list_search_terms -----------------------


async def test_list_companies_filters(repo: Any) -> None:
    await repo.sync_companies(
        [
            m.CompanyEntry(name="Monzo", greenhouse_token="monzo"),
            m.CompanyEntry(name="Wise"),
            m.CompanyEntry(name="Old Co", greenhouse_token="oldco", active=False),
        ]
    )
    active = {c.name for c in await repo.list_companies()}
    everything = {c.name for c in await repo.list_companies(active_only=False)}
    greenhouse = {c.name for c in await repo.list_companies(ats_type=m.AtsType.GREENHOUSE)}
    assert active == {"Monzo", "Wise"}
    assert everything == {"Monzo", "Wise", "Old Co"}
    assert greenhouse == {"Monzo"}


async def test_set_company_ats(repo: Any) -> None:
    company = await repo.upsert_discovered_company("Wise", None)
    await repo.set_company_ats(company.id, m.AtsType.GREENHOUSE, "wise")
    wise = (await companies_by_key(repo))["wise"]
    assert wise.ats_type == m.AtsType.GREENHOUSE
    assert wise.ats_slug == "wise"


async def test_list_search_terms_includes_the_seed(repo: Any) -> None:
    terms = await repo.list_search_terms()
    assert any(t.type == m.TermType.INCLUDE and t.active for t in terms)
    assert all(t.active for t in terms)


# --- save_jobs ----------------------------------------------------------------


async def test_save_jobs_inserts_new_rows(repo: Any, conn: Any, now: datetime) -> None:
    report = await repo.save_jobs(
        [
            (job(source_job_id="1001"), matched()),
            (job(source_job_id="1002"), unmatched("no include match in title")),
        ],
        now=now,
    )
    assert report == m.SaveReport(inserted=2, updated=0)
    row = await job_row(conn, "1001")
    assert row["status"] == "new"
    assert row["first_seen_at"] == now
    assert row["last_seen_at"] == now
    assert row["closed_at"] is None
    assert row["matched"] is True
    assert row["filter_reasons"] == []
    other = await job_row(conn, "1002")
    assert other["matched"] is False
    assert other["filter_reasons"] == ["no include match in title"]


async def test_save_jobs_second_run_counts_updates(repo: Any, conn: Any, now: datetime) -> None:
    batch = [(job(source_job_id="1001"), matched()), (job(source_job_id="1002"), matched())]
    await repo.save_jobs(batch, now=now)
    later = now + timedelta(days=1)
    report = await repo.save_jobs(batch, now=later)
    assert report == m.SaveReport(inserted=0, updated=2)
    assert await conn.fetchval("SELECT count(*) FROM jobs") == 2
    row = await job_row(conn, "1001")
    assert row["first_seen_at"] == now
    assert row["last_seen_at"] == later


async def test_save_jobs_mixed_insert_and_update(repo: Any, now: datetime) -> None:
    await repo.save_jobs([(job(source_job_id="1001"), matched())], now=now)
    report = await repo.save_jobs(
        [(job(source_job_id="1001"), matched()), (job(source_job_id="1002"), matched())],
        now=now + timedelta(hours=1),
    )
    assert report == m.SaveReport(inserted=1, updated=1)


async def test_save_jobs_updates_source_fields(repo: Any, conn: Any, now: datetime) -> None:
    await repo.save_jobs([(job(title="Backend Engineer", location="London"), matched())], now=now)
    await repo.save_jobs(
        [(job(title="Senior Backend Engineer", location="Remote, UK"), matched())],
        now=now + timedelta(days=1),
    )
    row = await job_row(conn, "1001")
    assert row["title"] == "Senior Backend Engineer"
    assert row["location"] == "Remote, UK"


async def test_save_jobs_never_overwrites_user_owned_columns(
    repo: Any, conn: Any, now: datetime
) -> None:
    await repo.save_jobs([(job(), matched())], now=now)
    row_id = await job_id(conn, "1001")
    opened = now + timedelta(hours=2)
    await set_user_fields(conn, row_id, opened)

    await repo.save_jobs([(job(title="Changed title"), unmatched())], now=now + timedelta(days=1))

    row = await job_row(conn, "1001")
    assert row["status"] == "applied"
    assert row["notes"] == "fake note"
    assert row["applied"] is True
    assert row["opened_at"] == opened


async def test_save_jobs_clears_closed_at_on_resight(repo: Any, conn: Any, now: datetime) -> None:
    await repo.save_jobs([(job(), matched())], now=now)
    company = (await companies_by_key(repo))["acme ai"]
    assert await repo.mark_closed(company.id, "greenhouse", set(), now=now) == 1
    assert (await job_row(conn, "1001"))["closed_at"] == now

    await repo.save_jobs([(job(), matched())], now=now + timedelta(days=1))

    assert (await job_row(conn, "1001"))["closed_at"] is None


async def test_save_jobs_refreshes_matched_and_filter_reasons(
    repo: Any, conn: Any, now: datetime
) -> None:
    await repo.save_jobs([(job(), matched())], now=now)
    await repo.save_jobs(
        [(job(), unmatched("excluded: 'intern' in title"))], now=now + timedelta(days=1)
    )
    row = await job_row(conn, "1001")
    assert row["matched"] is False
    assert row["filter_reasons"] == ["excluded: 'intern' in title"]

    await repo.save_jobs([(job(), matched())], now=now + timedelta(days=2))
    row = await job_row(conn, "1001")
    assert row["matched"] is True
    assert row["filter_reasons"] == []


async def test_save_jobs_freehire_fills_null_columns_and_refreshes_match_of_greenhouse_row(
    repo: Any, conn: Any, now: datetime
) -> None:
    await repo.save_jobs(
        [(job(title="Backend Engineer", location="London", seniority=None), matched())], now=now
    )
    via_freehire = job(
        via="freehire",
        title="Backend Engineer (freehire title)",
        location="Somewhere else",
        seniority="senior",
        category="engineering",
    )
    report = await repo.save_jobs([(via_freehire, unmatched("x"))], now=now + timedelta(days=1))

    assert report == m.SaveReport(inserted=0, updated=1)
    assert await conn.fetchval("SELECT count(*) FROM jobs") == 1
    row = await job_row(conn, "1001")
    assert row["matched"] is False
    assert row["filter_reasons"] == ["x"]
    assert row["title"] == "Backend Engineer"
    assert row["location"] == "London"
    assert row["seniority"] == "senior"
    assert row["category"] == "engineering"
    assert row["via"] == "greenhouse"


async def test_save_jobs_greenhouse_overwrites_freehire_written_row(
    repo: Any, conn: Any, now: datetime
) -> None:
    via_freehire = job(
        via="freehire",
        title="Backend Engineer (freehire title)",
        location="Somewhere else",
        url="https://boards.greenhouse.io/acmeai/jobs/1001?from=freehire",
    )
    await repo.save_jobs([(via_freehire, matched())], now=now)
    via_greenhouse = job(title="Backend Engineer", location="London")

    report = await repo.save_jobs([(via_greenhouse, matched())], now=now + timedelta(days=1))

    assert report == m.SaveReport(inserted=0, updated=1)
    row = await job_row(conn, "1001")
    assert row["via"] == "greenhouse"
    assert row["title"] == "Backend Engineer"
    assert row["location"] == "London"
    assert row["url"] == "https://boards.greenhouse.io/acmeai/jobs/1001"


async def test_save_jobs_freehire_over_freehire_written_row_updates_fields_and_keeps_via(
    repo: Any, conn: Any, now: datetime
) -> None:
    first = job(via="freehire", title="First title", location="First location")
    await repo.save_jobs([(first, matched())], now=now)
    second = job(via="freehire", title="Second title", location="Second location")

    await repo.save_jobs([(second, matched())], now=now + timedelta(days=1))

    row = await job_row(conn, "1001")
    assert row["via"] == "freehire"
    assert row["title"] == "Second title"
    assert row["location"] == "Second location"


async def test_save_jobs_resolves_company_by_name_key(repo: Any, conn: Any, now: datetime) -> None:
    await repo.sync_companies([m.CompanyEntry(name="Acme AI")])
    await repo.save_jobs([(job(company_name="  acme   AI "), matched())], now=now)
    companies = await companies_by_key(repo)
    assert set(companies) == {"acme ai"}
    assert (await job_row(conn, "1001"))["company_id"] == companies["acme ai"].id


async def test_save_jobs_creates_missing_company(repo: Any, conn: Any, now: datetime) -> None:
    await repo.save_jobs(
        [(job(company_name="Brand New Co", company_ats_token=None), matched())], now=now
    )
    companies = await companies_by_key(repo)
    assert "brand new co" in companies
    assert companies["brand new co"].origin == m.CompanyOrigin.FREEHIRE
    assert (await job_row(conn, "1001"))["company_id"] == companies["brand new co"].id


async def test_save_jobs_same_id_different_source_or_company_are_separate(
    repo: Any, conn: Any, now: datetime
) -> None:
    report = await repo.save_jobs(
        [
            (job(source_job_id="1001"), matched()),
            (job(source_job_id="1001", source="freehire", via="freehire"), matched()),
            (job(source_job_id="1001", company_name="Other Co"), matched()),
        ],
        now=now,
    )
    assert report == m.SaveReport(inserted=3, updated=0)
    assert await conn.fetchval("SELECT count(*) FROM jobs") == 3


# --- mark_closed --------------------------------------------------------------


async def test_mark_closed_closes_unseen_rows_only(repo: Any, conn: Any, now: datetime) -> None:
    await repo.save_jobs(
        [
            (job(source_job_id="1"), matched()),
            (job(source_job_id="2"), matched()),
            (job(source_job_id="3"), matched()),
            (job(source_job_id="9", source="freehire", via="freehire"), matched()),
            (job(source_job_id="2", company_name="Other Co"), matched()),
        ],
        now=now,
    )
    acme = (await companies_by_key(repo))["acme ai"]
    closed_at = now + timedelta(days=1)

    count = await repo.mark_closed(acme.id, "greenhouse", {"1"}, now=closed_at)

    assert count == 2
    assert (await job_row(conn, "1"))["closed_at"] is None
    assert (await job_row(conn, "3"))["closed_at"] == closed_at
    assert (await job_row(conn, "9", source="freehire"))["closed_at"] is None
    other = await conn.fetchrow(
        "SELECT j.closed_at FROM jobs j JOIN companies c ON c.id = j.company_id "
        "WHERE c.name_key = 'other co'"
    )
    assert other["closed_at"] is None


async def test_mark_closed_skips_already_closed(repo: Any, conn: Any, now: datetime) -> None:
    await repo.save_jobs(
        [(job(source_job_id="1"), matched()), (job(source_job_id="2"), matched())], now=now
    )
    acme = (await companies_by_key(repo))["acme ai"]
    first_close = now + timedelta(days=1)
    assert await repo.mark_closed(acme.id, "greenhouse", {"1"}, now=first_close) == 1
    assert await repo.mark_closed(acme.id, "greenhouse", {"1"}, now=now + timedelta(days=2)) == 0
    assert (await job_row(conn, "2"))["closed_at"] == first_close


# --- workflow_runs ------------------------------------------------------------


async def test_record_workflow_run_round_trip(repo: Any, conn: Any, now: datetime) -> None:
    finished = now + timedelta(minutes=3)
    await repo.record_workflow_run("find", "run-1", True, now, finished, {"inserted": 4})
    row = await conn.fetchrow("SELECT * FROM workflow_runs WHERE run_id = 'run-1'")
    assert row["workflow"] == "find"
    assert row["ok"] is True
    assert row["started_at"] == now
    assert row["finished_at"] == finished
    assert json.loads(row["summary"]) == {"inserted": 4}
    assert await repo.last_successful_run("find") == finished


async def test_last_successful_run_none_when_never_run(repo: Any) -> None:
    assert await repo.last_successful_run("find") is None


async def test_last_successful_run_ignores_failed_runs(repo: Any, now: datetime) -> None:
    ok_start, ok_end = now, now + timedelta(minutes=1)
    bad_start, bad_end = now + timedelta(hours=1), now + timedelta(hours=1, minutes=1)
    await repo.record_workflow_run("find", "run-ok", True, ok_start, ok_end, {})
    await repo.record_workflow_run("find", "run-bad", False, bad_start, bad_end, {"error": "x"})

    last = await repo.last_successful_run("find")

    assert last == ok_end


async def test_last_successful_run_only_failed_is_none(repo: Any, now: datetime) -> None:
    await repo.record_workflow_run("find", "run-bad", False, now, now, {})
    assert await repo.last_successful_run("find") is None


async def test_last_successful_run_latest_success_per_workflow(repo: Any, now: datetime) -> None:
    early = (now, now + timedelta(minutes=1))
    late = (now + timedelta(days=1), now + timedelta(days=1, minutes=1))
    await repo.record_workflow_run("find", "run-1", True, *early, {})
    await repo.record_workflow_run("find", "run-2", True, *late, {})
    await repo.record_workflow_run("setup", "run-3", True, now - timedelta(days=5), now, {})

    assert await repo.last_successful_run("find") == late[1]
    assert await repo.last_successful_run("setup") == now


# --- jobs_to_open and mark_opened ---------------------------------------------


def _day(n: int) -> datetime:
    return datetime(2026, 11, n, 12, 0, tzinfo=UTC)


async def test_jobs_to_open_filters(repo: Any, conn: Any, now: datetime) -> None:
    await repo.save_jobs(
        [
            (job(source_job_id="ok", posted_at=_day(10)), matched()),
            (job(source_job_id="unmatched", posted_at=_day(11)), unmatched()),
            (job(source_job_id="closed", posted_at=_day(12)), matched()),
            (job(source_job_id="opened", posted_at=_day(13)), matched()),
            (job(source_job_id="interested", posted_at=_day(14)), matched()),
        ],
        now=now,
    )
    acme = (await companies_by_key(repo))["acme ai"]
    seen = {"ok", "unmatched", "opened", "interested"}
    await repo.mark_closed(acme.id, "greenhouse", seen, now=now)
    await repo.mark_opened([await job_id(conn, "opened")], at=now)
    await conn.execute("UPDATE jobs SET status = 'interested' WHERE source_job_id = 'interested'")

    jobs = await repo.jobs_to_open(limit=50)

    assert [j.id for j in jobs] == [await job_id(conn, "ok")]
    only = jobs[0]
    assert isinstance(only, m.OpenableJob)
    assert only.title == "Backend Engineer"
    assert only.company == "Acme AI"
    assert only.url == "https://boards.greenhouse.io/acmeai/jobs/ok"
    assert only.posted_at == _day(10)


async def test_jobs_to_open_by_status(repo: Any, conn: Any, now: datetime) -> None:
    await repo.save_jobs(
        [(job(source_job_id="a"), matched()), (job(source_job_id="b"), matched())], now=now
    )
    await conn.execute("UPDATE jobs SET status = 'interested' WHERE source_job_id = 'b'")

    jobs = await repo.jobs_to_open(limit=50, status=m.JobStatus.INTERESTED)

    assert [j.id for j in jobs] == [await job_id(conn, "b")]


async def test_jobs_to_open_order_posted_desc_nulls_last(
    repo: Any, conn: Any, now: datetime
) -> None:
    await repo.save_jobs(
        [
            (job(source_job_id="old", posted_at=_day(2)), matched()),
            (job(source_job_id="undated", posted_at=None), matched()),
            (job(source_job_id="newest", posted_at=_day(20)), matched()),
            (job(source_job_id="middle", posted_at=_day(10)), matched()),
        ],
        now=now,
    )
    jobs = await repo.jobs_to_open(limit=50)
    expected = [await job_id(conn, s) for s in ("newest", "middle", "old", "undated")]
    assert [j.id for j in jobs] == expected
    assert jobs[-1].posted_at is None


async def test_jobs_to_open_ties_by_first_seen_desc_then_id(
    repo: Any, conn: Any, now: datetime
) -> None:
    await repo.save_jobs([(job(source_job_id="seen-early", posted_at=None), matched())], now=now)
    await repo.save_jobs(
        [
            (job(source_job_id="seen-late-a", posted_at=None), matched()),
            (job(source_job_id="seen-late-b", posted_at=None), matched()),
        ],
        now=now + timedelta(days=1),
    )
    late_ids = sorted([await job_id(conn, "seen-late-a"), await job_id(conn, "seen-late-b")])

    jobs = await repo.jobs_to_open(limit=50)

    assert [j.id for j in jobs] == [*late_ids, await job_id(conn, "seen-early")]


async def test_jobs_to_open_respects_limit(repo: Any, now: datetime) -> None:
    await repo.save_jobs(
        [(job(source_job_id=str(n), posted_at=_day(n)), matched()) for n in range(1, 8)],
        now=now,
    )
    jobs = await repo.jobs_to_open(limit=3)
    assert [j.posted_at for j in jobs] == [_day(7), _day(6), _day(5)]


async def test_jobs_to_open_reopen_includes_opened(repo: Any, conn: Any, now: datetime) -> None:
    await repo.save_jobs(
        [
            (job(source_job_id="a", posted_at=_day(1)), matched()),
            (job(source_job_id="b", posted_at=_day(2)), matched()),
        ],
        now=now,
    )
    await repo.mark_opened([await job_id(conn, "b")], at=now)

    without = await repo.jobs_to_open(limit=50)
    with_reopen = await repo.jobs_to_open(limit=50, reopen=True)

    assert [j.id for j in without] == [await job_id(conn, "a")]
    assert [j.id for j in with_reopen] == [await job_id(conn, "b"), await job_id(conn, "a")]


async def test_jobs_to_open_company_filter_by_name_key(repo: Any, conn: Any, now: datetime) -> None:
    await repo.save_jobs(
        [
            (job(source_job_id="a", company_name="Acme AI"), matched()),
            (job(source_job_id="b", company_name="Monzo"), matched()),
        ],
        now=now,
    )
    jobs = await repo.jobs_to_open(limit=50, company="  ACME   ai ")
    assert [j.id for j in jobs] == [await job_id(conn, "a")]
    assert await repo.jobs_to_open(limit=50, company="Nobody Ltd") == []


async def test_mark_opened_sets_opened_at_on_given_ids_only(
    repo: Any, conn: Any, now: datetime
) -> None:
    await repo.save_jobs(
        [
            (job(source_job_id="a"), matched()),
            (job(source_job_id="b"), matched()),
            (job(source_job_id="c"), matched()),
        ],
        now=now,
    )
    at = now + timedelta(hours=1)
    await repo.mark_opened([await job_id(conn, "a"), await job_id(conn, "b")], at=at)

    assert (await job_row(conn, "a"))["opened_at"] == at
    assert (await job_row(conn, "b"))["opened_at"] == at
    assert (await job_row(conn, "c"))["opened_at"] is None
    assert [j.id for j in await repo.jobs_to_open(limit=50)] == [await job_id(conn, "c")]


async def test_mark_opened_empty_list_is_a_no_op(repo: Any, conn: Any, now: datetime) -> None:
    await repo.save_jobs([(job(), matched())], now=now)
    await repo.mark_opened([], at=now)
    assert (await job_row(conn, "1001"))["opened_at"] is None


# --- connect ------------------------------------------------------------------


async def test_connect_accepts_sqlalchemy_style_dsn(db_url: str) -> None:
    from job_agent.plugins.storage.postgres import PostgresRepository

    sqlalchemy_style = urlunsplit(urlsplit(db_url)._replace(scheme="postgresql+asyncpg"))

    repository = await PostgresRepository.connect(sqlalchemy_style)
    try:
        terms = await repository.list_search_terms()
    finally:
        await repository.close()

    assert terms
