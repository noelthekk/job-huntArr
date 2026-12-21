"""P1.6 migrations: alembic upgrade/downgrade on a fresh database (needs Postgres)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, cast

import pytest

pytestmark = pytest.mark.db

TABLES = {"companies", "search_terms", "jobs", "workflow_runs"}
VIEW = "jobs_view"


async def _connect(dsn: str) -> Any:
    """Open an asyncpg connection (dsn already in asyncpg form) with the session in UTC."""
    import asyncpg

    conn = await asyncpg.connect(dsn)
    await conn.execute("SET TIME ZONE 'UTC'")
    return conn


async def _tables(conn: Any) -> set[str]:
    rows = await conn.fetch(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
    )
    return {r["table_name"] for r in rows}


async def _views(conn: Any) -> set[str]:
    rows = await conn.fetch(
        "SELECT table_name FROM information_schema.views WHERE table_schema = 'public'"
    )
    return {r["table_name"] for r in rows}


async def _filler(conn: Any, table: str, column: str, data_type: str, udt: str) -> Any:
    """A harmless value for a NOT NULL column without a default."""
    if data_type == "USER-DEFINED":
        return await conn.fetchval(
            "SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
            "WHERE t.typname = $1 ORDER BY e.enumsortorder LIMIT 1",
            udt,
        )
    if data_type == "ARRAY":
        return cast(list[Any], [])
    if data_type in ("json", "jsonb"):
        return "[]"
    if data_type == "boolean":
        return False
    if data_type in ("integer", "bigint", "smallint", "numeric", "double precision", "real"):
        return 0
    if data_type.startswith("timestamp"):
        return datetime(2026, 1, 1, tzinfo=UTC)
    if data_type == "date":
        return date(2026, 1, 1)
    return f"fake-{column}"


async def _insert(conn: Any, table: str, values: dict[str, Any]) -> int:
    """Insert a row, filling any other NOT NULL column without a default. Returns id."""
    rows = await conn.fetch(
        "SELECT column_name, data_type, udt_name, is_nullable, column_default, is_identity "
        "FROM information_schema.columns WHERE table_schema = 'public' AND table_name = $1",
        table,
    )
    row = dict(values)
    for r in rows:
        name = r["column_name"]
        if name in row or name == "id":
            continue
        if r["is_nullable"] == "NO" and r["column_default"] is None and r["is_identity"] != "YES":
            row[name] = await _filler(conn, table, name, r["data_type"], r["udt_name"])
    cols = list(row)
    placeholders = ", ".join(f"${i}" for i in range(1, len(cols) + 1))
    sql = f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders}) RETURNING id"
    return cast(int, await conn.fetchval(sql, *row.values()))


@pytest.fixture
async def migrated(
    empty_db_url: str,
    run_alembic: Callable[[str, str, str], None],
    asyncpg_dsn: Callable[[str], str],
) -> AsyncIterator[Any]:
    run_alembic(empty_db_url, "upgrade", "head")
    conn = await _connect(asyncpg_dsn(empty_db_url))
    try:
        yield conn
    finally:
        await conn.close()


async def test_upgrade_creates_the_four_tables(migrated: Any) -> None:
    assert TABLES <= await _tables(migrated)


async def test_upgrade_creates_jobs_view(migrated: Any) -> None:
    assert VIEW in await _views(migrated)


async def test_upgrade_seeds_an_active_include_term(migrated: Any) -> None:
    count = await migrated.fetchval(
        "SELECT count(*) FROM search_terms WHERE type::text = 'include' AND active"
    )
    assert count >= 1


async def _company(conn: Any, name: str = "Acme AI") -> int:
    return await _insert(
        conn,
        "companies",
        {
            "name": name,
            "name_key": name.lower(),
            "origin": "file",
            "ats_type": "unknown",
            "active": True,
        },
    )


async def _job(
    conn: Any,
    company_id: int,
    source_job_id: str,
    posted_at: datetime | None,
    first_seen_at: datetime,
) -> int:
    return await _insert(
        conn,
        "jobs",
        {
            "company_id": company_id,
            "source": "greenhouse",
            "source_job_id": source_job_id,
            "title": "Backend Engineer",
            "url": f"https://boards.greenhouse.io/acmeai/jobs/{source_job_id}",
            "posted_at": posted_at,
            "first_seen_at": first_seen_at,
            "last_seen_at": first_seen_at,
            "matched": True,
            "status": "new",
        },
    )


def _noon(day: date) -> datetime:
    return datetime.combine(day, time(12, 0), tzinfo=UTC)


async def test_days_since_posted_uses_posted_at(migrated: Any) -> None:
    today: date = await migrated.fetchval("SELECT current_date")
    company_id = await _company(migrated)
    job_id = await _job(
        migrated,
        company_id,
        "1001",
        posted_at=_noon(today - timedelta(days=3)),
        first_seen_at=_noon(today - timedelta(days=10)),
    )
    days = await migrated.fetchval("SELECT days_since_posted FROM jobs_view WHERE id = $1", job_id)
    assert days == 3


async def test_days_since_posted_falls_back_to_first_seen_at(migrated: Any) -> None:
    today: date = await migrated.fetchval("SELECT current_date")
    company_id = await _company(migrated)
    job_id = await _job(
        migrated,
        company_id,
        "1002",
        posted_at=None,
        first_seen_at=_noon(today - timedelta(days=5)),
    )
    days = await migrated.fetchval("SELECT days_since_posted FROM jobs_view WHERE id = $1", job_id)
    assert days == 5


async def test_jobs_view_has_company_name_column(migrated: Any) -> None:
    today: date = await migrated.fetchval("SELECT current_date")
    company_id = await _company(migrated, "Acme AI")
    job_id = await _job(migrated, company_id, "1003", None, _noon(today))
    company = await migrated.fetchval("SELECT company FROM jobs_view WHERE id = $1", job_id)
    assert company == "Acme AI"


async def test_downgrade_base_removes_everything(
    empty_db_url: str,
    run_alembic: Callable[[str, str, str], None],
    asyncpg_dsn: Callable[[str], str],
) -> None:
    run_alembic(empty_db_url, "upgrade", "head")
    run_alembic(empty_db_url, "downgrade", "base")
    conn = await _connect(asyncpg_dsn(empty_db_url))
    try:
        assert not (TABLES & await _tables(conn))
        assert VIEW not in await _views(conn)
    finally:
        await conn.close()


async def test_upgrade_after_downgrade_works(
    empty_db_url: str,
    run_alembic: Callable[[str, str, str], None],
    asyncpg_dsn: Callable[[str], str],
) -> None:
    run_alembic(empty_db_url, "upgrade", "head")
    run_alembic(empty_db_url, "downgrade", "base")
    run_alembic(empty_db_url, "upgrade", "head")
    conn = await _connect(asyncpg_dsn(empty_db_url))
    try:
        assert TABLES <= await _tables(conn)
        assert VIEW in await _views(conn)
        count = await conn.fetchval(
            "SELECT count(*) FROM search_terms WHERE type::text = 'include' AND active"
        )
        assert count >= 1
    finally:
        await conn.close()
