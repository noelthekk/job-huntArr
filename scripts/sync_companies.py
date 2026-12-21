"""Sync config/companies.jsonl into the companies table."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from job_agent.core.companies_file import load_companies
from job_agent.core.config import load_settings
from job_agent.core.errors import ConfigError
from job_agent.plugins.storage.postgres import PostgresRepository


async def _sync(database_url: str, companies_path: Path) -> dict[str, int]:
    entries, errors = load_companies(companies_path)
    if errors:
        details = "; ".join(f"line {error.line}: {error.message}" for error in errors)
        raise ConfigError(f"{companies_path}: {details}")
    repository = await PostgresRepository.connect(database_url)
    try:
        report = await repository.sync_companies(entries)
    finally:
        await repository.close()
    return report.model_dump()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings", type=Path, default=Path("config/settings.yaml"))
    args = parser.parse_args(argv)
    try:
        settings = load_settings(args.settings, os.environ)
        report = asyncio.run(
            _sync(settings.app_database_url.get_secret_value(), settings.companies_file)
        )
    except (ConfigError, OSError) as exc:
        print(f"sync companies failed: {exc}", file=sys.stderr)
        return 1
    print(
        "companies synced: "
        f"{report['inserted']} inserted, {report['updated']} updated, "
        f"{report['unchanged']} unchanged"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
