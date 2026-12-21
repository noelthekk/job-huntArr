# job-agent: Build Plan

> **Phase 1 (v0.1, a job link aggregator) is in `PHASE1.md` and overrides this file** (freehire + Greenhouse, everything in Docker, no LLM or browser). Browser automation (auto-apply, LinkedIn) is not planned for now (see `ROADMAP.md`). The stages below are a draft for that later work. They get re-planned, with the stack trims decided, before Phase 2 starts.

Read `ARCHITECTURE.md` first. This file gives every module its owned files, dependencies, interface, acceptance criteria and tests, and sets the stage order. `PROGRESS.md` tracks status.

Conventions for every module:

- Owned files are the only files an implementer may edit. Shared files (`pyproject.toml`, `compose.yaml`, `config/settings.yaml`, `core/interfaces.py`, `core/models.py`) change only through the orchestrator.
- **Dependencies:** an implementer that needs a new package reports it. The orchestrator adds it to `pyproject.toml` after the user confirms, then runs `uv lock`. Parallel implementers therefore never collide on `pyproject.toml`.
- Async everywhere that does IO. Models are pydantic v2, and Hatchet task inputs and outputs are pydantic models (`input_validator=`).
- Hatchet terms: a **workflow** here is an orchestrator durable task in `workflows/`, and a **task** is a unit of IO in `tasks/`. See "Hatchet mapping" in `ARCHITECTURE.md`. Pin `hatchet-sdk` to an exact version: a recent release was yanked for a cancellation bug.
- **Tests come first.** For every module the tester subagent writes the tests from the brief before any code exists, and they must fail for the right reason (missing module or `NotImplementedError`, not a syntax error). Then the coder makes them pass without editing them. See section 4.
- Tests live under `tests/<area>/test_<module>.py`, fixtures under `tests/fixtures/<area>/`. The tester owns `tests/`; the coder owns `src/` and config. Neither edits the other's files.
- Test markers: unmarked tests are fast and offline and run on every change. `@pytest.mark.db` needs Postgres. `@pytest.mark.infra` needs Docker Compose services. The default `uv run pytest` runs unmarked tests only.
- Done means `uv run pytest <module tests>` (with `--cov` at 85% or more line coverage for the module's files), `uv run ruff check`, `uv run ruff format --check` and `uv run mypy src/job_agent/<module>` all pass, the full fast suite still passes, and the reviewer verdict is pass.

---

## 0. Architecture diagrams

### 0.1 Runtime: what runs where

Solid arrows are calls, dotted arrows are local-only data paths. Everything in Docker publishes its ports on 127.0.0.1.

```mermaid
flowchart LR
  subgraph Internet["Internet"]
    ATS["Career pages<br/>Greenhouse, Lever, Ashby, Workday, other"]
    LI["LinkedIn"]
    OR["OpenRouter"]
  end

  subgraph Host["Windows host, outside Docker"]
    CHR["Chromium<br/>dedicated profile<br/>CDP 127.0.0.1:9222"]
    EXT["Control extension"]
    BWK["Browser worker<br/>label browser=true, 1 slot"]
    LLAMA["llama-server :8081<br/>3 to 4B GGUF"]
  end

  subgraph Docker["Docker Compose"]
    subgraph Core["profile: core"]
      API["Trigger API<br/>FastAPI"]
      HAT["Hatchet lite<br/>engine, gRPC 7077, dashboard"]
      CW["Core worker<br/>setup, find, research, learning"]
      LIT["LiteLLM proxy<br/>Presidio guardrail"]
      PRE["Presidio<br/>analyzer + anonymizer"]
      PG[("Postgres<br/>app, hatchet, nocodb,<br/>litellm, mlflow")]
      SDB[("Postgres: secrets database<br/>same instance, own role,<br/>logins + personal details")]
    end
    subgraph UI["profile: ui"]
      NOCO["NocoDB dashboard"]
      LGTM["otel-lgtm<br/>collector with redaction, Grafana"]
    end
    subgraph Learn["profile: learning"]
      MLF["MLflow<br/>prompts, skills, GEPA runs"]
    end
  end

  NOCO -- "buttons" --> API
  EXT -- "pause, resume, take over, cancel" --> API
  API -- "start runs, push events, cancel" --> HAT
  API -- "run_controls" --> PG
  HAT <-- "gRPC" --> CW
  HAT <-- "gRPC" --> BWK
  HAT --> PG
  NOCO --> PG
  CW -- "list jobs, descriptions" --> ATS
  CW -- "Repository" --> PG
  BWK -- "Repository" --> PG
  BWK -- "Playwright over CDP" --> CHR
  CHR -- "apply forms" --> ATS
  CHR -- "read only" --> LI
  EXT -.- CHR
  BWK -- "secrets_rw only" --> SDB
  PG -.- SDB
  CW -- "core/llm" --> LIT
  BWK -- "core/llm" --> LIT
  LIT --> OR
  LIT --> LLAMA
  LIT --> PRE
  CW -- "core/redact" --> PRE
  BWK -- "core/redact" --> PRE
  LIT --> PG
  CW -- "OTLP" --> LGTM
  BWK -- "OTLP" --> LGTM
  API -- "OTLP" --> LGTM
  CW -- "learning" --> MLF
  MLF --> PG
```

### 0.2 Code layering

Arrows point to what a layer may import. Nothing imports upward.

```mermaid
flowchart TD
  APPS["apps/<br/>api.py, worker.py, schedules.py"]
  WF["workflows/<br/>setup, find, fill, network, learning, catchup<br/>Hatchet durable tasks: orchestration only"]
  TASKS["tasks/<br/>Hatchet tasks that do IO"]
  SVC["services/<br/>browser, credentials, task_runner,<br/>extract, writer, secrets_store"]
  PLUG["plugins/<br/>sources, filters, skills, notifiers, storage, credentials"]
  LEARN["learning/<br/>gepa_runner, skill_proposer"]
  CORE["core/<br/>models, interfaces, registry, config, llm, prompts,<br/>log, redact, pacing, control, hatchet"]

  APPS --> WF
  APPS --> TASKS
  APPS --> CORE
  WF --> CORE
  TASKS --> SVC
  TASKS --> CORE
  TASKS -- "via registry only" --> PLUG
  TASKS --> LEARN
  SVC --> CORE
  PLUG --> CORE
  LEARN --> CORE
```

`workflows/` may import only `core/` (models, `core/hatchet`, `core/control`) and the task stubs it spawns. The import-scan test enforces this.

### 0.3 Fill run: controls on Hatchet

```mermaid
sequenceDiagram
  actor You
  participant UI as NocoDB or extension
  participant A as Trigger API
  participant H as Hatchet
  participant F as fill_job durable task
  participant T as Browser worker tasks
  participant DB as Postgres app

  You->>UI: Mark job Apply
  UI->>A: POST /jobs/{id}/fill
  A->>H: Start fill_job
  H->>F: Run
  F->>T: open page, login, extract fields
  loop Each field
    F->>T: read_control
    T->>DB: latest_control(run_id)
    alt Paused or taken over
      F->>H: Wait for fill.control resume
      You->>UI: Resume
      UI->>A: POST /runs/{id}/control/resume
      A->>DB: write_control
      A->>H: Push fill.control
      H->>F: Wake
      F->>T: snapshot_values, lock fields you changed
    end
    F->>T: fill_field through task_runner
  end
  F->>DB: Status ready_for_review
  F->>H: Wait for fill.done or review timeout
  You->>You: Review and click Submit yourself
  You->>UI: Mark submitted
  UI->>A: POST /runs/{id}/control/submitted
  A->>DB: write_control
  A->>H: Push fill.done
  H->>F: Wake, record human diff, finish
  Note over A,T: Cancel at any time: the API calls runs.aio_cancel and the running task stops mid-step
```

---

## 1. Shared contracts

### 1.1 `core/models.py` (domain models)

```python
class AtsType(StrEnum): GREENHOUSE, LEVER, ASHBY, WORKDAY, UNKNOWN, MANUAL
class TermType(StrEnum): INCLUDE, EXCLUDE
class JobStatus(StrEnum): NEW, FILTERED_OUT, SHORTLISTED, APPLY, FILLING, READY_FOR_REVIEW, SUBMITTED, SKIPPED, CLOSED
class RunPath(StrEnum): SKILL, AGENT, HUMAN
class SkillStatus(StrEnum): PROPOSED, APPROVED, REJECTED, RETIRED
class LoginResult(StrEnum): SUCCESS, FAILURE, NO_CREDENTIALS, NEEDS_HUMAN  # e.g. 2FA or captcha

class Company(BaseModel):  id: int | None; name: str; careers_url: str | None; ats_type: AtsType
                           ats_slug: str | None; workday_tenant: str | None; workday_site: str | None
                           active: bool = True; needs_manual: bool = False
class SourceMatch(BaseModel):  ats_type: AtsType; careers_url: str; ats_slug: str | None
                               workday_tenant: str | None; workday_site: str | None; confidence: float
class RawJob(BaseModel):   source: str; source_job_id: str; title: str; url: str
                           location: str | None; remote: bool | None; department: str | None
                           posted_at: datetime | None; posted_at_approx: bool = False
                           description: str | None; raw: dict[str, Any]
class Job(RawJob):         id: int | None; company_id: int; status: JobStatus; first_seen_at: datetime
                           last_seen_at: datetime; description_hash: str | None; filter_reasons: list[str]
class SearchTerm(BaseModel): id: int | None; term: str; type: TermType; active: bool = True
class FilterDecision(BaseModel): keep: bool; reasons: list[str]
class Application(BaseModel): id, job_id, status: JobStatus, run_id, started_at, ready_at, submitted_at, notes
class ControlKind(StrEnum): PAUSE, RESUME, TAKE_OVER, SKIP_FIELD, CANCEL, SUBMITTED, SKIPPED
class RunControl(BaseModel): run_id: str; control: ControlKind; field: str | None; at: datetime
class Contact(BaseModel):  id, company_id, linkedin_url, name_ref, headline, role_kind (peer/recruiter),
                           research_summary, draft_connection_note, draft_followup, status, drafted_at
class Skill(BaseModel):    id, name, task, site_pattern, version: str, status: SkillStatus,
                           code_path: str, source_run_id: str | None, created_at, approved_at
class TaskRun(BaseModel):  run_id, task, site, path: RunPath, skill_version, success, duration_ms,
                           tokens, error, actions: list[dict], artifacts: list[str], human_diff: dict | None
class Notification(BaseModel): kind: str; title: str; body: str; link: str | None
class PageTask(BaseModel): task: str; site: str; target_id: str  # CDP target id of the tab
                           inputs: dict[str, str]  # values are placeholders, never real PII
                           run_id: str | None  # Hatchet run id of the calling workflow
class TaskOutcome(BaseModel): success: bool; path: RunPath; run_id: str; skill_version: str | None
                              data: dict[str, Any]; error: str | None; proposed_skill_id: int | None
```

`Contact.name_ref` holds a display name for the dashboard. Whether contact names count as PII for rule 5 is open question Q9.

### 1.2 `core/interfaces.py` (Protocols)

```python
@runtime_checkable
class JobSource(Protocol):
    """Lists jobs for one company from one kind of career site."""
    name: str

    def supports(self, company: Company) -> bool:
        """True if this source can list jobs for the company (by ats_type, or as a fallback)."""

    async def probe(self, company_name: str, slug_candidates: Sequence[str]) -> SourceMatch | None:
        """Cheap detection used by setup. Returns a match if a candidate slug or URL pattern responds
        with a valid board. Must not call an LLM. Returns None when nothing matches."""

    async def list_jobs(self, company: Company) -> list[RawJob]:
        """All currently open jobs. Description may be None. Raises SourceError on transport or
        parse failure (retried by Hatchet); returns [] for a valid empty board."""

    async def fetch_description(self, company: Company, job: RawJob) -> str | None:
        """Full description as plain text or minimal HTML for one job. Called only for new jobs."""


@runtime_checkable
class Filter(Protocol):
    """Pure, synchronous decision on whether a job is worth keeping."""
    name: str

    def evaluate(self, job: RawJob, terms: Sequence[SearchTerm]) -> FilterDecision:
        """No IO. Same input always gives the same decision. Reasons explain every exclusion."""


@runtime_checkable
class Notifier(Protocol):
    """Tells the user something happened (new jobs, ready for review, needs human)."""
    name: str

    async def notify(self, event: Notification) -> None:
        """Best effort. Must not raise on delivery failure; logs it instead. Event text is redacted."""


@runtime_checkable
class Credentials(Protocol):
    """Logs in to a site without exposing any secret to the caller."""

    async def has_credentials(self, site: str) -> bool:
        """True if the vault holds an entry for the site. Reveals nothing else."""

    async def login(self, target_id: str, site: str) -> LoginResult:
        """Performs the login in the given browser tab. Returns only a LoginResult. Never returns,
        logs or traces a username, password or token."""


@runtime_checkable
class Repository(Protocol):
    """All persistence for the app database. One implementation (Postgres)."""

    # companies
    async def upsert_company(self, company: Company) -> Company: ...
    async def get_company(self, company_id: int) -> Company | None: ...
    async def list_companies(self, active_only: bool = True) -> list[Company]: ...
    # search terms
    async def list_search_terms(self, active_only: bool = True) -> list[SearchTerm]: ...
    # jobs
    async def known_source_ids(self, company_id: int, source: str) -> set[str]:
        """Ids already stored, so find only fetches descriptions for new jobs."""
    async def save_jobs(self, company_id: int, jobs: Sequence[Job]) -> list[int]:
        """Insert new jobs, update last_seen_at on existing ones. Idempotent on
        (company_id, source, source_job_id). Returns ids of rows that were inserted."""
    async def mark_unseen_closed(self, company_id: int, source: str, seen_ids: set[str]) -> int: ...
    async def get_job(self, job_id: int) -> Job | None: ...
    async def set_job_status(self, job_id: int, status: JobStatus) -> None: ...
    # applications
    async def upsert_application(self, app: Application) -> Application: ...
    # contacts
    async def save_contact(self, contact: Contact) -> Contact: ...
    async def count_contacts_drafted_since(self, since: datetime) -> int: ...
    # skills
    async def get_approved_skill(self, task: str, site: str) -> Skill | None: ...
    async def propose_skill(self, skill: Skill) -> Skill: ...
    # task runs (caller passes already-redacted data; repository re-checks with redact.assert_clean)
    async def record_task_run(self, run: TaskRun) -> None: ...
    async def list_task_runs(self, task: str, since: datetime) -> list[TaskRun]: ...
    # run controls and run bookkeeping (Hatchet has no signals or cron catch-up)
    async def write_control(self, control: RunControl) -> None: ...
    async def latest_control(self, run_id: str) -> RunControl | None: ...
    async def record_workflow_run(self, workflow: str, run_id: str, ok: bool, at: datetime) -> None: ...
    async def last_successful_run(self, workflow: str) -> datetime | None: ...


@runtime_checkable
class Skill(Protocol):
    """Reusable, reviewed code that performs one page task on one kind of site."""
    name: str
    task: str
    version: str

    def matches(self, task: str, site: str) -> bool: ...

    async def run(self, ctx: "SkillContext") -> TaskOutcome:
        """Act on ctx.page. Call `await ctx.checkpoint()` before each step (controls, cancellation).
        Type values only through ctx.type_value(selector, placeholder), which substitutes real
        values from the `secrets` database outside any LLM-visible path."""


@runtime_checkable
class TaskRunner(Protocol):
    """The single entry point for every page task (rule 3)."""

    async def run(self, task: PageTask) -> TaskOutcome:
        """1. Approved skill for (task, site)? Run it.
        2. Else, or if the skill fails, run the LLM browser agent.
        3. If the agent succeeds, record its trace and propose a skill (status PROPOSED).
        Always records one TaskRun with redacted actions. Never runs PROPOSED code."""
```

`SkillContext` (in `services/task_runner.py`): `page` (Playwright Page), `inputs` (placeholders), `checkpoint()`, `type_value()`, `log` (bound redacting logger).

### 1.3 `core/registry.py`

```python
def register(kind: PluginKind, name: str) -> Callable[[type[T]], type[T]]: ...
def get(kind: PluginKind, name: str, **deps) -> object: ...
def enabled(kind: PluginKind, settings: Settings) -> list[object]: ...
```

Plugins register with a decorator and are discovered from `plugins.*` entry modules listed in `settings.yaml`. Tasks ask the registry for plugins. Workflows never do.

### 1.4 `config/settings.yaml` shape

```yaml
plugins: {sources: [greenhouse_lever_ashby, workday, strata_fallback], filters: [keyword], notifiers: [log], storage: postgres}
models:   {extract: local-small, writer: openrouter/<model>, agent: openrouter/<model>, skill_gen: openrouter/<model>}
find:     {schedule_cron: "0 7 * * *", catchup_window_hours: 24, max_parallel_companies: 4}
fill:     {step_timeout_s: 60, review_timeout_days: 7}
network:  {daily_cap: <n>, min_delay_s: <n>, max_delay_s: <n>, active_hours: "09:00-18:00"}
learning: {schedule_cron: "0 3 * * 0", min_examples: 20}
retention: {artifacts_days: 30}
```

Model names map to LiteLLM model aliases in `config/litellm.yaml`, not to provider names.

---

## 2. Modules

Format: **owned files** / depends on / interface / acceptance / tests.

### Stage 1: skeleton

**S1.1 repo-tooling**
- Owns: `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`, `.env.example`, `ruff.toml` (or in pyproject), `mypy.ini`, `tests/conftest.py`, `src/job_agent/__init__.py` and empty package `__init__.py` files.
- Acceptance: `uv sync` works. `uv run pytest` runs (zero tests OK). ruff and mypy (strict on `core/`) are configured. `.env` is git-ignored. `.env.example` lists every variable with no values.
- Tests: a smoke test that imports `job_agent`.

**S1.2 compose-core** (parallel with S1.3, S1.4)
- Owns: `compose.yaml`, `docker/postgres/init/01-databases.sql`, `scripts/backup.ps1`, `scripts/restore.ps1`.
- Persistence: every stateful service gets the named volume from the Persistence table in `ARCHITECTURE.md`. No anonymous volumes. Services use `restart: unless-stopped`. Later stages add their own volumes to the same table and the same backup script. `backup.ps1` also copies `.env` into the backup folder, because a restore needs its database passwords and tokens.
- Acceptance: the `core` profile starts Postgres (creates the 6 databases and their roles, including `secrets` owned by `secrets_rw` with `CONNECT` revoked from everyone else) and `hatchet-lite` in Postgres-only mode (database `hatchet`, Postgres message queue, so no RabbitMQ; the exact env var name differs between Hatchet docs pages, so check the current configuration reference). Dashboard and gRPC (7077) are published on 127.0.0.1. `scripts/hatchet_token.ps1` creates the client token and prints the `.env` line. Every port is published as `127.0.0.1:<port>`. Health checks are present. Placeholder services for LiteLLM and Presidio are added in Stage 2, NocoDB and otel-lgtm in Stage 5, MLflow in Stage 8.
- Tests: `tests/infra/test_compose.py` (offline) parses the YAML and asserts every `ports:` entry starts with `127.0.0.1:`, there are no inline secrets, the profiles are correct, every stateful service mounts its named volume at the right path, and no script contains `down -v`. `tests/infra/test_persistence.py` (`@pytest.mark.infra`) writes a marker row to each database, runs `docker compose restart`, then `down` and `up` without `-v`, and asserts the markers survive. It also runs a backup and restore drill into a scratch Compose project.

**S1.3 core-config**
- Owns: `core/config.py`, `config/settings.yaml`.
- Interface: `Settings` (pydantic-settings) loaded from YAML plus env. `get_settings()` is cached. Secrets come from env only.
- Acceptance: unknown keys fail validation. Secrets are `SecretStr` and never appear in `repr`.
- Tests: valid load, missing env, invalid caps, secret masking.

**S1.4 core-models**
- Owns: `core/models.py`. Implements 1.1 exactly.
- Tests: round-trip through JSON, enum values, `Job` built from `RawJob`.

**S1.5 core-interfaces** (after S1.4)
- Owns: `core/interfaces.py`, `core/errors.py` (`SourceError`, `RetryableError`, `PermanentError`).
- Implements 1.2 exactly.
- Tests: minimal fake classes satisfy `isinstance(x, Protocol)`. mypy checks the fakes structurally.

**S1.6 core-registry** (after S1.3, S1.5)
- Owns: `core/registry.py`.
- Tests: register and get, unknown name error, duplicate name error, enabled-from-settings order, the import guard (a test that fails if any `workflows/` module imports `plugins` or `services`, using AST scan).

**S1.7 migrations** (after S1.4)
- Owns: `alembic.ini`, `migrations/`.
- Acceptance: one initial revision creates all 9 tables (the 7 from the brief plus `run_controls` and `workflow_runs`), indexes, `UNIQUE(company_id, source, source_job_id)` on jobs, and `jobs_view` with `days_since_posted = current_date - COALESCE(posted_at, first_seen_at)::date` (Q11). Downgrade drops everything.
- Tests: run upgrade/downgrade against a disposable Postgres (testcontainers, or the compose Postgres if Q14 says so). Marked `@pytest.mark.db`.

### Stage 2: core services

**S2.1 core-redact** (parallel with S2.3, S2.4)
- Owns: `core/redact.py`, `config/presidio/recognizers.yaml`, `tests/redaction/` (the suite).
- Interface: `redact_text(s) -> str`, `redact_obj(obj) -> obj` (deep, for dicts and lists), `redact_html(html) -> str` (text nodes and attribute values like `value=`), `redact_image(path) -> path` (Presidio image redactor, or blank the region; Q13), `assert_clean(obj)` (raises if a known secrets-file value or a high-confidence entity remains). It calls the Presidio containers over HTTP. A local regex fallback runs when Presidio is down: fail closed, meaning it over-redacts rather than passes text through.
- Acceptance: catches email, phone (UK and international), postal address and UK postcode (custom recognizer), every value from the `secrets` database, including usernames and passwords (deny-list recognizer), URLs with tokens, and password-like fields in HTML. Placeholders like `{{EMAIL}}` pass through untouched.
- Tests: the redaction suite is a table of 50+ cases plus HTML and JSON samples, with Presidio responses recorded as fixtures. It includes the fail-closed path.

**S2.2 core-log** (after S2.1)
- Owns: `core/log.py`.
- Interface: `setup_telemetry(service_name)`, `get_logger(name)` (structured, every record passes `redact_obj`), `tracer`, `meter`. OTLP exporter to the collector. Includes a helper that turns on the Hatchet SDK's OpenTelemetry instrumentation (confirm the current instrumentor name in the SDK docs).
- Tests: in-memory exporter. A record with PII is exported redacted. A span attribute with PII is redacted. A collector outage does not raise.

**S2.3 core-pacing**
- Owns: `core/pacing.py`.
- Interface: `Pacer(cap_per_day, min_delay, max_delay, active_hours, clock, store)` with `async acquire(key) -> None` (raises `CapReached`). Jittered delay. State lives in Postgres through a small table or the Repository (Q15), so the cap survives restarts.
- Tests: fake clock. Cap reached, jitter bounds, active hours, restart keeps the count.

**S2.4 litellm-config**
- Owns: `config/litellm.yaml`, LiteLLM and Presidio services in `compose.yaml` (orchestrator merges).
- Acceptance: aliases `local-small` (llama-server through `host.docker.internal:8081`) and cloud aliases on OpenRouter. The Presidio guardrail runs `pre_call` on every alias and uses the shared recognizer config. Spend logs go to the `litellm` database. A master key comes from env.
- Tests: YAML schema check, every alias has the guardrail, no keys inline.

**S2.6 core-http** (parallel with S2.1)
- Owns: `core/http.py`. One shared async HTTP helper for every source: retries on transport errors and 5xx with backoff, honours `429` + `Retry-After`, slows down when `X-RateLimit-Remaining` is low, never retries a non-GET write, sets a generic User-Agent, and has `strip_tracking(url)` (drops `utm_*` parameters). Adapted from `freehire_get` and `to_row` in `freehire-nocodb/ingest.py` (see section 2b).
- Tests: respx. Retry then success, `Retry-After` honoured (fake sleep), gives up after N tries with `SourceError`, POST not retried, `utm_*` stripped while other query parameters stay.

**S2.5 core-llm** (after S1.3, S2.2, S2.4)
- Owns: `core/llm.py`, `core/prompts.py`, `config/prompts/`.
- Interface: `complete(alias, messages, *, response_model=None, temperature, max_tokens, metadata) -> LLMResult` (text or parsed pydantic, tokens, cost, latency). It uses the OpenAI-compatible client pointed only at the LiteLLM base URL. `prompts.get(name, version="live")` returns a prompt from `config/prompts/` now and from the MLflow registry once Stage 8 lands, through the same interface.
- Acceptance: rejects any message containing a profile value (via `assert_clean`). Retries with structured-output repair. Emits a span with tokens and no prompt text unless `trace_prompts` is on (then redacted).
- Tests: fake LiteLLM server (respx). Structured parse, repair retry, PII rejection, timeout.

### Stage 3: sources and data (all five in parallel)

**S3.1 source-strata**
- Owns: `plugins/sources/strata.py`, fixtures.
- Wraps strata-harvest for Greenhouse, Lever and Ashby, plus an `UNKNOWN` fallback using its LLM extractor routed through LiteLLM. If strata-harvest cannot take a custom OpenAI base URL, the fallback calls `core/llm` itself on the page HTML instead.
- Check first (unconfirmed): whether `harvest()` returns full descriptions, the posted-date fields per ATS (Greenhouse `first_published` may only be on the single-job endpoint, with `updated_at` on the list), and pagination.
- Acceptance: `probe` tries slug endpoints with no LLM. Maps posted dates with `posted_at_approx=True` when the date is from `updated_at`.
- Tests: recorded JSON per ATS, empty board, 404 slug, malformed JSON raises `SourceError`.

**S3.2 source-workday**
- Owns: `plugins/sources/workday.py`, fixtures.
- Uses POST `/wday/cxs/{tenant}/{site}/jobs` with paging, and the job detail endpoint for descriptions. Parses "Posted 3 Days Ago" into an approximate `posted_at`. `probe` tries `{tenant}.wd{1..5}.myworkdayjobs.com` patterns.
- Tests: recorded pages, pagination end, "Posted 30+ Days Ago", rate-limit (429) raises a retryable error.

**S3.3 filter-keyword**
- Owns: `plugins/filters/keyword.py`.
- Include terms match title (and description when present). Exclude terms veto. Case and word-boundary aware. Seniority terms are just exclude terms in the table.
- Tests: table-driven, including overlaps, punctuation, and no include terms (keep all).

**S3.4 storage-postgres**
- Owns: `plugins/storage/postgres.py`, `plugins/storage/tables.py` (SQLAlchemy Core tables matching the migration).
- Implements `Repository` with SQLAlchemy 2 async and asyncpg.
- Contract carried over from `freehire-nocodb`: an update never touches user-owned columns (`status`, `notes`, `applied`, anything set in NocoDB). Only source fields and `last_seen_at` change on re-ingest.
- Tests: `@pytest.mark.db`. Idempotent `save_jobs`, user-owned columns survive re-ingest, `known_source_ids`, `mark_unseen_closed`, a `record_task_run` that rejects unredacted data, and the view.

**S3.5 source-freehire**
- Owns: `plugins/sources/freehire.py`, `tests/fixtures/freehire/`.
- A `JobSource` over the freehire API, and also the **company discovery** feed for `setup`: companies seen in freehire results that are not yet in `companies` are proposed for setup. Search profiles (places, categories, seniority, visa, days) come from `config/settings.yaml` (`sources.freehire`).
- Ported from `freehire-nocodb/ingest.py` (section 2b): pagination with the 10,000 offset cap, `meta.ignored_params` warning, Telegram exclusion, optional aggregator exclusion from live `/jobs/facets`, `verify_location` with country aliases, enrichment mapping (seniority, visa, salary, work mode), and full descriptions from `/agent/jobs/search?description_format=markdown`. Personal, non-commercial use only (freehire's terms).
- Tests: recorded responses. Pagination stop, ignored-params warning, Telegram rows dropped, location verification table (the Stripe Bengaluru case), missing `enrichment` fields, dedup with the same job found through a company's own ATS (Q10).

### Stage 4: setup and find

**S4.0 hatchet-client** (first in Stage 4)
- Owns: `core/hatchet.py`. One shared `Hatchet` client built from settings, the worker label constants (`browser=true`), the event names (`fill.control`, `fill.done`), and a `run_task(fn, ctx)` adapter so task bodies are plain async functions that tests call without Hatchet.
- Tests: client config from env, no token in `repr`, adapter passes input and context through.

**S4.1 tasks-setup-find** (after S4.0)
- Owns: `tasks/setup.py`, `tasks/find.py`.
- Tasks: `probe_company`, `search_careers_url` (web search plus `core/llm` extract; which search provider is Q5), `list_jobs`, `fetch_descriptions` (new only, bounded concurrency), `filter_jobs`, `save_jobs`, `notify`. Each declares `retries`, `backoff_factor` and `execution_timeout`. `SourceError` is retried and `PermanentError` is not (Hatchet's non-retryable exception).
- Tests: call the plain task functions with fake plugins from the registry and a fake context. No Hatchet needed.

**S4.2 workflows-setup-find** (after S4.1)
- Owns: `workflows/setup.py`, `workflows/find.py`.
- `find` is a durable task that lists active companies and fans out one `find_company` child per company with `aio_run_many`. The child carries a `ConcurrencyExpression` with `max_runs=max_parallel_companies`. A child failure is collected, not raised, and the parent writes a summary and calls `record_workflow_run`. Dedup runs within company and source; cross-source dedup is Q10.
- Tests: the orchestration logic (which children to start, how results merge, partial failure) is a pure function tested directly. One `@pytest.mark.infra` test runs `find` end to end against `hatchet-lite` with fixture sources.

**S4.3 worker** and **S4.4 api** (parallel, after S4.2)
- Worker owns `apps/worker.py`: `python -m job_agent.apps.worker --role core|browser`. The core worker registers setup, find, network research and learning. The browser worker registers browser tasks only, sets the label `browser=true` and runs with `slots=1`. Both turn on OTel.
- API owns `apps/api.py`: `POST /companies/{id}/setup`, `POST /find/run`, `POST /jobs/{id}/fill`, `POST /runs/{run_id}/control/{name}` (writes `run_controls` then pushes `fill.control`; `cancel` calls `hatchet.runs.aio_cancel`), `POST /companies/{id}/network`, `GET /health`. It binds 127.0.0.1. Auth is a shared token header from env (NocoDB and the extension send it).
- Tests: FastAPI TestClient with a fake Hatchet client. The control endpoint writes the row before pushing the event.

**S4.5 schedule** (after S4.3)
- Owns: `apps/schedules.py` (idempotent create or update of the `find-daily` and `learning-weekly` crons) and `workflows/catchup.py`: a durable task run on worker start and hourly. It starts `find` when the last successful run is overdue and still inside `catchup_window_hours`.
- Tests: the catch-up decision as a pure function of (now, last success, cron, window): on time, missed by 3 hours, missed by 30 hours (no run, notify instead), first run ever.

### Stage 5: UI and observability (parallel)

**S5.1 nocodb**: owns the NocoDB service in compose and `scripts/nocodb_setup.py`, which uses the NocoDB API to connect the `app` database, create views (New, Shortlist, Apply, Ready for review, Contacts) and button columns that call the API. Reuses the layout approach from `freehire-nocodb` (`LAYOUT`, `HIDDEN`, `WIDTHS` applied through the meta API, read-only requests retried, writes not) and the CSV export per view. NocoDB image pinned by tag and digest. Tests: the script against a recorded NocoDB API (respx).

**S5.2 otel-stack**: owns `config/otel/collector.yaml` and the otel-lgtm service. A redaction processor (allow-listed attribute keys, blocked value patterns) and a transform processor (drop `http.request.header.*`, mask query strings). Tests: config lint, plus a golden test that sends a sample through the collector in a container, marked `@pytest.mark.infra`.

**S5.3 dashboards**: owns `config/grafana/dashboards/*.json`: find runs, jobs per day, fill success by path (skill/agent/human), LLM tokens and cost, errors. Tests: JSON schema validity.

### Stage 6: browser and fill

**S6.1 secrets-store** (before S6.3; parallel with S6.2, S6.4)
- Owns `services/secrets_store.py`, `apps/secrets_cli.py` (the `job-agent secrets ...` commands), `migrations/secrets/` (its own Alembic environment: `profile_values`, `logins`, `history` plus the history trigger), and `docs/setup/secrets.md`.
- Interface: `SecretsStore.open(dsn)`, `resolve(placeholder) -> str`, `login_for(site) -> LoginEntry | None` (credentials service only; `LoginEntry` holds `SecretStr` values), `known_values() -> frozenset[str]` (for redact), `sites() -> list[str]`, `set_login`, `remove_login`, `set_profile`, `restore(row_key)`. CLI: `add-login`, `set-profile`, `list`, `remove-login`, `restore`. Design as in "Credentials and personal details" in `ARCHITECTURE.md`.
- Tests (offline): `repr`, exceptions and logs never contain a value; `list` shows no values; import guard (only `services/credentials.py`, `services/task_runner.py` and `core/redact.py` may import the store).
- Tests (`@pytest.mark.db`): update and delete write `history`, and `restore` brings a value back; the `app_rw` and NocoDB roles cannot connect to `secrets`; data survives a container `down`/`up` (`@pytest.mark.infra`).

**S6.2 browser**
- Owns `services/browser.py`. Connects with `connect_over_cdp("http://127.0.0.1:9222")`, opens a tab or finds one by target id, takes redacted snapshots (DOM, screenshot), and reconnects in each task, so no Playwright handle crosses a Hatchet task boundary.
- Tests: Playwright against local fixture HTML served by a test server, with a launched headless Chromium in tests, not CDP to the real profile.

**S6.3 credentials**
- Owns `services/credentials.py`. Implements `Credentials` on top of `SecretsStore.login_for`.
- Site matching: the login tab's host (and Workday tenant path) maps to a `logins` key. Exact host first, then registered domain.
- Login: find the fields without an LLM (autocomplete attributes, input types, or an approved per-site skill), type with Playwright, submit, then detect success from the page. Returns `NO_CREDENTIALS` if the file has no entry and `NEEDS_HUMAN` for 2FA, a captcha or an unrecognised form. No DOM snapshot or screenshot is taken between typing and submit.
- Tests: fixture login pages (success, failure, 2FA, no entry). **Canary test:** a fake `secrets` database with a unique password and username runs a full login with logging, OTel (in-memory exporter), `task_runs` recording and a DOM snapshot all on, then asserts the canary strings appear nowhere in any of them.
- Tests: fixture login page, success, failure and 2FA detection (`NEEDS_HUMAN`).

**S6.4 extract** (after Stage 2)
- Owns `services/extract.py`. Turns a redacted DOM into a form-field schema (label, type, required, options, current value present yes/no) using `core/llm` with `local-small`, falling back to cloud. Also screening-question classification.
- Tests: fake LLM, fixture forms from each ATS.

**S6.5 task-runner** (after S6.1 to S6.4)
- Owns `services/task_runner.py`, `plugins/skills/__init__.py` (loader for APPROVED skills only), `plugins/skills/base.py`.
- Implements `TaskRunner`. The agent loop is observe, decide action (LLM, placeholders only), act, checkpoint. It records a TaskRun every time. On agent success it calls `learning.skill_proposer` (stub until Stage 8: it writes the trace for later).
- Tests: skill path, agent path with a fake LLM, skill failure falls back to the agent, PROPOSED skill never loaded, checkpoint honours cancel.

**S6.6 fill** (after S6.5)
- Owns `tasks/fill.py`, `workflows/fill.py`, `core/control.py`.
- `core/control.py` holds the pure decision `next_action(latest_control, step) -> Continue | SkipField | WaitForResume`.
- `fill_job` durable task (runs on the browser worker through the label): open, login if needed, extract fields, then a `fill_field` task per field, each preceded by `read_control`. `pause` and `take_over` wait for a `fill.control` event with `control == 'resume'` for this run. `take_over` hands the page to the user until then. On resume, `snapshot_values` is compared with what the workflow last wrote; changed fields are marked user-owned and never written again. It stops before Submit, sets `READY_FOR_REVIEW`, notifies and waits for `fill.done` (`submitted` or `skipped`), or a `review_timeout_days` sleep, whichever comes first. On `submitted` it records the human diff (filled vs final values, redacted) to the TaskRun.
- Tests: `next_action` table for every control. The fill steps against fixture pages: resume does not overwrite, a cancelled `fill_field` stops mid-typing and saves a trace, Submit is never clicked. One `@pytest.mark.infra` test runs pause, resume and cancel through `hatchet-lite`.

**S6.7 extension** (parallel with S6.6, after S4.4)
- Owns `extension/` (Manifest V3): a toolbar popup and in-page bar showing workflow state with Pause, Resume, Take over, Skip field, Cancel. It calls the API with the token. Tests: unit tests for its API client (vitest, local devDependency), plus a manual checklist.

### Stage 7: network

**S7.1 writer**: owns `services/writer.py` and `config/prompts/writer_*.md`. Inputs are research notes and the user's style rules (rule 10). It drafts a connection note (LinkedIn length limit) and a follow-up. A post-check rejects em-dashes, decorative punctuation and a list of AI-tell phrases, then regenerates. Tests: fake LLM, the style checker table.

**S7.2 linkedin-skills**: owns `plugins/skills/linkedin/` (company page, open jobs, people search, profile read). These are hand-written skills that read only. A guard rejects any click whose target text matches Connect, Follow, Like, Send or Message. Tests: saved LinkedIn HTML fixtures (redacted), and the guard.

**S7.3 network**: owns `tasks/network.py`, `workflows/network.py`. Every page step goes through `task_runner` and `Pacer.acquire("linkedin")`. Research, then writer, then save the Contact with drafts. When the daily cap is reached the durable task sleeps until the next active window (`aio_sleep_for`) and continues. Tests: pure orchestration logic with a fake pacer and clock, cap handling, no send actions.

### Stage 8: learning

**S8.1 mlflow**: owns the MLflow service (`learning` profile, Postgres backend, local artifact dir) and `core/prompts.py` MLflow backend (the orchestrator approves this shared-file edit). Registers the existing prompts as version 1.

**S8.2 skill-proposer**: owns `learning/skill_proposer.py`. Agent trace to skill code (LLM `skill_gen`), static checks (AST allow-list: Playwright page calls and `ctx.*` only, no imports beyond an allow-list, no network or filesystem), saved as `PROPOSED` with MLflow version tracking. It is never executed until approved.

**S8.3 gepa-runner**: owns `learning/gepa_runner.py`, `learning/datasets.py`. Builds eval sets from redacted task_runs and human diffs. Prompt components (writer, extractor, form_answers) use `mlflow.genai.optimize_prompts` with the GEPA optimizer (MLflow 3.5 or later), so candidates land in the registry. skill_gen uses `gepa.optimize_anything` with an evaluator that replays fixtures. Winners are proposed and never promoted automatically.

**S8.4 learning workflow**: owns `tasks/learning.py`, `workflows/learning.py`, and an approval endpoint in the API (orchestrator merges). Weekly schedule. It skips components with fewer than `min_examples` examples.

---

## 2b. Reuse from freehire-nocodb

`new-project` stays a separate project: its own repo folder, Compose project name (`job-agent`), container names, volumes, ports (NocoDB on `127.0.0.1:8090`, so both can run at once) and `.env`. Nothing imports from `../freehire-nocodb`, and nothing in it is changed. Useful parts are **copied and adapted**, each with tests written first like any other module.

| From `freehire-nocodb` | Becomes | Module |
|---|---|---|
| `freehire_get` (transport retry, 5xx backoff, `429` + `Retry-After`, `X-RateLimit-Remaining` pause) | `core/http.py`, shared by every source | S2.6 |
| URL cleaning in `to_row` (strip `utm_source`) | `core/http.strip_tracking` | S2.6 |
| `fetch_place`, `aggregator_sources`, `is_telegram`, `verify_location` + `ALIASES`, `to_row` enrichment mapping | `plugins/sources/freehire.py` | S3.5 |
| `PLACES`, `GROUPS`, `BASE_FILTERS` (UK, Netherlands, Paris, UAE, India; software, AI/ML, data science; intern to mid; visa) | `sources.freehire` search profiles in `config/settings.yaml`, plus seed rows for `search_terms` | S1.3, S1.7 |
| Upsert that never overwrites `status`, `notes`, `applied` | `Repository.save_jobs` contract | S3.4 |
| NocoDB meta-API code: `apply_layout`, `LAYOUT`/`HIDDEN`/`WIDTHS`, retry only reads | `scripts/nocodb_setup.py` | S5.1 |
| `export_csv` | CSV export per NocoDB view | S5.1 |
| Pinned NocoDB image (tag + digest), pinned Python deps, Python 3.12 | Same habits: images pinned by digest, `uv.lock` | S1.1, S1.2 |
| `mise.toml` tasks (`setup`, `up`, `down`, `logs`, `backup`, `export`, `lint`) | `mise.toml` with the same task names plus `test`, `test-db`, `test-infra` | S1.1 |
| `freehire-dashboard.md` API notes and gotchas | `docs/sources/freehire.md`, read by the S3.5 brief | S3.5 |

Not carried over: one table per place and group (replaced by one `jobs` table plus NocoDB views), NocoDB's built-in SQLite (replaced by Postgres), the `0.0.0.0` port binding (rule 7), and the separate CLI script (replaced by Hatchet workflows and the API).

## 3. Stage order and parallelism

| Stage | Sequence (→) and parallel groups ([ ]) |
|---|---|
| 1 | S1.1 → [S1.2, S1.3, S1.4] → [S1.5, S1.7] → S1.6 |
| 2 | [S2.1, S2.3, S2.4, S2.6] → S2.2 → S2.5 |
| 3 | [S3.1, S3.2, S3.3, S3.4, S3.5] |
| 4 | S4.0 → S4.1 → S4.2 → [S4.3, S4.4] → S4.5 |
| 5 | [S5.1, S5.2, S5.3] |
| 6 | [S6.1, S6.2, S6.3, S6.4] → S6.5 → [S6.6, S6.7] |
| 7 | [S7.1, S7.2] → S7.3 |
| 8 | S8.1 → [S8.2, S8.3] → S8.4 |

Parallel implementers own disjoint files. The orchestrator merges shared files (compose, pyproject, settings) between groups.

## 4. Per-module loop

Test-first. Three subagent roles, defined in `.claude/agents/`:

| Agent | Writes | Never touches | Job |
|---|---|---|---|
| `tester` | `tests/`, `tests/fixtures/` | `src/`, config | Writes failing tests from the brief, then runs the full checks after the code exists |
| `coder` | the module's owned files under `src/`, `config/`, `migrations/`, etc. | `tests/` | Makes the tests pass |
| `reviewer` | nothing (read-only) | everything | Reviews **every** change a tester or coder makes: the tests after red (2a), and code plus tests after green (5) and after every fix round |

For each module:

1. **Brief.** The orchestrator writes `docs/briefs/<module>.md`: goal, owned files, interface, files to read first, hard rules that apply, acceptance criteria, required tests, and docs to check.
2. **Red.** A `tester` writes the tests and fixtures, runs them, and confirms every new test fails for the right reason. It reports the test list and the failing output (under 200 words).
2a. **Test review.** A fresh `reviewer` in tests-only mode checks the new tests against the brief and the contract before any code is written. Fixes go to a new `tester`, at most two rounds.
3. **Green.** A `coder` implements until the tests pass. It may not edit tests. If it believes a test is wrong, it stops and reports why, and the orchestrator decides (a fresh `tester` fixes the test, or the coder carries on).
4. **Verify.** A fresh `tester` runs the module tests with coverage, the full fast suite, ruff and mypy. It adds tests for failure paths the first round missed, and reports pass or the failures. New failing tests go back to step 3.
5. **Review.** A fresh `reviewer` gets the brief and the diff (code and tests). It returns pass, or a numbered list of required fixes, each tagged `code` or `test`.
6. **Fix.** `code` fixes go to a new `coder`, `test` fixes to a new `tester`, then back to step 4, and step 5 runs again on the fix diff. At most two fix rounds; after that, stop and ask the user.
7. **Commit.** One commit per module containing tests and code, then update `PROGRESS.md`.

Subagents start fresh each time and read from disk; the brief and the diff are their only context. Stop and report at the end of each stage.

## 5. Risks and design flags

1. **LinkedIn terms.** Automated access to LinkedIn, even read-only through your own logged-in browser, is against LinkedIn's User Agreement and can get the account restricted. Pacing lowers the risk but does not remove it. This needs your explicit decision (Q1) before Stage 7.
2. **strata-harvest is pre-alpha.** Its API may change and its Workday support was listed as planned. Pin the version, record fixtures, and keep it behind `JobSource`. If it lacks descriptions, S3.1 calls the ATS detail endpoints directly.
3. **Browser worker placement.** A containerised worker reaching host CDP on 127.0.0.1 is unreliable on Docker Desktop for Windows. The plan runs the browser worker on the host. Recent Chrome versions refuse remote debugging on the default profile, which the dedicated profile already avoids.
4. **Secrets in Postgres, unencrypted.** Logins and personal details live in their own `secrets` database as plain values, by choice, so there is no key to manage. The trade-offs: the password is in Python memory while it is typed, and anyone who can read the Postgres volume or a backup can read the logins. Mitigations: a separate role with `CONNECT` revoked from everyone else, Postgres on 127.0.0.1 only, the `history` table, a deny-list in `core/redact.py`, the import guard and the canary test.
5. **Prompts before Stage 8.** The layout has no prompt store until MLflow arrives. The plan adds `core/prompts.py` with a file backend in Stage 2, swapped to MLflow in Stage 8 behind the same interface.
6. **Two Presidio users must agree.** LiteLLM's guardrail and `core/redact.py` both read `config/presidio/recognizers.yaml`.
7. **Human diff capture** needs a defined moment: on `submitted` for fill, and on a "mark used" button in NocoDB for network drafts (Q12).
8. **otel-lgtm profile.** It is listed under Stage 5 (`ui`), but `core/log` exports to it from Stage 2. The exporter tolerates its absence, so Stage 2 is unaffected. I'd still move it to `core` (Q4).
9. **Hatchet differences from the brief.** Hatchet has no signals, no cron catch-up and no time-skipping test server. The plan covers these with `run_controls` plus events, our own catch-up check, and pure orchestration functions plus a small end-to-end suite against `hatchet-lite`. A durable task is not a deterministic sandbox, so the import-scan test is the only enforcement of rule 1.
10. **Hatchet SDK churn.** The Python SDK moves fast (a v2 API exists, and a recent release was yanked over cancellation). Pin an exact version and have every brief check the docs for that version.

## 6. Open questions

1. **LinkedIn:** proceed with Stage 7 knowing the terms-of-service and account risk? What daily cap and active hours?
2. **Models:** which OpenRouter models for agent, writer and skill_gen, which GGUF for `local-small`, and a monthly spend cap for LiteLLM?
3. **Existing project:** decided: freehire becomes a `JobSource` (S3.5) and the useful code is ported (section 2b). Still open: import your existing NocoDB rows (`status`, `notes`, `applied`) once from a CSV export, or start fresh?
4. **otel-lgtm:** move to the `core` profile?
5. **Careers search in setup:** which search provider (none, so manual only; a search API key; or the browser)?
6. **Secrets:** decided: own Postgres database `secrets`, plain values (no encryption), protected by its own role and localhost-only Postgres.
7. **Notifiers:** what do you want: Windows toast, ntfy, email-to-self, or only the dashboard?
8. **Profile store:** decided: merged into the `secrets` database (`profile_values`).
9. **Contact names:** treat LinkedIn contacts' names as PII (placeholders in prompts), or allow them in prompts for research and drafting?
10. **Cross-source dedup:** is the same job listed on two sources likely enough to need fuzzy dedup (title plus location within a company)?
11. **Days since posted** when `posted_at` is null: fall back to `first_seen_at`, or show blank?
12. **Network drafts:** how will you tell the system which drafts you used and how you edited them, for the learning loop?
13. **Screenshots:** keep redacted screenshots of failures (image redaction is weaker than text), or DOM only?
14. **DB tests:** use testcontainers (needs Docker during tests) or the compose Postgres?
15. **Pacing state:** a dedicated `pacing` table? (It is not in the listed tables.)
16. **Fill scope:** which ATS forms first? Workday needs an account per tenant, so is account creation in scope? If yes, it stays manual.
17. **Dependencies:** OK to add the full dependency set (hatchet-sdk, fastapi, uvicorn, sqlalchemy, asyncpg, alembic, pydantic-settings, httpx, playwright, opentelemetry-*, strata-harvest, mlflow, gepa, ruff, mypy, pytest, pytest-asyncio, pytest-cov, respx, testcontainers) in Stage 1, confirmed as one list?
