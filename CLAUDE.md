# job-agent

A local job search system. v0.2 collects job links from freehire, Greenhouse, Ashby and Lever into Postgres, shown in NocoDB, and the user applies by hand. Later versions (see `docs/ROADMAP.md`) may add more sources and assisted applying, never submitting or sending on the user's behalf.

## Read first

- `docs/PHASE1.md`: base link aggregator plan. v0.2 extends it with Ashby and Lever sources. No browser automation for now: you apply by hand. Overrides PLAN.md where they differ.
- `docs/ROADMAP.md`: what comes after v0.1.
- `docs/ARCHITECTURE.md`: decisions, layering and the hard rules.
- `docs/PLAN.md`: modules, owned files, interfaces, stage order, open questions.
- `docs/PROGRESS.md`: where the build is. Update it after every module.
- `job-agent-orchestrator-prompt.md`: the original brief.

## How work is done here

- **The main session only orchestrates. This is a standing command from the user.** It plans, splits work into tasks, writes subagent prompts, routes reports between agents, settles contract questions, keeps the task list, and reports to and asks the user. Everything else is delegated to subagents: writing or editing any file (code, tests, fixtures, docs, briefs, the contract, `pyproject.toml`, `compose.yaml`, config, `PROGRESS.md`), running tests, linters, type checks, builds, Docker or migrations, research and doc lookups. Code goes to `coder`, tests to `tester`, reviews to `reviewer`, and docs, briefs, config and other non-module files to a general-purpose subagent briefed with the exact change. The only edits the main session makes itself are ones the user asks it to make directly to this file.
- **Subagents run on Sonnet by default.** This covers tester, coder, reviewer, docs and any other helper. The orchestrator passes `model: "sonnet"` on every Agent call. A different model is used only when the user asks for it for a specific task.
- The build goes stage by stage. Stop and report at the end of each stage and wait for approval. Never extend scope beyond the current stage.
- **TDD (test-driven development) is mandatory.** Red, green, refactor: no production code is written until a failing test exists for it, the code written is the minimum that makes the tests pass, and refactoring happens only with the tests green. A bug fix starts with a test that reproduces the bug. Tests are never weakened, skipped or deleted to make code pass. The main session orchestrates and never writes module code. For each module, from `docs/briefs/<module>.md`: the `tester` agent writes failing tests, the `coder` agent makes them pass without touching tests, a fresh `tester` verifies (coverage 85%+, full fast suite, ruff, mypy), and a fresh `reviewer` reviews code and tests together. **Every change a tester or coder makes gets a reviewer pass before it moves on, with no exceptions**: new tests after red, code and tests after green, and each fix round. Nothing is committed without a reviewer PASS. Full loop: `docs/PLAN.md` section 4. Agent definitions: `.claude/agents/`.
- Subagents get file paths, not pasted content. Use a fresh agent for each step.
- The tester edits only `tests/`. A coder edits only the files its brief owns. Shared files (`pyproject.toml`, `compose.yaml`, `config/settings.yaml`, `core/interfaces.py`, `core/models.py`) change only through the orchestrator. Structural changes go to the user first.
- One commit per module, after the reviewer passes.

## Tooling

- This project is separate from `../freehire-nocodb`. Never import from it or edit it. Port useful code by copying and adapting it with tests first (PLAN.md section 2b). Compose project name `job-agent`, NocoDB on `127.0.0.1:8090`.
- Python 3.12 with `uv` (version pinned by `required-version` in `pyproject.toml`). Never use `pip` directly or install globally. Confirm with the user before adding any dependency.
- **Dependencies are pinned so they never drift.** Every direct dependency in `pyproject.toml` uses an exact `==` pin, and `uv.lock` (committed) pins every transitive package with hashes. Install with `uv sync --locked`, which fails instead of silently re-resolving. Adding or upgrading a package needs the user's approval: change the pin, run `uv lock`, run the full checks, and commit `pyproject.toml` and `uv.lock` together. Never use `uv lock --upgrade` unprompted. Docker images are pinned by `@sha256:` digest.
- Node (extension only): local installs only, never `-g`.
- Checks: `uv run pytest` (fast, offline), `uv run pytest -m db`, `uv run pytest -m infra` (needs Docker), `uv run ruff check`, `uv run ruff format --check`, `uv run mypy src/job_agent`.
- Logins and personal details live only in the `secrets` Postgres database (plain values, no encryption), reached only through `services/secrets_store.py`. Never in the repo, the `app` database, logs or prompts. Never print, log or commit those values.
- Data must survive container restarts: every stateful service uses a named volume or Postgres (see Persistence in `docs/ARCHITECTURE.md`). Never run `docker compose down -v`.
- Orchestration is Hatchet (self-hosted `hatchet-lite`), not Temporal, even though the original brief says Temporal. Workflows are durable tasks in `workflows/`, and IO runs as tasks in `tasks/`. Check the docs for the pinned `hatchet-sdk` version instead of assuming APIs.
- The host is Windows. Chromium and llama-server run on the host, and so does the browser worker. Everything else runs in Docker Compose (profiles `core`, `ui`, `learning`).

## Coding standards

Professional, production-quality code is expected, in tests as much as in `src/`.

- **Types:** full type hints everywhere; `mypy --strict` passes with no `type: ignore` unless it has a comment saying why.
- **Lint and format:** `ruff check` and `ruff format --check` pass. No unused code, imports or commented-out code.
- **Design:** small, single-purpose functions and modules; clear names (no abbreviations that need a comment); pure logic separated from IO so it can be tested without mocks; dependencies passed in (HTTP client, clock, sleep, launcher) instead of created inside functions; no global mutable state; no duplicated logic.
- **Errors:** raise the project's exceptions from `core/errors.py` with a clear message; never a bare `except` or `except Exception: pass`; never swallow an error silently. Validate input at the edges (config, files, API responses) with pydantic.
- **Logging, not printing:** library code logs through `core/log.py` (structured, URLs masked). Only CLI entrypoints write to stdout.
- **Async:** no blocking calls inside async code; clients are closed (`async with`); timeouts on every network call.
- **Docs:** every public module, class and function has a short docstring saying what it does and what it raises. Comments explain why, not what.
- **Tests:** fast, offline, deterministic (fixed clock, no sleeps, no network), one behaviour per test with a descriptive name, arrange/act/assert, fixtures with fake data only. Coverage at least 85% per module.
- **Security:** no secrets in code, logs or git; inputs from outside are treated as untrusted; ports bind to 127.0.0.1.
- **Commits:** one module per commit, a clear imperative subject line (`Add Greenhouse source`), tests and code together, checks green before committing.

## Hard rules (summary; full text in docs/ARCHITECTURE.md)

1. Workflows are orchestration only and never import plugins or services.
2. All LLM calls go through `core/llm.py` to LiteLLM.
3. All page tasks go through `task_runner`. Generated skills are proposals and never run without user approval.
4. Passwords never reach the LLM, logs or traces.
5. Personal details reach the LLM only as placeholders like `{{EMAIL}}`.
6. Logs, `task_runs`, snapshots, screenshots and datasets pass through `core/redact.py`.
7. Ports bind to 127.0.0.1. No secrets in code or git; use `.env` and `.env.example`.
8. Tests are offline: fixtures and fake LLM responses only.
9. Shared logic lives in `core/` or a service, never copied.
10. Drafted text is plain, conversational English, with no em-dashes, no decorative punctuation and nothing that reads as AI-written.
11. Never send, connect, like, follow or click Submit on the user's behalf.
