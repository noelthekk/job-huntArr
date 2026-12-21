"""Sync config/keywords.json into the search_terms table."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from job_agent.core.config import load_settings
from job_agent.core.errors import ConfigError
from job_agent.core.models import SearchTerm
from job_agent.plugins.storage.postgres import PostgresRepository

FIELDS = ("title", "description", "location")
TYPES = ("include", "exclude")


class KeywordConfigError(Exception):
    """The keyword config file is missing or invalid."""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings", type=Path, default=Path("config/settings.yaml"))
    parser.add_argument("--keywords", type=Path, default=Path("config/keywords.json"))
    args = parser.parse_args(argv)
    try:
        settings = load_settings(args.settings, os.environ)
        terms = load_keywords(args.keywords)
        report = asyncio.run(sync_keywords(settings.app_database_url.get_secret_value(), terms))
    except (ConfigError, KeywordConfigError, OSError) as exc:
        print(f"sync keywords failed: {exc}", file=sys.stderr)
        return 1
    print(
        "keywords synced: "
        f"{report['terms']} active term(s), {report['deleted']} stale term(s) removed"
    )
    return 0


def load_keywords(path: Path) -> list[SearchTerm]:
    """Load keyword terms from JSON grouped as include/exclude -> field -> terms."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise KeywordConfigError(f"{path} does not exist") from exc
    except json.JSONDecodeError as exc:
        raise KeywordConfigError(f"{path}: invalid JSON: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise KeywordConfigError(f"{path}: expected a JSON object")
    unknown_types = sorted(set(data) - set(TYPES))
    if unknown_types:
        raise KeywordConfigError(f"{path}: unknown keyword group(s): {', '.join(unknown_types)}")

    terms: list[SearchTerm] = []
    seen: set[tuple[str, str, str]] = set()
    for term_type in TYPES:
        section = data.get(term_type, {})
        if not isinstance(section, dict):
            raise KeywordConfigError(f"{path}: {term_type} must be an object")
        unknown_fields = sorted(set(section) - set(FIELDS))
        if unknown_fields:
            raise KeywordConfigError(
                f"{path}: {term_type} has unknown field(s): {', '.join(unknown_fields)}"
            )
        for field in FIELDS:
            values = section.get(field, [])
            if not isinstance(values, list):
                raise KeywordConfigError(f"{path}: {term_type}.{field} must be a list")
            for index, value in enumerate(values, start=1):
                if isinstance(value, str):
                    item: Mapping[str, Any] = {
                        "term": value,
                        "type": term_type,
                        "field": field,
                    }
                elif isinstance(value, dict):
                    item = {"type": term_type, "field": field, **value}
                else:
                    raise KeywordConfigError(
                        f"{path}: {term_type}.{field}[{index}] must be a string or object"
                    )
                try:
                    term = SearchTerm.model_validate(item)
                except ValidationError as exc:
                    message = "; ".join(
                        f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
                        for error in exc.errors(include_input=False, include_url=False)
                    )
                    raise KeywordConfigError(
                        f"{path}: {term_type}.{field}[{index}]: {message}"
                    ) from None
                key = (term.term, term.type.value, term.field.value)
                if key in seen:
                    raise KeywordConfigError(
                        f"{path}: duplicate term {term.term!r} "
                        f"in {term.type.value}.{term.field.value}"
                    )
                seen.add(key)
                terms.append(term)
    if not terms:
        raise KeywordConfigError(f"{path}: no keywords defined")
    return terms


async def sync_keywords(database_url: str, terms: list[SearchTerm]) -> dict[str, int]:
    """Replace search_terms with the configured terms."""
    repository = await PostgresRepository.connect(database_url)
    try:
        return await repository.sync_search_terms(terms)
    finally:
        await repository.close()


if __name__ == "__main__":
    raise SystemExit(main())
