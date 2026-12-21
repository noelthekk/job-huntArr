"""Data in the `app` database survives `docker compose restart` and `down`/`up` (needs Docker).

Drives Docker Compose from the project root. Never runs `down -v`.
psql runs inside the postgres container, so no credentials are needed on the host.
"""

from __future__ import annotations

import subprocess
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.infra

ROOT = Path(__file__).resolve().parents[2]
TABLE = "infra_persistence_marker"
HEALTH_TIMEOUT_S = 180.0


def compose(
    *args: str, check: bool = True, timeout: float = 600
) -> subprocess.CompletedProcess[str]:
    assert "-v" not in args and "--volumes" not in args, "never remove volumes"
    return subprocess.run(
        ["docker", "compose", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=check,
        timeout=timeout,
    )


def psql(sql: str, *, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run SQL in the `app` database as the container's superuser; tuples only, unaligned."""
    script = 'psql -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d app -tA -c "$0"'
    return compose("exec", "-T", "postgres", "sh", "-c", script, sql, check=check, timeout=60)


def wait_for_postgres(timeout_s: float = HEALTH_TIMEOUT_S) -> None:
    """Wait until the postgres container reports healthy and the app database answers."""
    deadline = time.monotonic() + timeout_s
    last = ""
    while time.monotonic() < deadline:
        ids = compose("ps", "-q", "postgres", check=False).stdout.strip()
        if ids:
            health = subprocess.run(
                ["docker", "inspect", "-f", "{{.State.Health.Status}}", ids.splitlines()[0]],
                capture_output=True,
                text=True,
                check=False,
            )
            last = health.stdout.strip() or health.stderr.strip()
            if last == "healthy" and psql("SELECT 1", check=False).stdout.strip() == "1":
                return
        time.sleep(2)
    pytest.fail(f"postgres not healthy after {timeout_s:.0f}s (last status: {last!r})")


def read_marker(token: str) -> str:
    return psql(f"SELECT token FROM {TABLE} WHERE token = '{token}'").stdout.strip()


@pytest.fixture
def marker() -> Iterator[str]:
    compose("up", "-d")
    wait_for_postgres()
    token = f"marker-{uuid.uuid4().hex}"
    psql(f"CREATE TABLE IF NOT EXISTS {TABLE} (token text PRIMARY KEY)")
    psql(f"INSERT INTO {TABLE} (token) VALUES ('{token}')")
    yield token
    compose("up", "-d")
    wait_for_postgres()
    psql(f"DROP TABLE IF EXISTS {TABLE}")


def test_marker_survives_restart_and_down_up(marker: str) -> None:
    assert read_marker(marker) == marker

    compose("restart")
    wait_for_postgres()
    assert read_marker(marker) == marker, "lost after docker compose restart"

    compose("down")
    compose("up", "-d")
    wait_for_postgres()
    assert read_marker(marker) == marker, "lost after docker compose down / up -d"
