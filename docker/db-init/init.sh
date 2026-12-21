#!/bin/sh
# Creates each service's role and database in the shared Postgres if missing.
#
# Idempotent: safe on every `docker compose up`. It never drops anything. Each run
# also re-applies the role password from .env, so changing one there and running
# `up` again keeps the role in step. To add a database later, add one `ensure_database` line.
# CONNECT on each database goes only to its own role; REVOKE and GRANT are safe to repeat.
#
# Connection settings come from PGHOST, PGPORT, PGUSER, PGPASSWORD and PGDATABASE.
# Names and passwords are passed as psql variables and quoted with format(%I, %L),
# so no value is ever spliced into SQL text.
set -eu

ensure_database() {
    name="$1"
    password="$2"
    if [ -z "$password" ]; then
        echo "db-init: no password given for role '$name'" >&2
        exit 1
    fi
    psql --no-psqlrc --quiet -v ON_ERROR_STOP=1 \
        -v name="$name" -v password="$password" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN', :'name')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'name') \gexec
SELECT format('ALTER ROLE %I WITH LOGIN PASSWORD %L', :'name', :'password') \gexec
SELECT format('CREATE DATABASE %I OWNER %I', :'name', :'name')
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'name') \gexec
SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC', :'name') \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO %I', :'name', :'name') \gexec
SQL
    echo "db-init: database '$name' ready"
}

# Service roles must not reach the superuser's maintenance database. The superuser
# itself bypasses this check, so backups and test fixtures still connect.
restrict_maintenance_database() {
    psql --no-psqlrc --quiet -v ON_ERROR_STOP=1 <<'SQL'
REVOKE CONNECT ON DATABASE postgres FROM PUBLIC;
SQL
    echo "db-init: database 'postgres' closed to PUBLIC"
}

ensure_database app "${APP_DB_PASSWORD:-}"
ensure_database hatchet "${HATCHET_DB_PASSWORD:-}"
ensure_database nocodb "${NOCODB_DB_PASSWORD:-}"
restrict_maintenance_database
