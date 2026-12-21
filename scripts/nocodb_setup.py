"""Idempotently connect NocoDB to the app database and build the job views."""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Mapping
from typing import Any, cast

import httpx

BASE_TITLE = "Job Agent"
SOURCE_ALIAS = "app"
SOURCE_HOST = "postgres"
SOURCE_PORT = 5432
SOURCE_USER = "app"
SOURCE_DATABASE = "app"

FilterSpec = tuple[str, str, str | None]
SortSpec = tuple[str, str]
ViewSpec = tuple[str, str, list[FilterSpec], list[SortSpec], list[str]]

JOB_COLUMNS = [
    "title",
    "url",
    "open",
    "status",
    "company",
    "location",
    "posted_at",
    "days_since_posted",
    "seniority",
    "work_mode",
    "category",
    "visa_sponsorship",
    "salary_min",
    "salary_max",
    "salary_currency",
    "notes",
    "source",
]
COMPANY_COLUMNS = ["name", "ats_type", "ats_slug", "careers_url", "active", "origin", "notes"]
VIEWS: list[ViewSpec] = [
    (
        "New",
        "jobs_view",
        [("matched", "checked", None), ("status", "eq", "new"), ("opened_at", "blank", None)],
        [("posted_at", "desc"), ("first_seen_at", "desc")],
        JOB_COLUMNS,
    ),
    (
        "Interested",
        "jobs_view",
        [("matched", "checked", None), ("status", "eq", "interested")],
        [("posted_at", "desc"), ("first_seen_at", "desc")],
        JOB_COLUMNS,
    ),
    ("Applied", "jobs_view", [("status", "eq", "applied")], [("posted_at", "desc")], JOB_COLUMNS),
    (
        "Opened",
        "jobs_view",
        [("opened_at", "notblank", None), ("status", "eq", "new")],
        [("opened_at", "desc")],
        JOB_COLUMNS,
    ),
    ("All jobs", "jobs_view", [], [("first_seen_at", "desc")], JOB_COLUMNS),
    ("Companies", "companies", [], [("name", "asc")], COMPANY_COLUMNS),
]


class SetupError(Exception):
    """NocoDB setup failed."""


async def main() -> int:
    try:
        settings = _settings_from_env(os.environ)
        summary = await setup_nocodb(settings)
    except SetupError as exc:
        print(f"NocoDB setup failed: {exc}", file=sys.stderr)
        return 1
    print("NocoDB setup OK")
    print(f"base_id={summary['base_id']}")
    print("created=" + (", ".join(summary["created"]) if summary["created"] else "nothing"))
    print("views_checked=" + ", ".join(summary["views_checked"]))
    return 0


def _settings_from_env(env: Mapping[str, str]) -> dict[str, str]:
    missing = [
        name
        for name in ("NOCODB_ADMIN_EMAIL", "NOCODB_ADMIN_PASSWORD", "APP_DB_PASSWORD")
        if not env.get(name)
    ]
    if missing:
        raise SetupError(f"missing environment variable(s): {', '.join(missing)}")
    return {
        "base_url": env.get("NOCODB_URL", "http://127.0.0.1:8090").rstrip("/"),
        "base_title": env.get("NOCODB_BASE") or BASE_TITLE,
        "admin_email": env["NOCODB_ADMIN_EMAIL"],
        "admin_password": env["NOCODB_ADMIN_PASSWORD"],
        "app_db_password": env["APP_DB_PASSWORD"],
    }


async def setup_nocodb(settings: dict[str, str]) -> dict[str, Any]:
    created: list[str] = []
    async with httpx.AsyncClient(base_url=settings["base_url"], timeout=30) as client:
        signin = await _json(
            client,
            await client.post(
                "/api/v1/auth/user/signin",
                json={"email": settings["admin_email"], "password": settings["admin_password"]},
            ),
            "sign in",
        )
        client.headers["xc-auth"] = signin["token"]

        base = await _ensure_base(client, settings["base_title"], created)
        base_id = base["id"]
        source = await _ensure_source(client, base_id, settings["app_db_password"], created)
        await _sync_metadata(client, base_id, source["id"], created)

        tables = (
            await _json(
                client,
                await client.get(f"/api/v2/meta/bases/{base_id}/tables"),
                "list tables",
            )
        )["list"]
        by_table = {t.get("table_name"): t for t in tables if t.get("source_id") == source["id"]}
        missing = {"jobs_view", "companies"} - set(by_table)
        if missing:
            missing_names = ", ".join(sorted(missing))
            raise SetupError(f"missing table(s) after metadata sync: {missing_names}")

        views_checked = []
        for title, table_name, filters, sorts, visible_columns in VIEWS:
            count = await _ensure_view(
                client,
                by_table[table_name],
                title,
                filters,
                sorts,
                visible_columns,
                created,
            )
            views_checked.append(f"{title}:{count}")

    return {"base_id": base_id, "created": created, "views_checked": views_checked}


async def _ensure_base(
    client: httpx.AsyncClient, base_title: str, created: list[str]
) -> dict[str, Any]:
    bases = (await _json(client, await client.get("/api/v2/meta/bases"), "list bases"))["list"]
    base = next((b for b in bases if b.get("title") == base_title), None)
    if base:
        return cast(dict[str, Any], base)
    created.append(f"base {base_title}")
    return cast(
        dict[str, Any],
        await _json(
            client,
            await client.post("/api/v2/meta/bases", json={"title": base_title}),
            "create base",
        ),
    )


async def _ensure_source(
    client: httpx.AsyncClient, base_id: str, app_db_password: str, created: list[str]
) -> dict[str, Any]:
    sources = (
        await _json(
            client,
            await client.get(f"/api/v2/meta/bases/{base_id}/sources"),
            "list sources",
        )
    )["list"]
    source = next((s for s in sources if s.get("alias") == SOURCE_ALIAS), None)
    if source:
        return cast(dict[str, Any], source)
    payload = {
        "alias": SOURCE_ALIAS,
        "type": "pg",
        "config": {
            "client": "pg",
            "connection": {
                "host": SOURCE_HOST,
                "port": SOURCE_PORT,
                "user": SOURCE_USER,
                "password": app_db_password,
                "database": SOURCE_DATABASE,
            },
            "searchPath": ["public"],
        },
        "inflection_column": "none",
        "inflection_table": "none",
    }
    job = await _json(
        client,
        await client.post(f"/api/v2/meta/bases/{base_id}/sources", json=payload),
        "create source",
    )
    result = await _poll_job(client, base_id, job["id"], "create source")
    created.append("app source")
    return cast(dict[str, Any], result.get("base") or result)


async def _sync_metadata(
    client: httpx.AsyncClient, base_id: str, source_id: str, created: list[str]
) -> None:
    diff_job = await _json(
        client,
        await client.get(f"/api/v2/meta/bases/{base_id}/meta-diff/{source_id}"),
        "metadata diff",
    )
    diff = await _poll_job(client, base_id, diff_job["id"], "metadata diff")
    changes = diff if isinstance(diff, list) else []
    if not any(item.get("detectedChanges") for item in changes if isinstance(item, dict)):
        return
    sync_job = await _json(
        client,
        await client.post(f"/api/v2/meta/bases/{base_id}/meta-diff/{source_id}", json={}),
        "metadata sync",
    )
    await _poll_job(client, base_id, sync_job["id"], "metadata sync")
    created.append("metadata sync")


async def _ensure_view(
    client: httpx.AsyncClient,
    table: dict[str, Any],
    title: str,
    filters: list[tuple[str, str, str | None]],
    sorts: list[tuple[str, str]],
    visible_columns: list[str],
    created: list[str],
) -> int:
    table_id = table["id"]
    detail = await _json(
        client,
        await client.get(f"/api/v2/meta/tables/{table_id}"),
        f"table {table['table_name']}",
    )
    columns = detail["columns"]
    by_col = {c.get("column_name"): c for c in columns}

    if table["table_name"] == "jobs_view":
        by_col = await _ensure_job_metadata(client, table_id, by_col, created)

    views = (
        await _json(
            client,
            await client.get(f"/api/v2/meta/tables/{table_id}/views"),
            f"list views {title}",
        )
    )["list"]
    view = next((v for v in views if v.get("title") == title), None)
    is_new = view is None
    if is_new:
        view = await _json(
            client,
            await client.post(f"/api/v2/meta/tables/{table_id}/grids", json={"title": title}),
            f"create view {title}",
        )
        created.append(f"view {title}")
        await _configure_view(client, view["id"], by_col, filters, sorts, visible_columns, title)

    records = await _json(
        client,
        await client.get(
            f"/api/v2/tables/{table_id}/records",
            params={"viewId": view["id"], "limit": 1},
        ),
        f"check view {title}",
    )
    return len(records.get("list", []))


async def _ensure_job_metadata(
    client: httpx.AsyncClient,
    table_id: str,
    by_col: dict[str, dict[str, Any]],
    created: list[str],
) -> dict[str, dict[str, Any]]:
    if by_col["url"].get("uidt") != "URL":
        url_col = by_col["url"]
        await _json(
            client,
            await client.patch(
                f"/api/v2/meta/columns/{url_col['id']}",
                json={"column_name": "url", "title": url_col["title"], "uidt": "URL"},
            ),
            "make url a URL",
        )
        created.append("URL metadata")
    if "open" not in by_col:
        await _json(
            client,
            await client.post(
                f"/api/v2/meta/tables/{table_id}/columns",
                json={
                    "title": "Open",
                    "column_name": "open",
                    "uidt": "Button",
                    "type": "url",
                    "label": "Open",
                    "theme": "solid",
                    "color": "brand",
                    "formula_raw": f"{{{by_col['url']['title']}}}",
                },
            ),
            "create Open button",
        )
        created.append("Open button")
    detail = await _json(
        client,
        await client.get(f"/api/v2/meta/tables/{table_id}"),
        "reload jobs_view",
    )
    return {c.get("column_name"): c for c in detail["columns"]}


async def _configure_view(
    client: httpx.AsyncClient,
    view_id: str,
    by_col: dict[str, dict[str, Any]],
    filters: list[tuple[str, str, str | None]],
    sorts: list[tuple[str, str]],
    visible_columns: list[str],
    title: str,
) -> None:
    for column_name, op, value in filters:
        payload: dict[str, Any] = {
            "fk_column_id": by_col[column_name]["id"],
            "comparison_op": op,
            "logical_op": "and",
        }
        if value is not None:
            payload["value"] = value
        await _json(
            client,
            await client.post(f"/api/v2/meta/views/{view_id}/filters", json=payload),
            f"filter {title}",
        )
    for column_name, direction in sorts:
        await _json(
            client,
            await client.post(
                f"/api/v2/meta/views/{view_id}/sorts",
                json={"fk_column_id": by_col[column_name]["id"], "direction": direction},
            ),
            f"sort {title}",
        )
    view_columns = (
        await _json(
            client,
            await client.get(f"/api/v2/meta/views/{view_id}/columns"),
            f"columns {title}",
        )
    )["list"]
    visible_ids = {
        by_col[name]["id"]: index
        for index, name in enumerate(visible_columns, start=1)
        if name in by_col
    }
    for view_column in view_columns:
        column_id = view_column.get("fk_column_id")
        column_payload: dict[str, bool | int] = {"show": column_id in visible_ids}
        if column_id in visible_ids:
            column_payload["order"] = visible_ids[column_id]
        await _json(
            client,
            await client.patch(
                f"/api/v2/meta/views/{view_id}/columns/{view_column['id']}",
                json=column_payload,
            ),
            f"layout {title}",
        )


async def _poll_job(client: httpx.AsyncClient, base_id: str, job_id: str, label: str) -> Any:
    for _ in range(90):
        data = await _json(
            client,
            await client.post(f"/api/v2/jobs/{base_id}", json={"id": job_id}),
            f"poll {label}",
        )
        jobs = data if isinstance(data, list) else data.get("list", [])
        job = next((item for item in jobs if item.get("id") == job_id), None)
        if job and job.get("status") == "completed":
            return job.get("result") or {}
        if job and job.get("status") == "failed":
            message = (
                ((job.get("result") or {}).get("error") or {}).get("message")
            ) or "unknown error"
            raise SetupError(f"{label} failed: {message}")
        await asyncio.sleep(1)
    raise SetupError(f"{label} did not complete")


async def _json(client: httpx.AsyncClient, response: httpx.Response, label: str) -> Any:
    del client
    if response.status_code >= 400:
        raise SetupError(f"{label} failed with HTTP {response.status_code}")
    return response.json() if response.content else {}


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
