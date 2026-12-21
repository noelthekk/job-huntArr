# job-agent: Architecture

Status: draft from Phase 0. Decisions marked **(open)** wait on answers in `PLAN.md`, section 6.

Change from the original brief: **Hatchet replaces Temporal** (decision 2026-12-21). The brief's "workflows, activities, signals, Temporal Schedule" map to Hatchet as described in "Hatchet mapping" below.

## Purpose

A local system that:

1. Finds jobs on company career pages (Greenhouse, Lever, Ashby, Workday, and unknown sites).
2. Shows them in a dashboard where the user marks which ones to apply to.
3. Pre-fills application forms in the user's own browser and stops before Submit. The user reviews and submits by hand.
4. Researches people at target companies on LinkedIn and drafts outreach. It never sends, connects, likes or follows.
5. Learns over time. Successful LLM browser runs become reusable code ("skills"), and prompts improve with GEPA, using the user's edits as ground truth.

## Components

| Concern | Choice | Notes |
|---|---|---|
| Language / packaging | Python 3.12, uv, one package `job_agent` | ruff, mypy, pytest |
| Orchestration | Hatchet, self-hosted (`hatchet-lite`, Postgres-only mode), `hatchet-sdk` for Python | Durable tasks, DAG workflows, crons, retries, events, concurrency, cancellation, built-in dashboard |
| Database | Postgres, one instance | Databases: `app`, `hatchet`, `nocodb`, `litellm`, `mlflow`, `secrets`. Hatchet also uses Postgres as its message queue, so there is no RabbitMQ |
| Dashboard | NocoDB on the `app` database | Buttons call the trigger API |
| Trigger API | FastAPI | Starts runs, writes controls and pushes events, cancels runs. Called by NocoDB and the extension |
| Model access | LiteLLM proxy only | OpenRouter (cloud), llama.cpp `llama-server` on host :8081 (3 to 4B GGUF) |
| PII redaction | Presidio analyzer + anonymizer | LiteLLM guardrail for prompts, `core/redact.py` for everything else |
| Observability | OpenTelemetry to `grafana/otel-lgtm` | Collector runs redaction and transform processors as a backstop |
| Learning | MLflow (prompt registry, skill versions, runs, eval sets), GEPA | |
| Job sources | strata-harvest (Greenhouse, Lever, Ashby, plus its LLM fallback via LiteLLM), custom Workday adapter (`/wday/cxs/{tenant}/{site}/jobs`) | strata-harvest is pre-alpha, so it is always used behind the `JobSource` interface |
| Browser | Host Chromium, dedicated profile, CDP on 127.0.0.1:9222, custom control extension | Playwright `connect_over_cdp` |
| Secrets | Postgres database `secrets` with its own role: job-site logins plus your personal details | Stored as plain values, protected by access control (no encryption, by choice). Replaces both Vaultwarden and the separate profile store |
| Deployment | Docker Compose profiles `core`, `ui`, `learning` | Chromium and llama-server run on the host |

## Process layout

- **Containers:** Postgres, Hatchet (`hatchet-lite`: engine, API and dashboard in one container), LiteLLM, Presidio (2), API, core worker (`core` profile). NocoDB and otel-lgtm (`ui`). MLflow (`learning`). **(open: profile placement of otel-lgtm)**
- **Host:** Chromium, llama-server, and the **browser worker**. The browser worker is a second Hatchet worker with 1 slot. It runs on the host because it needs CDP on 127.0.0.1, and it reaches the Hatchet engine over gRPC on 127.0.0.1:7077. **(open: confirm)**
- Routing: Hatchet has no task queues. Browser tasks declare a required worker label `browser=true`, and only the host worker carries that label. Everything else (setup, find, network research without a page, learning) runs on the core worker.

## Layering

```
apps/ (api, worker)  ->  workflows/  ->  tasks/  ->  services/  ->  core/
                                           |
                                       plugins/ (resolved via core/registry from config/settings.yaml)
```

- `core/`: models, Protocols, registry, config, llm, log, redact, pacing, control. No dependency on anything above it.
- `services/`: shared capabilities (browser, credentials, task_runner, extract, writer, secrets_store). Depend on `core/` only.
- `plugins/`: concrete implementations of `core/interfaces.py` Protocols (sources, filters, skills, notifiers, storage). Loaded by name through the registry.
- `tasks/` (was `activities/`): Hatchet tasks that do the IO. They resolve plugins and services through the registry.
- `workflows/`: Hatchet orchestrator durable tasks and DAG definitions. Orchestration only: they spawn child tasks, wait for events and branch. They never import plugins or services. A test scans imports to enforce this.

## Workflows

- **setup:** company name to careers URL and ATS type. Probe Greenhouse, Lever and Ashby slug endpoints and Workday URL patterns first. Then try search plus LLM. Otherwise mark the company for manual entry.
- **find:** a Hatchet cron, plus a catch-up check (Hatchet crons do not backfill missed runs; see below). One child run per company: list jobs, fetch descriptions for new jobs only, filter by keywords, dedup, save. Stores `posted_at` (from the ATS, nullable, may be approximate) and `first_seen_at`. Days since posted lives only in a database view.
- **fill:** manual trigger for jobs marked `apply`. One child run per job. It works as a loop of small tasks and checks controls before each step (`pause`, `resume`, `take_over`, `skip_field`, `cancel`). Cancel uses Hatchet's native cancellation, which stops a running task mid-action. On resume it re-reads the page and never overwrites fields the user changed. It stops before Submit, sets `ready_for_review`, and waits for a `submitted` or `skipped` event.
- **network:** LinkedIn company page, open jobs, and a people search (similar roles, recruiters). It researches each person and drafts a connection note and a follow-up. Read and draft only. Strict pacing with a daily cap from config.
- **learning:** weekly. Reads redacted `task_runs` and human diffs, runs GEPA per component (writer, extractor, form_answers, skill_gen), logs to MLflow and proposes winners. Nothing goes live without user approval.

## Hatchet mapping

| Brief said (Temporal) | Hatchet equivalent | Notes |
|---|---|---|
| Workflow | Durable task in `workflows/` (`@hatchet.durable_task`) | Checkpoints at waits and child spawns, and is evicted from the worker while waiting. It is not a deterministic replay sandbox, so it stays orchestration-only by convention plus the import test |
| Child workflow | `await child.aio_run(...)` / `aio_run_many` from the durable task | Fan-out per company or per job |
| Activity | Task in `tasks/` (`@hatchet.task`) with `retries`, `backoff`, `execution_timeout` | |
| Task queue | Worker labels (`browser=true`) | |
| Signal | **Control row + event.** The API writes the control to `run_controls` in the app DB and pushes a Hatchet event (`fill.control`, filtered by run id) | See "Fill controls" |
| Heartbeat + cancel | `hatchet.runs.aio_cancel(run_id)`; async tasks get `asyncio` cancellation, sync code checks `ctx.exit_flag`. `ctx.refresh_timeout` extends long steps | |
| Schedule with 24h catch-up | Cron `find-daily` plus a `find-catchup` check that runs on worker start and hourly. It triggers find if the last successful run in `app.workflow_runs` is older than the cron interval and younger than 24h past due | Hatchet crons have no catch-up window |
| `max_parallel_companies` | `ConcurrencyExpression` on the per-company child, `max_runs=N` | |
| Temporal UI | Hatchet dashboard | |
| Time-skipping test env and replay tests | None in Hatchet. Orchestration logic lives in pure step functions tested without Hatchet. A thin `@pytest.mark.infra` suite runs end to end against `hatchet-lite` | |

### Fill controls

A durable task can only wait for an event; it cannot poll for one between steps. So controls are state, not messages:

1. The API (from NocoDB or the extension) writes `{run_id, control, field?, at}` to `run_controls` and pushes the event `fill.control`.
2. Before every step, the orchestrator runs a cheap `read_control` task and acts on the latest control. `skip_field` marks a field skipped. `pause` and `take_over` make it wait with `aio_wait_for_event("fill.control", filter "input.run_id == '<id>' && input.control == 'resume'")`.
3. `cancel` cancels the Hatchet run directly, which also stops a step mid-action. The current page step catches the cancellation, saves a redacted trace and exits.
4. After Submit is reached, the task waits for a `fill.done` event with either `submitted` or `skipped`, using an or-group with a long `SleepCondition` timeout so abandoned runs close.

`core/control.py` owns the control model and the read/write helpers. The API, the extension and the fill workflow share it.

## Credentials and personal details

Logins and personal details live in their own Postgres database, `secrets`, on the same instance as everything else. It is never the `app` database, because NocoDB reads `app` and would show the tables in the browser.

**Access.** The database is owned by the role `secrets_rw`. `REVOKE CONNECT ... FROM PUBLIC` means no other role (NocoDB, LiteLLM, Hatchet, MLflow, the core worker's `app_rw`) can even connect. Only two things use `secrets_rw`: the browser worker on the host and the `job-agent secrets` CLI, both connecting to Postgres on 127.0.0.1. Its password is in `.env` only.

**Schema** (its own small Alembic environment in `migrations/secrets/`):

| Table | Columns |
|---|---|
| `profile_values` | `key` (`EMAIL`, `PHONE`, `FULL_NAME`, `ADDRESS`, `LINKEDIN_URL`, ...), `value`, `updated_at` |
| `logins` | `site` (host, or host plus Workday tenant path), `username`, `password`, `notes`, `updated_at` |
| `history` | `id`, `table_name`, `row_key`, `old_row`, `changed_at`, `change` (update/delete). Written by trigger, append-only, so an overwrite or delete can always be undone |

**No encryption (your choice, to keep management minimal).** Values are stored as plain text. There is no key or passphrase to manage. Protection comes from access control instead:
- Postgres listens only on 127.0.0.1.
- Only `secrets_rw` can connect to this database, so NocoDB and the other containers cannot read it.
- Values never leave `services/secrets_store.py` except to be typed into a page.
- `core/redact.py` masks them anywhere else they might appear.

The cost: anyone who can read the Postgres volume or a backup folder can read the logins. Keep backups on this machine or a drive you control.

**Not losing it.**
- It lives on the `pgdata` volume, so it survives restarts and `down`/`up`.
- `scripts/backup.ps1` dumps Postgres (this database included) into `backups/<timestamp>/`, and the restore drill covers it.
- The `history` table keeps every previous value.

**Editing.**
- `uv run job-agent secrets add-login <site>` prompts for username and password (hidden input).
- `set-profile <KEY>` sets a personal detail.
- `list` shows site names and profile keys only, never values.
- `remove-login <site>` deletes a login; it stays in `history`.
- `restore <site>` brings back the previous value.

**Who reads it.** Only `services/secrets_store.py`.
- Profile values are reached only through `resolve("{{EMAIL}}")`, which `type_value` uses.
- Logins are reached only through `credentials.login(...)`.
- All values, usernames and passwords included, are given to `core/redact.py` as a deny-list, so they are masked anywhere they might appear.

**Logging in.**
- The credentials service finds the login fields without an LLM: `autocomplete="username"` or `"current-password"`, `type=email` or `password`, or an approved per-site skill.
- The LLM agent may ask for a login but never sees the values.
- The service types with Playwright, submits, checks whether the login worked and returns only a `LoginResult`.
- Passwords are in Python memory only while they are typed. They never reach the LLM, logs, traces, `task_runs` or snapshots, and a canary test proves it.

## Persistence

All state survives `docker compose restart`, `stop`/`start` and `down`/`up`. Only `down -v` or deleting a volume removes data. No script or task in this repo ever runs `down -v`.

| Service | State | Where it lives |
|---|---|---|
| Postgres | `app`, `hatchet`, `nocodb`, `litellm`, `mlflow`, `secrets` databases | Named volume `pgdata` at `/var/lib/postgresql/data` |
| Hatchet lite | Runs, crons, events, queue | Postgres `hatchet` database. Any generated config or keys directory is mounted to the volume `hatchet-config` (the S1.2 brief checks which paths hatchet-lite writes) |
| NocoDB | Metadata | Postgres `nocodb` database. Uploads go to the volume `nocodb-data` |
| LiteLLM | Spend logs, keys | Postgres `litellm` database |
| MLflow | Runs, registry | Postgres `mlflow` database. Artifacts go to the volume `mlflow-artifacts` |
| otel-lgtm | Logs, traces, metrics (disposable) | Volume `lgtm-data`. Dashboards are provisioned from `config/grafana/`, so losing this volume only loses history |
| Presidio | none | stateless |
| Secrets | Logins and personal details | Postgres `secrets` database, with history of every change |

Named volumes, not bind mounts: on Docker Desktop for Windows, Postgres on a bind-mounted NTFS folder has permission and fsync problems. Backups (`scripts/backup.ps1`) run `pg_dumpall` through `docker exec` and tar each named volume into `backups/<timestamp>/`. `scripts/restore.ps1` reverses that. Both are tested by a restore drill in the infra suite.

## Data

Tables: `companies`, `search_terms` (term, type include/exclude, active), `jobs`, `applications`, `contacts`, `skills`, `task_runs`. A view `jobs_view` computes days since posted.

Added for Hatchet: `run_controls` (fill controls) and `workflow_runs` (last successful run per workflow, for the find catch-up check).

`task_runs`: run_id, task, site, path (skill/agent/human), skill_version, success, duration_ms, tokens, error, actions (redacted step trace), artifacts (redacted screenshot/DOM refs, failures only, 30-day retention), human_diff.

Real personal details and logins live only in the `secrets` database, never in the `app` database or any LLM-visible text.

## Hard rules

1. Workflows (Hatchet orchestrator tasks in `workflows/`) contain orchestration only. They never import concrete plugins.
2. Every LLM call goes through `core/llm.py`, which only calls LiteLLM.
3. Every page task goes through `task_runner`: use a skill if one exists, else the LLM agent, then propose a skill. New or changed skills are proposals for user review. Generated code never runs without user approval.
4. Passwords never reach the LLM, logs or traces. Only the credentials service reads them from the `secrets` database, types them with Playwright and returns only success or failure.
5. Personal details (name, email, phone, address) reach the LLM only as placeholders like `{{EMAIL}}`. Plain code substitutes real values from the `secrets` database when typing.
6. Everything written to logs, `task_runs`, DOM snapshots, screenshots and GEPA datasets passes through `core/redact.py` first.
7. All ports bind to 127.0.0.1. No secrets in code or git. Use `.env` (git-ignored) and `.env.example`.
8. Tests never hit live sites or live models. They use saved fixtures and fake LLM responses.
9. Reuse shared modules. Logic needed by two modules belongs in `core/` or a service.
10. Drafted messages and screening answers are plain, conversational English, with no em-dashes, no decorative punctuation and nothing that reads as AI-written. Research the person or role first, then draft.

## Defence in depth for PII

1. Placeholders: real values never enter prompts (rule 5).
2. `core/redact.py`: everything persisted or logged (rule 6).
3. LiteLLM Presidio guardrail: catches anything that slipped into a prompt.
4. OTel collector redaction processor: last pattern-based backstop on exported telemetry.

Layers 2 and 3 share one recognizer config (`config/presidio/`) so they agree on what counts as PII.
