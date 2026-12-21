"""Shared test setup: markers, auto-skips and the Postgres fixtures.

Kept small on purpose. Other test areas rely only on what is defined here:
markers `db` and `infra`, and the fixtures `db_url`, `empty_db_url`,
`run_alembic`, `asyncpg_dsn`, `repo`, `now`, `project_root` and `fake_env`.

Database libraries (asyncpg, alembic, job_agent) are imported lazily so the
fast offline suite never needs Postgres or a working storage module.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Tables the repo fixture empties between tests. search_terms keeps its seed.
_DATA_TABLES = ("jobs", "workflow_runs", "companies")


# --- markers and auto-skip ----------------------------------------------------


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "db: needs Postgres (set TEST_DATABASE_URL)")
    config.addinivalue_line("markers", "infra: needs Docker Compose (set RUN_INFRA=1)")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    skip_db = pytest.mark.skip(reason="TEST_DATABASE_URL is not set")
    skip_infra = pytest.mark.skip(reason="RUN_INFRA=1 is not set")
    has_db = bool(os.environ.get("TEST_DATABASE_URL"))
    has_infra = os.environ.get("RUN_INFRA") == "1"
    for item in items:
        # get_closest_marker, not item.keywords: keywords also hold directory names,
        # so "infra" would match every test under tests/infra.
        if item.get_closest_marker("db") is not None and not has_db:
            item.add_marker(skip_db)
        if item.get_closest_marker("infra") is not None and not has_infra:
            item.add_marker(skip_infra)


# --- helpers ------------------------------------------------------------------


def _asyncpg_dsn(url: str) -> str:
    """Convert a database URL to asyncpg form via the project's single implementation.

    Imported here, not at module level, so collection never depends on job_agent.
    """
    from job_agent.core.db_url import asyncpg_dsn

    return asyncpg_dsn(url)


def _with_database(url: str, name: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path=f"/{name}"))


def _run_in_thread(fn: Callable[[], Any]) -> Any:
    """Run blocking or asyncio.run-based code outside any running event loop."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(fn).result()


def _create_database(base_url: str, prefix: str) -> str:
    import asyncpg

    name = f"{prefix}_{uuid.uuid4().hex[:12]}"

    async def create() -> None:
        conn = await asyncpg.connect(_asyncpg_dsn(base_url))
        try:
            await conn.execute(f'CREATE DATABASE "{name}"')
        finally:
            await conn.close()

    _run_in_thread(lambda: asyncio.run(create()))
    return _with_database(base_url, name)


def _drop_database(base_url: str, url: str) -> None:
    import asyncpg

    name = urlsplit(url).path.lstrip("/")

    async def drop() -> None:
        conn = await asyncpg.connect(_asyncpg_dsn(base_url))
        try:
            await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        finally:
            await conn.close()

    _run_in_thread(lambda: asyncio.run(drop()))


def _alembic(url: str, action: str, revision: str) -> None:
    """Run `alembic upgrade|downgrade <revision>` programmatically against `url`."""
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    location = cfg.get_main_option("script_location") or "migrations"
    if not Path(location).is_absolute():
        cfg.set_main_option("script_location", str(PROJECT_ROOT / location))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))

    def run() -> None:
        # env.py may read the URL from the config or from APP_DATABASE_URL.
        previous = os.environ.get("APP_DATABASE_URL")
        os.environ["APP_DATABASE_URL"] = url
        try:
            getattr(command, action)(cfg, revision)
        finally:
            if previous is None:
                os.environ.pop("APP_DATABASE_URL", None)
            else:
                os.environ["APP_DATABASE_URL"] = previous

    _run_in_thread(run)


def _base_url() -> str:
    base = os.environ.get("TEST_DATABASE_URL")
    if not base:
        pytest.skip("TEST_DATABASE_URL is not set")
    return base


# --- fixtures -----------------------------------------------------------------


@pytest.fixture(scope="session")
def db_url() -> Iterator[str]:
    """A fresh, uniquely named database at `alembic upgrade head`, dropped at the end."""
    base = _base_url()
    url = _create_database(base, "job_agent_test")
    try:
        _alembic(url, "upgrade", "head")
        yield url
    finally:
        _drop_database(base, url)


@pytest.fixture
def empty_db_url() -> Iterator[str]:
    """A fresh, empty database (no migrations) for one test, dropped afterwards."""
    base = _base_url()
    url = _create_database(base, "job_agent_mig")
    try:
        yield url
    finally:
        _drop_database(base, url)


@pytest.fixture
def run_alembic() -> Callable[[str, str, str], None]:
    """Callable: run_alembic(url, "upgrade" | "downgrade", revision)."""
    return _alembic


@pytest.fixture
def asyncpg_dsn() -> Callable[[str], str]:
    """Callable: asyncpg_dsn(url) -> the URL in the form asyncpg.connect accepts."""
    return _asyncpg_dsn


@pytest.fixture
async def repo(db_url: str) -> AsyncIterator[Any]:
    """A connected PostgresRepository on emptied data tables (search_terms keeps its seed)."""
    import asyncpg

    conn = await asyncpg.connect(_asyncpg_dsn(db_url))
    try:
        await conn.execute(f"TRUNCATE {', '.join(_DATA_TABLES)} RESTART IDENTITY CASCADE")
    finally:
        await conn.close()

    from job_agent.plugins.storage.postgres import PostgresRepository

    repository = await PostgresRepository.connect(db_url)
    try:
        yield repository
    finally:
        await repository.close()


@pytest.fixture
def now() -> datetime:
    """A fixed, timezone-aware UTC instant."""
    return datetime(2026, 12, 1, 9, 0, 0, tzinfo=UTC)


@pytest.fixture
def project_root() -> Path:
    """The repository root directory."""
    return PROJECT_ROOT


@pytest.fixture
def fake_env() -> dict[str, str]:
    """An environment mapping holding only a fake APP_DATABASE_URL (fake password)."""
    return {"APP_DATABASE_URL": "postgresql://acme_user:fake-pw-9x7q@localhost:5432/app"}
