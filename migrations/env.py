"""Alembic environment for the `app` database, run through asyncpg.

The URL comes only from the `APP_DATABASE_URL` environment variable (never from
alembic.ini, so no credentials live in the repo) and is never logged.
Migrations are hand-written, so there is no target metadata for autogenerate.
"""

from __future__ import annotations

import asyncio
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from job_agent.core.db_url import sqlalchemy_url
from job_agent.core.errors import ConfigError

DATABASE_URL_ENV = "APP_DATABASE_URL"


def database_url() -> str:
    """Return the SQLAlchemy (asyncpg) form of `APP_DATABASE_URL`.

    Raises:
        ConfigError: the variable is unset or empty, or its scheme is not Postgres.
    """
    url = os.environ.get(DATABASE_URL_ENV)
    if not url:
        raise ConfigError(f"{DATABASE_URL_ENV} is not set")
    return sqlalchemy_url(url)


def run_migrations_offline() -> None:
    """Render the migrations as SQL to stdout, without connecting to a database."""
    context.configure(
        url=database_url(),
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_on_connection(connection: Connection) -> None:
    """Run the migrations on an open synchronous connection facade."""
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    """Connect through asyncpg and run the migrations."""
    engine = create_async_engine(database_url(), poolclass=pool.NullPool)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(run_migrations_on_connection)
    finally:
        await engine.dispose()


def main() -> None:
    """Configure logging from alembic.ini, then run in offline or online mode."""
    config_file = context.config.config_file_name
    if config_file is not None:
        # Keep loggers created before Alembic ran (job_agent, pytest) working.
        fileConfig(config_file, disable_existing_loggers=False)
    if context.is_offline_mode():
        run_migrations_offline()
    else:
        asyncio.run(run_migrations_online())


main()
