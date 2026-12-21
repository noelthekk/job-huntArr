# The agent image: our Hatchet worker. Built by compose.yaml (context: project root).
# Base images are pinned by multi-arch index digest. Upgrade the tag and digest together.

FROM ghcr.io/astral-sh/uv:0.11.8@sha256:3b7b60a81d3c57ef471703e5c83fd4aaa33abcd403596fb22ab07db85ae91347 AS uv

FROM python:3.12.16-slim-trixie@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14

# Same uv as the host (pyproject.toml `required-version`), so uv.lock is read the same way.
COPY --from=uv /uv /usr/local/bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:${PATH}"

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /app --no-create-home \
        --shell /usr/sbin/nologin app

WORKDIR /app

# Dependencies first, so a code edit does not reinstall them. --locked fails
# instead of re-resolving if uv.lock is out of date with pyproject.toml.
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project

# The project itself. pyproject.toml names CLAUDE.md as its readme, so the build needs it.
# src/ and migrations/ belong to the runtime user so `docker compose watch` can sync into them.
COPY CLAUDE.md alembic.ini ./
COPY --chown=app:app migrations/ migrations/
COPY --chown=app:app src/ src/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev

USER app

# Entrypoint lands in P1.14 (src/job_agent/apps/worker.py).
CMD ["python", "-m", "job_agent.apps.worker"]
