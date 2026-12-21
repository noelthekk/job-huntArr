"""P1.2 compose.yaml and scripts: offline static checks (no Docker needed)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "compose.yaml"
SERVICES = {"postgres", "db-init", "hatchet-lite", "nocodb", "agent"}
LONG_RUNNING = ("postgres", "hatchet-lite", "nocodb", "agent")
SECRET_WORDS = ("PASSWORD", "TOKEN", "SECRET")
# ${VAR}, or the error forms ${VAR:?msg} / ${VAR?msg}. A default (${VAR:-x}) is a literal.
VAR_REF = re.compile(r"^\$\{[A-Za-z_][A-Za-z0-9_]*(?::?\?[^}]*)?\}$")
FORBIDDEN = ("down -v", "--volumes")


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    import yaml

    data = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def services(compose: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return compose.get("services") or {}


def _mounts(service: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalise short and long volume syntax to {type, source, target, read_only}."""
    result: list[dict[str, Any]] = []
    for entry in service.get("volumes") or []:
        if isinstance(entry, dict):
            source = entry.get("source")
            kind = entry.get("type") or "volume"
            result.append(
                {
                    "type": kind,
                    "source": source,
                    "target": entry.get("target"),
                    "read_only": bool(entry.get("read_only", False)),
                }
            )
            continue
        parts = str(entry).split(":")
        # A Windows drive letter ("C:\\x:/y") splits into an extra part.
        if len(parts) >= 3 and len(parts[0]) == 1 and parts[0].isalpha():
            parts = [parts[0] + ":" + parts[1], *parts[2:]]
        if len(parts) == 1:
            anonymous = {"type": "volume", "source": None, "target": parts[0], "read_only": False}
            result.append(anonymous)
            continue
        source, target = parts[0], parts[1]
        mode = parts[2] if len(parts) > 2 else ""
        is_bind = source.startswith((".", "/", "~", "$")) or (len(source) > 1 and source[1] == ":")
        result.append(
            {
                "type": "bind" if is_bind else "volume",
                "source": source,
                "target": target,
                "read_only": "ro" in mode.split(","),
            }
        )
    return result


def _ports(service: dict[str, Any]) -> list[Any]:
    return list(service.get("ports") or [])


def _environment(service: dict[str, Any]) -> dict[str, Any]:
    env = service.get("environment") or {}
    if isinstance(env, dict):
        return env
    result: dict[str, Any] = {}
    for item in env:
        key, sep, value = str(item).partition("=")
        result[key] = value if sep else None
    return result


def test_services_are_exactly_the_five(compose: dict[str, Any]) -> None:
    assert set(services(compose)) == SERVICES


def test_project_name_is_job_agent(compose: dict[str, Any]) -> None:
    assert compose.get("name") == "job-agent"


def test_every_port_binds_to_localhost(compose: dict[str, Any]) -> None:
    bad = []
    for name, service in services(compose).items():
        for port in _ports(service):
            if isinstance(port, dict):
                ok = port.get("host_ip") == "127.0.0.1"
            else:
                ok = str(port).startswith("127.0.0.1:")
            if not ok:
                bad.append((name, port))
    assert bad == []


@pytest.mark.parametrize("name", ["agent", "db-init"])
def test_service_publishes_no_ports(compose: dict[str, Any], name: str) -> None:
    assert _ports(services(compose)[name]) == []


def test_postgres_mounts_pgdata(compose: dict[str, Any]) -> None:
    mounts = _mounts(services(compose)["postgres"])
    assert any(
        mt["type"] == "volume"
        and mt["source"] == "pgdata"
        and str(mt["target"]).rstrip("/") == "/var/lib/postgresql/data"
        for mt in mounts
    )


def test_nocodb_mounts_nocodb_data(compose: dict[str, Any]) -> None:
    mounts = _mounts(services(compose)["nocodb"])
    assert any(mt["type"] == "volume" and mt["source"] == "nocodb-data" for mt in mounts)


def test_named_volumes_are_declared_top_level(compose: dict[str, Any]) -> None:
    declared = set((compose.get("volumes") or {}).keys())
    used = {
        mt["source"]
        for service in services(compose).values()
        for mt in _mounts(service)
        if mt["type"] == "volume" and mt["source"]
    }
    assert used - declared == set()


def test_no_anonymous_volumes(compose: dict[str, Any]) -> None:
    anonymous = [
        (name, mt["target"])
        for name, service in services(compose).items()
        for mt in _mounts(service)
        if mt["type"] == "volume" and not mt["source"]
    ]
    assert anonymous == []


def test_agent_mounts_config_read_only(compose: dict[str, Any]) -> None:
    mounts = _mounts(services(compose)["agent"])
    config = [
        mt for mt in mounts if mt["source"] and mt["source"].rstrip("/") in ("./config", "config")
    ]
    assert config, "agent must mount ./config"
    assert all(mt["read_only"] for mt in config)


def test_agent_is_built(compose: dict[str, Any]) -> None:
    assert services(compose)["agent"].get("build")


@pytest.mark.parametrize("name", sorted(SERVICES - {"agent"}))
def test_other_services_pin_image_by_digest(compose: dict[str, Any], name: str) -> None:
    image = services(compose)[name].get("image", "")
    assert "@sha256:" in str(image)


@pytest.mark.parametrize("name", LONG_RUNNING)
def test_long_running_services_restart_unless_stopped(compose: dict[str, Any], name: str) -> None:
    assert services(compose)[name].get("restart") == "unless-stopped"


def test_secret_environment_values_are_variable_references(compose: dict[str, Any]) -> None:
    literals = []
    for name, service in services(compose).items():
        for key, value in _environment(service).items():
            if not any(word in key.upper() for word in SECRET_WORDS):
                continue
            if value is None:  # pass-through from the shell, not a literal
                continue
            if not VAR_REF.match(str(value)):
                literals.append((name, key))
    assert literals == []


def test_scripts_never_remove_volumes() -> None:
    scripts = ROOT / "scripts"
    assert scripts.is_dir()
    offenders = []
    for path in scripts.rglob("*"):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if any(word in text for word in FORBIDDEN):
            offenders.append(path.name)
    assert offenders == []


def test_mise_never_removes_volumes() -> None:
    text = (ROOT / "mise.toml").read_text(encoding="utf-8")
    assert not any(word in text for word in FORBIDDEN)
