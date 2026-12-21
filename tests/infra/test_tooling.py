"""P1.1 / P1.2 tooling files: offline static checks (no Docker needed).

Covers `.env.example`, `mise.toml`, `scripts/backup.ps1`, `docker/agent/Dockerfile`
and `docker/db-init/init.sh` against PHASE1 sections 2 and 8 and the Persistence
section of ARCHITECTURE.md.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "compose.yaml"
ENV_EXAMPLE = ROOT / ".env.example"
MISE = ROOT / "mise.toml"
BACKUP = ROOT / "scripts" / "backup.ps1"
DOCKERFILE = ROOT / "docker" / "agent" / "Dockerfile"
DB_INIT = ROOT / "docker" / "db-init" / "init.sh"

# Every `mise run <task>` named in docs/PHASE1.md.
PHASE1_TASKS = (
    "setup",
    "up",
    "dev",
    "find",
    "setup-companies",
    "open",
    "hatchet-token",
    "nocodb-setup",
    "backup",
)
# `$$` is Compose's escape for a literal dollar, so `$${X}` is not a reference.
COMPOSE_VAR = re.compile(r"(?<!\$)\$\{([A-Za-z_][A-Za-z0-9_]*)")
PLACEHOLDER_SECRET = "change-me"
PLACEHOLDER_EMAIL = re.compile(r"^[A-Za-z0-9._+-]+@example\.com$")
SHA256_PIN = re.compile(r"@sha256:[0-9a-f]{64}$")
# Remove-Item and its aliases, as whole command words. `--rm` (docker run) only
# removes the throwaway tar container, never data, so a leading dash is excluded.
DELETE_COMMAND = re.compile(
    r"\bRemove-Item\b|(?<![-\w])(?:rm|rmdir|del|erase|ri)(?![-\w])", re.IGNORECASE
)
ROOT_USERS = {"root", "0", "0:0", "root:root"}
# mise tasks whose target is not written yet; each must say so in its description.
PENDING_TASKS = ("hatchet-token", "nocodb-setup", "find", "setup-companies", "restore", "export")
PENDING_MARKER = "not yet available"
SCRIPT_REFERENCE = re.compile(r"scripts[/\\][\w./\\-]+")
DB_PASSWORD_KEYS = (
    "POSTGRES_PASSWORD",
    "APP_DB_PASSWORD",
    "HATCHET_DB_PASSWORD",
    "NOCODB_DB_PASSWORD",
)
CHARSET_RULE = "letters and digits"
SERVICE_DATABASES = ("app", "hatchet", "nocodb")
# format('<template>', <args>) in psql, where each arg is :'var' or a 'literal'.
FORMAT_CALL = re.compile(
    r"format\(\s*'((?:[^']|'')*)'((?:\s*,\s*(?::'\w+'|'(?:[^']|'')*'))*)\s*\)",
    re.IGNORECASE,
)
FORMAT_ARG = re.compile(r":'(\w+)'|'((?:[^']|'')*)'")
FORMAT_SPEC = re.compile(r"%[ILs]")
PSQL_VARIABLE = re.compile(r":'(\w+)'")
# GRANT/REVOKE <privileges> ON DATABASE <db> TO/FROM <grantee>[, <grantee>...]
DATABASE_PRIVILEGE = re.compile(
    r"\b(?P<verb>GRANT|REVOKE)\s+(?P<privileges>[\w\s,]+?)\s+ON\s+DATABASE\s+"
    r"(?P<database>\w+)\s+(?:TO|FROM)\s+(?P<grantees>\w+(?:\s*,\s*\w+)*)",
    re.IGNORECASE,
)


# --- helpers -----------------------------------------------------------------


def _env_example_entries() -> dict[str, str]:
    """Uncommented KEY=value lines of .env.example."""
    entries: dict[str, str] = {}
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, sep, value = stripped.partition("=")
        assert sep, f"not a KEY=value line: {stripped!r}"
        entries[key.strip()] = value.strip()
    return entries


def _mise_tasks() -> dict[str, Any]:
    data = tomllib.loads(MISE.read_text(encoding="utf-8"))
    tasks = data.get("tasks") or {}
    assert isinstance(tasks, dict)
    return tasks


def _run_commands(task: dict[str, Any]) -> list[str]:
    run = task.get("run", [])
    return [run] if isinstance(run, str) else [str(command) for command in run]


def _dockerfile_instructions() -> list[tuple[str, str]]:
    """(INSTRUCTION, arguments) pairs, with backslash continuations joined."""
    joined = re.sub(r"\\\r?\n", " ", DOCKERFILE.read_text(encoding="utf-8"))
    result: list[tuple[str, str]] = []
    for line in joined.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        instruction, _, arguments = stripped.partition(" ")
        result.append((instruction.upper(), arguments.strip()))
    return result


def _from_images() -> list[str]:
    """Image references of every FROM line (stage aliases dropped)."""
    images = []
    for instruction, arguments in _dockerfile_instructions():
        if instruction == "FROM":
            words = [word for word in arguments.split() if not word.startswith("--")]
            images.append(words[0])
    return images


def _stage_names() -> set[str]:
    names = set()
    for instruction, arguments in _dockerfile_instructions():
        words = arguments.split()
        if instruction == "FROM" and len(words) >= 3 and words[-2].upper() == "AS":
            names.add(words[-1])
    return names


def _strip_sql_comments(sql: str) -> str:
    """`sql` without `--` comments; a `--` inside a single-quoted string is kept.

    A doubled quote (`''`) inside a string toggles the state twice, so it stays quoted.
    """
    kept: list[str] = []
    in_string = False
    index = 0
    while index < len(sql):
        character = sql[index]
        if character == "'":
            in_string = not in_string
        elif not in_string and sql.startswith("--", index):
            line_end = sql.find("\n", index)
            index = len(sql) if line_end == -1 else line_end
            continue
        kept.append(character)
        index += 1
    return "".join(kept)


def _sql_statements(script: str) -> list[str]:
    """Comment-free SQL statements in a script's heredocs, split on `\\gexec` and `;`."""
    bodies = re.findall(r"<<-?'?(\w+)'?\n(.*?)\n\1\n", script, flags=re.DOTALL)
    assert bodies, "script runs no SQL heredoc"
    statements = []
    for _, body in bodies:
        for part in re.split(r"\\gexec|;", _strip_sql_comments(body)):
            if part.strip():
                statements.append(" ".join(part.split()))
    return statements


def _db_init_sql_statements() -> list[str]:
    """SQL statements in init.sh heredocs."""
    return _sql_statements(DB_INIT.read_text(encoding="utf-8"))


def _database_name_variables() -> set[str]:
    """psql variables that carry ensure_database's first argument (the name)."""
    text = DB_INIT.read_text(encoding="utf-8")
    shell_names = set(re.findall(r'(\w+)="\$\{?1\}?"', text))
    assert shell_names, "ensure_database does not name its first argument"
    variables = {
        variable
        for variable, shell_name in re.findall(r'-v\s+(\w+)="\$\{?(\w+)\}?"', text)
        if shell_name in shell_names
    }
    assert variables, "init.sh passes the database name to psql in no variable"
    return variables


def _render_statement(statement: str, values: dict[str, str]) -> str:
    """Statement with every format(...) call and :'var' replaced by its text."""

    def argument_text(argument: re.Match[str]) -> str:
        variable, literal = argument.groups()
        if variable is not None:
            return values.get(variable, variable.upper())
        return literal.replace("''", "'")

    def render_format(call: re.Match[str]) -> str:
        arguments = iter(argument_text(arg) for arg in FORMAT_ARG.finditer(call.group(2)))
        template = call.group(1).replace("''", "'")
        return FORMAT_SPEC.sub(lambda _: next(arguments), template)

    rendered = FORMAT_CALL.sub(render_format, statement)
    rendered = PSQL_VARIABLE.sub(lambda match: values.get(match[1], match[1].upper()), rendered)
    return rendered.replace('"', "")


def _db_init_rendered_statements() -> list[str]:
    """Every init.sh statement, rendered once for each `ensure_database` call."""
    text = DB_INIT.read_text(encoding="utf-8")
    databases = re.findall(r"^ensure_database (\w+)\b", text, flags=re.MULTILINE)
    name_variables = _database_name_variables()
    rendered = []
    for database in databases:
        values = dict.fromkeys(name_variables, database)
        rendered.extend(_render_statement(s, values) for s in _db_init_sql_statements())
    return rendered


def _database_privileges(verb: str) -> list[tuple[str, str, set[str]]]:
    """(database, privileges, grantees) of every GRANT or REVOKE on a database."""
    found = []
    for statement in _db_init_rendered_statements():
        for match in DATABASE_PRIVILEGE.finditer(statement):
            if match["verb"].upper() != verb:
                continue
            grantees = {name.strip().lower() for name in match["grantees"].split(",")}
            found.append((match["database"].lower(), match["privileges"].upper(), grantees))
    return found


def _covers_connect(privileges: str) -> bool:
    words = set(re.split(r"[\s,]+", privileges))
    return bool({"CONNECT", "ALL"} & words)


def _env_example_comment_blocks() -> list[list[str]]:
    """Runs of consecutive comment lines in .env.example."""
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            current.append(stripped)
            continue
        if current:
            blocks.append(current)
        current = []
    if current:
        blocks.append(current)
    return blocks


def _comments_near(key: str) -> str:
    """Comments on `key=` and above it, back to the nearest blank line or section rule."""
    lines = ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
    index = next(i for i, line in enumerate(lines) if line.strip().startswith(f"{key}="))
    comments = [lines[index].partition("#")[2]]
    for line in reversed(lines[:index]):
        stripped = line.strip()
        if not stripped or stripped.startswith("# ---"):
            break
        if stripped.startswith("#"):
            comments.append(stripped)
    return "\n".join(comments)


# --- .env.example ------------------------------------------------------------


def _strings(node: object) -> list[str]:
    """Every string key and value in parsed YAML, so comments are left out."""
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [text for key, value in node.items() for text in _strings(key) + _strings(value)]
    if isinstance(node, list):
        return [text for item in node for text in _strings(item)]
    return []


def test_env_example_defines_every_compose_variable() -> None:
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    referenced = {name for text in _strings(compose) for name in COMPOSE_VAR.findall(text)}
    assert referenced, "compose.yaml references no variables"
    assert referenced - set(_env_example_entries()) == set()


def test_env_example_holds_only_placeholders() -> None:
    real_looking = [
        key
        for key, value in _env_example_entries().items()
        if value not in ("", PLACEHOLDER_SECRET) and not PLACEHOLDER_EMAIL.match(value)
    ]
    assert real_looking == []


@pytest.mark.parametrize("word", ["PASSWORD", "SECRET", "TOKEN"])
def test_env_example_secret_keys_are_change_me_or_empty(word: str) -> None:
    values = {key: value for key, value in _env_example_entries().items() if word in key}
    assert values, f"no {word} key in .env.example"
    assert set(values.values()) <= {"", PLACEHOLDER_SECRET}


def _charset_rule_blocks() -> list[str]:
    blocks = ["\n".join(block) for block in _env_example_comment_blocks()]
    matching = [block for block in blocks if CHARSET_RULE in block.lower()]
    assert matching, f"no comment in .env.example states the {CHARSET_RULE!r} rule"
    return matching


def test_env_example_charset_rule_is_scoped_to_database_passwords() -> None:
    unscoped = [
        block
        for block in _charset_rule_blocks()
        if "database password" not in block.lower()
        and not all(key in block for key in DB_PASSWORD_KEYS)
    ]
    assert unscoped == []


def test_env_example_charset_rule_leaves_out_nocodb_admin_password() -> None:
    assert not any("NOCODB_ADMIN_PASSWORD" in block for block in _charset_rule_blocks())
    assert CHARSET_RULE not in _comments_near("NOCODB_ADMIN_PASSWORD").lower()


def test_env_example_nocodb_admin_password_comment_mentions_special_character() -> None:
    assert "special" in _comments_near("NOCODB_ADMIN_PASSWORD").lower()


# --- mise.toml ---------------------------------------------------------------


@pytest.mark.parametrize("name", PHASE1_TASKS)
def test_mise_defines_phase1_task(name: str) -> None:
    task = _mise_tasks().get(name)
    assert isinstance(task, dict), f"mise task {name!r} is missing"
    assert _run_commands(task), f"mise task {name!r} runs nothing"


def test_no_mise_task_runs_compose_down_with_volumes() -> None:
    offenders = []
    for name, task in _mise_tasks().items():
        for command in _run_commands(task):
            words = set(command.split())
            removes_volumes = "down" in words and bool({"-v", "--volumes"} & words)
            if removes_volumes or "--volumes" in command:
                offenders.append((name, command))
    assert offenders == []


def test_mise_up_starts_compose_detached() -> None:
    commands = _run_commands(_mise_tasks()["up"])
    assert any("docker compose up" in command and "-d" in command.split() for command in commands)


def test_mise_dev_runs_compose_watch() -> None:
    assert "docker compose watch" in _run_commands(_mise_tasks()["dev"])


def test_mise_backup_runs_backup_script() -> None:
    commands = _run_commands(_mise_tasks()["backup"])
    assert any("scripts/backup.ps1" in command for command in commands)


@pytest.mark.parametrize("name", PENDING_TASKS)
def test_mise_pending_task_is_marked_not_yet_available(name: str) -> None:
    task = _mise_tasks().get(name)
    assert isinstance(task, dict), f"mise task {name!r} is missing"
    assert PENDING_MARKER in str(task.get("description", ""))


def test_mise_not_yet_available_tasks_reference_no_existing_script() -> None:
    stale = [
        (name, reference)
        for name, task in _mise_tasks().items()
        if PENDING_MARKER in str(task.get("description", ""))
        for command in _run_commands(task)
        for reference in SCRIPT_REFERENCE.findall(command)
        if (ROOT / reference.replace("\\", "/")).is_file()
    ]
    assert stale == []


# --- scripts/backup.ps1 ------------------------------------------------------


def test_backup_script_never_deletes() -> None:
    lines = BACKUP.read_text(encoding="utf-8").splitlines()
    offenders = [line.strip() for line in lines if DELETE_COMMAND.search(line)]
    assert offenders == []


def test_backup_script_never_removes_volumes() -> None:
    text = BACKUP.read_text(encoding="utf-8")
    assert "down -v" not in text
    assert "--volumes" not in text
    assert not re.search(r"volume\s+(?:rm|prune)", text, flags=re.IGNORECASE)


def test_backup_script_runs_pg_dumpall() -> None:
    assert "pg_dumpall" in BACKUP.read_text(encoding="utf-8")


def test_backup_script_archives_every_declared_volume() -> None:
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    declared = set((compose.get("volumes") or {}).keys())
    match = re.search(r"\$VolumeKeys\s*=\s*@\(([^)]*)\)", BACKUP.read_text(encoding="utf-8"))
    assert match, "backup.ps1 does not list the volumes it archives"
    archived = set(re.findall(r"'([^']+)'", match.group(1)))
    assert archived == declared


# --- docker/agent/Dockerfile -------------------------------------------------


def test_dockerfile_pins_every_base_image_by_digest() -> None:
    images = _from_images()
    assert images, "Dockerfile has no FROM"
    unpinned = [image for image in images if not SHA256_PIN.search(image)]
    assert unpinned == []


def test_dockerfile_pins_uv_image_by_digest() -> None:
    uv_images = [image for image in _from_images() if "astral-sh/uv" in image]
    assert uv_images, "Dockerfile does not take uv from the astral-sh/uv image"
    assert all(SHA256_PIN.search(image) for image in uv_images)


def test_dockerfile_copy_from_uses_a_stage_or_a_pinned_image() -> None:
    stages = _stage_names()
    unpinned = []
    for instruction, arguments in _dockerfile_instructions():
        if instruction != "COPY":
            continue
        for source in re.findall(r"--from=(\S+)", arguments):
            if source not in stages and not SHA256_PIN.search(source):
                unpinned.append(source)
    assert unpinned == []


def test_dockerfile_final_image_is_python_312() -> None:
    final = _from_images()[-1]
    assert final.startswith("python:3.12")


def test_dockerfile_runs_as_non_root_user() -> None:
    users = [args for instruction, args in _dockerfile_instructions() if instruction == "USER"]
    assert users, "Dockerfile has no USER, so the container runs as root"
    assert users[-1] not in ROOT_USERS


def test_dockerfile_user_comes_after_last_run() -> None:
    instructions = [instruction for instruction, _ in _dockerfile_instructions()]
    last_user = max(i for i, name in enumerate(instructions) if name == "USER")
    later = instructions[last_user + 1 :]
    assert "RUN" not in later
    assert "FROM" not in later


def test_dockerfile_every_uv_sync_is_locked() -> None:
    syncs = [
        args
        for instruction, args in _dockerfile_instructions()
        if instruction == "RUN" and "uv sync" in args
    ]
    assert syncs, "Dockerfile never runs uv sync"
    assert all("--locked" in args.split() for args in syncs)


def test_dockerfile_never_uses_pip() -> None:
    runs = [args for instruction, args in _dockerfile_instructions() if instruction == "RUN"]
    assert not any(re.search(r"(?<![\w-])pip3?\s+install", args) for args in runs)


# --- docker/db-init/init.sh --------------------------------------------------


def test_sql_statements_helper_ignores_commented_out_statements() -> None:
    script = (
        "psql <<-'SQL'\n"
        "-- REVOKE CONNECT ON DATABASE postgres FROM PUBLIC;\n"
        "SELECT 1; -- GRANT CONNECT ON DATABASE app TO app;\n"
        "SQL\n"
    )
    statements = _sql_statements(script)
    assert statements == ["SELECT 1"]


def test_sql_statements_helper_keeps_double_dash_inside_string_literal() -> None:
    script = "psql <<-'SQL'\nSELECT 'a -- b', 'it''s -- here';\nSQL\n"
    assert _sql_statements(script) == ["SELECT 'a -- b', 'it''s -- here'"]


def test_db_init_every_create_is_guarded() -> None:
    creates = [s for s in _db_init_sql_statements() if re.search(r"\bCREATE\b", s, re.I)]
    assert creates, "init.sh creates nothing"
    unguarded = [s for s in creates if not re.search(r"\b(?:IF|WHERE) NOT EXISTS\b", s, re.I)]
    assert unguarded == []


def test_db_init_never_drops() -> None:
    text = DB_INIT.read_text(encoding="utf-8")
    assert not re.search(r"\bDROP\b", text, flags=re.IGNORECASE)


@pytest.mark.parametrize("database", ["app", "hatchet", "nocodb"])
def test_db_init_ensures_database(database: str) -> None:
    text = DB_INIT.read_text(encoding="utf-8")
    assert re.search(rf"^ensure_database {database}\b", text, flags=re.MULTILINE)


def test_db_init_fails_fast() -> None:
    text = DB_INIT.read_text(encoding="utf-8")
    assert re.search(r"^set -[a-z]*e", text, flags=re.MULTILINE)
    assert "ON_ERROR_STOP=1" in text


def test_db_init_revokes_connect_on_postgres_database_from_public() -> None:
    revokes = _database_privileges("REVOKE")
    assert any(
        database == "postgres" and _covers_connect(privileges) and "public" in grantees
        for database, privileges, grantees in revokes
    )


@pytest.mark.parametrize("database", SERVICE_DATABASES)
def test_db_init_revokes_connect_on_service_database_from_public(database: str) -> None:
    revokes = _database_privileges("REVOKE")
    assert any(
        target == database and _covers_connect(privileges) and "public" in grantees
        for target, privileges, grantees in revokes
    )


@pytest.mark.parametrize("database", SERVICE_DATABASES)
def test_db_init_grants_connect_on_service_database_to_its_own_role(database: str) -> None:
    grants = _database_privileges("GRANT")
    assert any(
        target == database and _covers_connect(privileges) and database in grantees
        for target, privileges, grantees in grants
    )


def test_db_init_grants_connect_on_each_database_only_to_its_own_role() -> None:
    grants = [
        (database, grantees)
        for database, privileges, grantees in _database_privileges("GRANT")
        if _covers_connect(privileges)
    ]
    assert grants, "init.sh grants CONNECT on no database"
    foreign = [(database, grantees) for database, grantees in grants if grantees != {database}]
    assert foreign == []


def test_db_init_has_unix_line_endings() -> None:
    # The script runs under /bin/sh in the container; a CR breaks every line.
    assert b"\r" not in DB_INIT.read_bytes()


# --- compose volumes ---------------------------------------------------------


def test_hatchet_lite_mounts_hatchet_config_volume() -> None:
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    mounts = [str(entry) for entry in compose["services"]["hatchet-lite"].get("volumes") or []]
    assert any(entry.split(":")[0] == "hatchet-config" for entry in mounts)
