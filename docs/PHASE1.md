# job-agent: Phase 1 plan, v0.1: job link aggregator (freehire + Greenhouse)

Phase 1 is what gets built now. It ships as **v0.1** (`version = "0.1.0"` in `pyproject.toml`, git tag `v0.1.0`). Where this file and `PLAN.md` disagree, this file wins. `PLAN.md` stays the draft for later phases (browser fill, LinkedIn, learning), to be re-planned before they start.

## 1. Goal

v0.1 is a **link aggregator**. Every day it collects links to new intern, junior and mid-level software, AI/ML and data jobs, with enough detail to decide (title, company, location, posted date, and seniority, visa and salary when the source gives them). It puts them in one Postgres table you browse and track in NocoDB. You click a link to read the posting and apply yourself.

To keep it light, it **never makes a request per job**: one request per freehire results page and one per Greenhouse board. It stores a description only when it arrives in that same response (Greenhouse does; freehire's needs an extra call, so it is skipped). The links come from two sources:

1. **freehire**: one API that aggregates many boards. Ported from `freehire-nocodb`. It is also how companies are **discovered**.
2. **Greenhouse**: the one ATS in v0.1. It is read straight from each company's public job board API.

### Why Greenhouse first

| ATS | Calls to get every open job with descriptions | Auth | Pagination | Catches |
|---|---|---|---|---|
| **Greenhouse** | **1** (`GET .../boards/{token}/jobs?content=true`) | none | none | Official public docs. Widely used by tech companies. The posted date needs care (see section 4) |
| Ashby | 1 | none | none | Also easy. Fewer companies use it |
| Lever | 1 or more | none | `skip`/`limit` | Two hosts (global and EU). A 404 can just mean "try the EU host" |
| Workday | 1 per 20 jobs, plus 1 per job for descriptions | none | yes, at most 20 per page | No official docs, the host (`wdN`) and site can't be guessed, and dates are text like "Posted 3 Days Ago" |

Greenhouse and Ashby are about equally easy. Greenhouse wins because it has official documentation and is used by more of the companies you are likely to target.

**Not in v0.1:**
- the other ATSs (see [`ROADMAP.md`](ROADMAP.md))
- any browser automation: nothing logs in, fills or clicks for you. You apply by hand
- applying automatically (a later version, see [`ROADMAP.md`](ROADMAP.md))
- LLMs, LinkedIn, personal details, logins, learning
- fetching full descriptions with extra calls
- an API

So v0.1 needs none of LiteLLM, Presidio, MLflow, otel-lgtm, llama-server, strata-harvest, the `secrets` database or the extension.

### Opening links in Chrome

Every job's `url` opens in Chrome in one click, two ways:

1. **From NocoDB.** `url` is a NocoDB URL field (clickable), and an **Open** button column sits **right next to it in every row** (NocoDB's "Open URL" button action on `{url}`), opening the posting in a new tab. Column order in every job view: `title` (NocoDB keeps the display column first), `url`, **Open**, then `status`, `company`, `location`, `posted_at`, and the rest. Use NocoDB in Chrome and links open there. If you open NocoDB in another browser, links follow it; setting Chrome as the Windows default browser makes that irrelevant.
2. **In bulk from the command line.** `mise run open -- --limit 15` opens the newest unopened matching jobs as Chrome tabs (newest first) and stamps `opened_at`, so the next run shows the next batch. Options: `--status interested` (open a status instead of new ones), `--company monzo`, `--dry-run` (print the links only), `--reopen` (ignore `opened_at`). It runs on the host (Windows), finds `chrome.exe` in its standard install locations (overridable with `CHROME_PATH` in `.env`), and only launches Chrome with the links. There is no automation, so it is not "browser stuff".

Links are cleaned before they are stored (`utm_*` tracking stripped) and always point at the posting itself where the source gives one (`absolute_url` for Greenhouse, the job `url` for freehire).

**Done when:**
- `mise run up` starts everything.
- A find run fills NocoDB with deduplicated jobs from freehire and Greenhouse.
- Your `status` and `notes` survive re-runs and container restarts.
- The fast, db and infra test suites are green.
- `v0.1.0` is tagged.

## 2. Runtime: everything in Docker

```mermaid
flowchart LR
  subgraph Internet["Internet"]
    FH["freehire API"]
    GH["Greenhouse<br/>boards-api.greenhouse.io"]
  end

  subgraph Docker["Docker Compose project job-agent, ports on 127.0.0.1 only"]
    AG["agent<br/>Hatchet worker: setup, find, catchup<br/>our code, built from Dockerfile"]
    HAT["hatchet-lite<br/>engine + dashboard :8888"]
    NOCO["NocoDB :8090"]
    DBI["db-init<br/>one-shot, creates databases"]
    PG[("Postgres :5433<br/>official postgres image, no extensions<br/>databases: app, hatchet, nocodb<br/>volume pgdata")]
  end

  YOU(["You, in a browser"])

  YOU --> NOCO
  YOU -- "runs, logs, run now" --> HAT
  AG <-- "gRPC" --> HAT
  AG -- "Repository" --> PG
  HAT --> PG
  NOCO --> PG
  DBI --> PG
  AG --> FH
  AG --> GH
```

| Service | Image | Port (host) | State |
|---|---|---|---|
| `postgres` | **plain official `postgres` image** (no Supabase, no extensions), major version pinned to one that hatchet-lite and NocoDB both support (check; 17 is the safe default), pinned by digest | `127.0.0.1:5433` (for host-run db tests) | volume `pgdata` |
| `db-init` | same image, runs once per `up` | none | creates `app`, `hatchet`, `nocodb` and their roles if missing. Idempotent, so later versions can add databases by adding a line |
| `hatchet-lite` | pinned by digest, Postgres-only mode | `127.0.0.1:8888` (dashboard). gRPC 7077 stays on the Compose network | Postgres `hatchet` database, plus volume `hatchet-config` if it writes keys or config (check the docs) |
| `nocodb` | pinned by tag and digest (as in `freehire-nocodb`) | `127.0.0.1:8090` | Postgres `nocodb` database, volume `nocodb-data` for uploads |
| `agent` | built from `Dockerfile` (uv, Python 3.12, non-root) | none | stateless. `./config` is mounted read-only, so edits to `companies.jsonl` or `settings.yaml` need no rebuild |

One Postgres instance holds three separate databases. Hatchet and NocoDB each keep their own internal tables in their own database. Our job data lives in `app`, which NocoDB shows.

**Why everything fits in Docker:** v0.1 never touches a browser. The only reason to run code on the host was Chromium over CDP, which a container cannot reach reliably on Docker Desktop for Windows. That decision comes back with the browser phase.

**Development loop:**
- `mise run dev` runs `docker compose watch`. Saving a file under `src/` syncs it into `agent` and restarts the worker. Changing `pyproject.toml` or `uv.lock` rebuilds the image.
- Tests run on the host with `uv run pytest`. `-m db` uses the Compose Postgres on `127.0.0.1:5433`, and `-m infra` drives the whole stack.

**No API in v0.1.**
- New companies you add to `config/companies.jsonl` (or in NocoDB) are picked up by the hourly `setup` sweep, or right away with `mise run setup-companies`.
- "Run find now" is the Hatchet dashboard's run button, or `mise run find`.

## 3. Decision: plain Postgres, not Supabase (decided 2026-12-21)

| | Plain Postgres + NocoDB (plan) | Supabase, local (self-hosted or `supabase start`) |
|---|---|---|
| Containers | 2 | About a dozen: Postgres, Studio, Kong, auth, REST, realtime, storage, imgproxy, meta, functions, analytics, vector, pooler |
| What you'd use | Postgres for data, NocoDB for browsing and tracking (views, kanban, filters, CSV) | Postgres plus Studio's table editor. Auth, REST, realtime, storage and functions would sit unused, because Hatchet is the backend and nothing else calls an API |
| Upgrades and secrets to manage | 2 images | About 12 images, plus JWT secret, anon and service keys, and the dashboard password |

Cloud Supabase avoids the containers, but its free plan pauses after a week without activity, has no automatic backups and caps the database at 500 MB, and your data would leave this machine.

### Moving to Supabase later, if needed

Supabase is Postgres underneath, so the move is a dump and a restore. To keep that easy, v0.1 follows four rules:

1. Our code reaches the database only through one connection string (`APP_DATABASE_URL`). Moving means changing that one value.
2. The `app` schema uses only standard Postgres features: no extensions, no custom roles in the schema, migrations through Alembic. It restores cleanly into Supabase's Postgres.
3. Hatchet and NocoDB keep their own databases, so they can stay local or move separately. Only `app` needs to move.
4. Keep the local Postgres major version at or below Supabase's, so a dump restores without changes.

The move itself:
1. `pg_dump --no-owner --no-privileges` the `app` database.
2. Restore it into Supabase with `psql` or the Supabase CLI.
3. Point `APP_DATABASE_URL` (and NocoDB's data source) at Supabase.
4. Run `alembic current` to confirm the schema version.

## 4. Sources

Both sources implement `JobSource` (`PLAN.md` 1.2) and use `core/http.py` for retries, `429`/`Retry-After` and rate-limit pauses. Each brief checks field names against one live response, saved as a fixture; tests stay offline.

| Source | List | Description | Posted date | Notes |
|---|---|---|---|---|
| freehire | `GET /jobs/search` (one request per place and profile, `limit` 100, `offset + limit` 10,000 or less) | not fetched in v0.1 (it needs `/agent/jobs/search`, an extra call). The link is enough | `posted_at`, plus `reality.age_days` | Ported. Warns on `meta.ignored_params`, drops Telegram, optional direct-only via `/jobs/facets`, `verify_location` with aliases. Personal, non-commercial use |
| Greenhouse | `GET https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true`: every open job in one response | included (`content`, HTML-escaped, so unescape and strip to text) | `first_published` if the list has it, otherwise `updated_at` with `posted_at_approx = true`. No per-job calls | `absolute_url`, `location.name`, `departments`, `offices`. An unknown token returns 404 |

**Greenhouse detection** (`core/ats.py`, pure functions plus one probe):
- `parse_greenhouse_url(url) -> GreenhouseRef | None` recognises `boards.greenhouse.io/{token}/jobs/{id}`, `job-boards.greenhouse.io/{token}/jobs/{id}` and embed links with `gh_jid={id}` plus a `for={token}` parameter.
- `slug_candidates(company_name)` produces candidates such as `acme`, `acmeinc`, `acmeai`.
- `probe_greenhouse(candidates)` returns the first token whose `/jobs` endpoint answers 200 with a valid board.
- Links to other ATSs are not parsed in v0.1. Those companies stay `ats_type = unknown`, with the link kept in `careers_url`, ready for later versions.

**Dedup across sources:** a freehire job whose `url` parses to a Greenhouse job is stored under the Greenhouse key `(company, greenhouse, job_id)`. freehire's enrichment (seniority, visa, salary) fills empty columns on that row. Everything else keeps the freehire key. No fuzzy matching.

## 5. Workflows (Hatchet)

| Workflow | Trigger | Steps |
|---|---|---|
| `find` | daily at `find.daily_at` (default 07:00 Europe/London) + `catchup` + manual | 1. freehire: one child per search profile and place, then save every job and mark which ones match, and record discovered companies. 2. Greenhouse: one child per company with a Greenhouse token, concurrency `max_parallel_companies`: list jobs (one request per board), save every job and mark which ones match, mark jobs no longer listed as `closed`. 3. Write a summary to `workflow_runs` |
| `setup` | cron hourly + after `find` + worker start + manual | 1. Sync `config/companies.jsonl` into `companies` (section 6.1). 2. For every company with no ATS: use the file's `greenhouse_token` if given, else parse known job links, then probe Greenhouse tokens, else leave it as `unknown` |
| `catchup` | worker start + hourly | Runs `find` if the last success is overdue and less than 24h late (Hatchet crons do not backfill) |

Matching (`plugins/filters/keyword.py`). **Every scraped link is kept.** The filter does not drop jobs; it sets `matched` and lists `filter_reasons`, so NocoDB's main views show matches and an "All jobs" view shows everything:
- Include and exclude terms from `search_terms`, matched on the title (and on the description when the source included one).
- Seniority excludes (senior, staff, principal, lead, ...).
- A location check with the same place aliases as freehire.

## 6. Data (`app` database)

| Table | Key columns |
|---|---|
| `companies` | `id`, `name`, `name_key` (lowercased, spaces collapsed; unique), `careers_url`, `ats_type` (`greenhouse`, `unknown`; more values later), `ats_slug`, `active`, `notes`, `origin` (`file`, `freehire`, `nocodb`), `discovered_at`, `file_synced_at` |
| `search_terms` | `term`, `type` (include/exclude), `field` (title/description/location), `active`. Seeded from the freehire project's categories, seniority and places |
| `jobs` | `id`, `company_id`, `source`, `source_job_id`, `via`, `title`, `url`, `location`, `location_verified`, `work_mode`, `seniority`, `category`, `employment_type`, `visa_sponsorship`, `salary_min`, `salary_max`, `salary_currency`, `salary_period`, `description` (nullable; only when it came free with the listing), `posted_at`, `posted_at_approx`, `first_seen_at`, `last_seen_at`, `closed_at`, `matched`, `filter_reasons`, `opened_at`. User-owned: `status` (new, interested, applied, rejected, ignore), `notes`, `applied`. Unique `(company_id, source, source_job_id)` |
| `workflow_runs` | `workflow`, `run_id`, `ok`, `started_at`, `finished_at`, `summary` |
| view `jobs_view` | adds `days_since_posted = current_date - COALESCE(posted_at, first_seen_at)::date`, joins the company name |

Re-ingest never writes user-owned columns (the `freehire-nocodb` contract).

### 6.1 Companies: `config/companies.jsonl` plus the table

The `companies` table is the master copy. Everything reads from it, and NocoDB shows it. `config/companies.jsonl` is your hand-picked list, tracked in git. Data flows one way, from the file to the table, never back.

One company per line. Only `name` is required:

```json
{"name": "Monzo", "greenhouse_token": "monzo"}
{"name": "Wise"}
{"name": "Old Co", "active": false}
{"name": "Acme AI", "careers_url": "https://boards.greenhouse.io/acmeai", "notes": "friend works there"}
```

| Field | Meaning |
|---|---|
| `name` (required) | Matched to the table by `name_key`, so `Monzo`, `monzo` and `Monzo ` are the same company |
| `greenhouse_token` | Skip detection and use this board token |
| `careers_url` | A board or job link; setup parses it |
| `active` | `false` switches the company off. It stays in the table with its jobs, and find skips it |
| `notes` | Free text, shown in NocoDB |

Sync rules (run at the start of every `setup`):
- A new name is added with `origin = file`.
- A name that already exists (for example, discovered through freehire) is updated with the fields the line sets, and its origin becomes `file`. Fields the line leaves out are not touched.
- Deleting a line changes nothing in the table. Use `"active": false` to switch a company off.
- Companies from freehire or NocoDB never get written to the file.
- A bad line (invalid JSON, unknown field, missing `name`, or a duplicate name) is reported with its line number in the log and the Hatchet run. That line is skipped and the other lines still sync.

## 7. Modules and order

Same loop as `PLAN.md` section 4: tester (red), then coder (green), then tester (verify), then reviewer. One commit per module. The exact public API every test targets is in [`briefs/v0.1-contracts.md`](briefs/v0.1-contracts.md).

| Group | Module | Owns | Depends on |
|---|---|---|---|
| A | **P1.1 repo-tooling** | `pyproject.toml` (version 0.1.0), `uv.lock`, `.python-version`, `.gitignore` (already exists: extend it, never loosen it), `.env.example`, `mise.toml` (`setup`, `up`, `down`, `dev`, `logs`, `find`, `open`, `setup-companies`, `hatchet-token`, `nocodb-setup`, `backup`, `restore`, `export`, `lint`, `test`, `test-db`, `test-infra`; in v0.1 `restore` and `export` are placeholders marked "not yet available": `restore` until the restore script lands, `export` until P1.15 nocodb-setup), `Dockerfile`, `tests/conftest.py`, package skeleton | none |
| B | **P1.2 compose** | `compose.yaml` (5 services, named volumes, health checks, `restart: unless-stopped`, `develop.watch`), `docker/db-init/`, `scripts/backup.ps1`. Moved: `hatchet_token.ps1` moves to P1.14 (needs a running Hatchet to confirm token creation); `restore.ps1` moves to the second batch with its own tests (it overwrites the database, so it is written only with tests) | P1.1 |
| B | **P1.3 core-config** | `core/config.py`, `config/settings.yaml` (freehire profiles and places, Greenhouse settings, schedules, concurrency), `core/companies_file.py` (parse and validate `companies.jsonl` into `CompanyEntry` models, with per-line errors), `config/companies.jsonl` (starts empty) | P1.1 |
| B | **P1.4 core-models-interfaces** | `core/models.py`, `core/interfaces.py`, `core/errors.py` (v0.1 subset: `JobSource`, `Filter`, `Repository`) | P1.1 |
| B | **P1.5 core-log-http** | `core/log.py` (structured JSON logs, URL query tokens masked), `core/http.py` (ported retry helper, `strip_tracking`) | P1.3 |
| C | **P1.6 migrations** | `alembic.ini`, `migrations/` (4 tables, view, seed `search_terms`) | P1.4 |
| C | **P1.7 ats-detect** | `core/ats.py` (Greenhouse only) | P1.4 |
| D | **P1.8 source-freehire** | `plugins/sources/freehire.py`, `docs/sources/freehire.md` (copied API notes) | P1.5, P1.7 |
| D | **P1.9 source-greenhouse** | `plugins/sources/greenhouse.py`, `docs/sources/greenhouse.md` | P1.5, P1.7 |
| D | **P1.10 filter-keyword** | `plugins/filters/keyword.py` | P1.4 |
| D | **P1.11 storage-postgres** | `plugins/storage/postgres.py`, `plugins/storage/tables.py` (includes `sync_companies(entries) -> SyncReport`, following the rules in 6.1) | P1.6 |
| E | **P1.12 hatchet-tasks** | `core/hatchet.py`, `core/registry.py`, `tasks/find.py`, `tasks/setup.py` | group D |
| E | **P1.13 workflows** | `core/schedule.py` (pure catch-up and summary logic), `workflows/find.py`, `workflows/setup.py`, `workflows/catchup.py`, `apps/schedules.py` | P1.12 |
| E | **P1.14 worker** | `apps/worker.py` (Docker entrypoint), `scripts/hatchet_token.ps1` | P1.13 |
| F | **P1.15 nocodb-setup** | `scripts/nocodb_setup.py`: signs in with the admin from `.env`, creates the API token, connects the `app` database, builds views (New = matched and `status` new, newest first; Interested; Applied; All jobs; Companies) with the ported layout (`LAYOUT`/`HIDDEN`/`WIDTHS`), makes `url` a URL field and adds the **Open** button column placed directly after `url` in every job view (`LAYOUT` starts `url`, `open`), and exports CSV; also implements the `mise` `export` task (CSV export), replacing the v0.1 placeholder | P1.6 |
| F | **P1.16 open-jobs** | `apps/open_jobs.py` (the `mise run open` command): picks jobs from `jobs_view`, launches Chrome with them as tabs, stamps `opened_at` | P1.11 |
| F | **P1.17 e2e** | `tests/infra/test_e2e.py`: whole stack up, sources pointed at a fixture HTTP server container, `find` run, rows in NocoDB's view, `status` survives a second run and `down`/`up` | all |

Groups run in order. Modules inside a group run in parallel (disjoint files).

Required nocodb-setup tests (recorded NocoDB API): in every job view the Open button column comes immediately after `url` and is visible; its action opens `{url}` in a new tab; re-running the script keeps that order (idempotent).

Required open-jobs tests (offline; the Chrome launch is mocked, nothing opens): picks only matched, unopened, not closed jobs, newest first; `--limit`, `--status`, `--company`, `--reopen` and `--dry-run`; one launch call with all URLs as separate arguments; `opened_at` set only after a successful launch; a clear error when Chrome is not found; `CHROME_PATH` override.

Required companies-file tests:
- **P1.3 (offline):** valid lines; a minimal `{"name": ...}` line; whitespace and case in names; invalid JSON, unknown field, missing name and duplicate names each reported with the line number while the other lines still parse; an empty file; a trailing newline and blank lines.
- **P1.11 (`@pytest.mark.db`):** a new name is inserted; an existing freehire company is updated with only the fields the line sets; `active: false` switches it off and its jobs stay; a deleted line leaves the row alone; running the sync twice is idempotent; user-owned job columns are untouched.

Required source tests (all offline, recorded fixtures):
- **Both sources:** happy path, empty board or no results, 429 with `Retry-After`, malformed JSON raises `SourceError`, and `strip_tracking` on URLs.
- **freehire:** pagination end and the 10,000 cap, ignored params, Telegram dropped, location verification cases (the Stripe Bengaluru case), and Greenhouse-link dedup.
- **Greenhouse:** unknown token (404), HTML content unescaped to text, the posted-date fallback (`first_published`, else `updated_at` marked approximate), and no request per job (assert one HTTP call per board).

## 8. First run (what you do)

1. `mise run setup` (uv venv and dependencies on the host, for tests).
2. Copy `.env.example` to `.env` and set every value marked `change-me`, plus the two admin emails. Compose refuses to start while any required one is empty. Required: `POSTGRES_PASSWORD`, `APP_DB_PASSWORD`, `HATCHET_DB_PASSWORD`, `NOCODB_DB_PASSWORD`, `HATCHET_ADMIN_EMAIL`, `HATCHET_ADMIN_PASSWORD`, `NOCODB_ADMIN_EMAIL`, `NOCODB_ADMIN_PASSWORD`, `NOCODB_JWT_SECRET`. Passwords go inside connection URLs, so use letters and digits only. Leave `HATCHET_CLIENT_TOKEN` empty (step 4 fills it).
3. `mise run up`.
4. `mise run hatchet-token`. It writes `HATCHET_CLIENT_TOKEN` into `.env` and restarts `agent`.
5. `mise run nocodb-setup`.
6. Open `http://localhost:8090` for jobs and `http://localhost:8888` for runs.

After that, the routine is: `mise run up`, then browse NocoDB (or `mise run open`) and apply by hand. `mise run backup` now and then.

## 9. v0.1 open questions

1. **Supabase:** decided: plain Postgres. Moving later stays a dump and a restore (section 3).
2. **Seed companies:** decided: hand-picked companies go in `config/companies.jsonl` (section 6.1). Do you have a list to put in it on day one?
3. **Old data:** import your `freehire-nocodb` statuses and notes once (from its CSV export), or start fresh?
4. **Search profile:** keep the old one (intern, junior, mid; software, AI/ML, data science; UK, Netherlands, Paris, UAE, India; visa required except India), or change it?
5. **Schedule:** daily at 07:00 UK time OK?
6. **Dependencies:** approved 2026-12-21, pinned exactly in `pyproject.toml` and locked in `uv.lock`. Changes from the list first proposed: added `pyyaml`, `tzdata` and `types-pyyaml`; `pydantic-settings` is not direct (it comes in through hatchet-sdk). Waiting for your final look at the locked versions before `uv sync --locked`.

## 10. Roadmap

Moved to [`ROADMAP.md`](ROADMAP.md).
