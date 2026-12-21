# job-agent: Progress

The orchestrator's memory. Update after every module. Statuses: `todo`, `brief`, `red` (tests written and failing), `green` (code passes), `verify`, `review`, `fix-1`, `fix-2`, `done`, `blocked`.

Current phase: **Phase 1 / v0.1: red (tests) and green (core, migrations, compose) in progress**

## Phase 1, v0.1 (build now)

| Group | Module | Status | Commit | Notes |
|---|---|---|---|---|
| A | P1.1 repo-tooling | red | | tests reviewed PASS (fix round 1); coder writing code |
| B | P1.2 compose | red | | tests in fix round 1; coder writing code |
| B | P1.3 core-config | red | | tests reviewed PASS (fix round 1); coder writing code |
| B | P1.4 core-models-interfaces | red | | tests reviewed PASS (fix round 1); coder writing code |
| B | P1.5 core-log-http | red | | tests reviewed PASS (fix round 1); coder writing code |
| C | P1.6 migrations | red | | tests in fix round 1; coder writing code |
| C | P1.7 ats-detect | red | | tests reviewed PASS (fix round 1); coder writing code |
| D | P1.8 source-freehire | red | | tests reviewed PASS (fix round 1); waiting for core |
| D | P1.9 source-greenhouse | red | | tests reviewed PASS (fix round 1); waiting for core |
| D | P1.10 filter-keyword | red | | tests reviewed PASS (fix round 1); waiting for core |
| D | P1.11 storage-postgres | red | | tests in fix round 1 |
| E | P1.12 hatchet-tasks | todo | | |
| E | P1.13 workflows | red | | core/schedule.py tests reviewed PASS; coder writing code; Hatchet workflows not started |
| E | P1.14 worker | todo | | |
| F | P1.15 nocodb-setup | todo | | |
| F | P1.16 open-jobs | red | | tests in fix round 1 |
| F | P1.17 e2e | todo | | e2e tests not written (second batch) |

## Phase 2+ (draft, re-plan before starting)

| Stage | Module | Status | Commit | Notes |
|---|---|---|---|---|
| 1 | S1.1 repo-tooling | todo | | |
| 1 | S1.2 compose-core | todo | | |
| 1 | S1.3 core-config | todo | | |
| 1 | S1.4 core-models | todo | | |
| 1 | S1.5 core-interfaces | todo | | |
| 1 | S1.6 core-registry | todo | | |
| 1 | S1.7 migrations | todo | | |
| 2 | S2.1 core-redact | todo | | |
| 2 | S2.2 core-log | todo | | |
| 2 | S2.3 core-pacing | todo | | Q15 |
| 2 | S2.4 litellm-config | todo | | Q2 |
| 2 | S2.6 core-http | todo | | ported from freehire-nocodb |
| 2 | S2.5 core-llm | todo | | |
| 3 | S3.1 source-strata | todo | | |
| 3 | S3.2 source-workday | todo | | |
| 3 | S3.3 filter-keyword | todo | | |
| 3 | S3.4 storage-postgres | todo | | Q14 |
| 3 | S3.5 source-freehire | todo | | ported from freehire-nocodb |
| 4 | S4.0 hatchet-client | todo | | |
| 4 | S4.1 tasks-setup-find | todo | | Q5 |
| 4 | S4.2 workflows-setup-find | todo | | Q10 |
| 4 | S4.3 worker | todo | | |
| 4 | S4.4 api | todo | | |
| 4 | S4.5 schedule | todo | | |
| 5 | S5.1 nocodb | todo | | |
| 5 | S5.2 otel-stack | todo | | Q4 |
| 5 | S5.3 dashboards | todo | | |
| 6 | S6.1 secrets-store | todo | | |
| 6 | S6.2 browser | todo | | |
| 6 | S6.3 credentials | todo | | after S6.1 |
| 6 | S6.4 extract | todo | | |
| 6 | S6.5 task-runner | todo | | |
| 6 | S6.6 fill | todo | | Q16 |
| 6 | S6.7 extension | todo | | |
| 7 | S7.1 writer | todo | | |
| 7 | S7.2 linkedin-skills | todo | | Q1 |
| 7 | S7.3 network | todo | | Q1 |
| 8 | S8.1 mlflow | todo | | |
| 8 | S8.2 skill-proposer | todo | | |
| 8 | S8.3 gepa-runner | todo | | |
| 8 | S8.4 learning workflow | todo | | |

## Decisions log

- 2026-12-21: Hatchet replaces Temporal. `activities/` is renamed `tasks/`. Signals become `run_controls` rows plus Hatchet events. Find catch-up is our own check because Hatchet crons do not backfill.
- 2026-12-21: Persistence: every stateful service has a named volume or Postgres, checked by restart tests. Never `down -v`.
- 2026-12-21: Vaultwarden dropped, then a JSON file considered, then settled on: logins and personal details live in their own Postgres database `secrets` (role `secrets_rw`, `CONNECT` revoked from others), stored as plain values with no encryption (your choice, to keep management minimal), an append-only `history` table, and backups through `pg_dumpall`. S6.1 is `secrets-store`; the profile store is merged into it.
- 2026-12-21: Test-first loop with three agents (`tester`, `coder`, `reviewer` in `.claude/agents/`). Statuses below become `todo`, `brief`, `red`, `green`, `verify`, `review`, `fix-1`, `fix-2`, `done`, `blocked`.
- 2026-12-21: new-project stays separate from freehire-nocodb (own Compose project `job-agent`, ports, volumes, `.env`; no imports across). Useful code is copied and adapted with tests first: `core/http.py` (S2.6), freehire source plus company discovery (S3.5), NocoDB layout and CSV export (S5.1), upsert contract, `mise` tasks. See PLAN.md section 2b.
- 2026-12-21: Phase 1 = freehire + Greenhouse, Lever, Ashby and Workday APIs into Postgres and NocoDB, everything in Docker (`agent` container, `docker compose watch` for development), no LLM, browser or API. Direct ATS adapters replace strata-harvest. Supabase not adopted.
- 2026-12-21: Phase 1 narrowed and versioned as v0.1: freehire + Greenhouse only (the simplest ATS API: one unauthenticated call returns every job with descriptions). Ashby and Lever went to v0.2, Workday to v0.3 (later moved again; see below). Postgres is the plain official image.
- 2026-12-21: Plain Postgres confirmed (no Supabase). The `app` database stays portable (one connection string, standard Postgres only, Alembic) so a later move to Supabase is a dump and a restore.
- 2026-12-21: Companies: `config/companies.jsonl` (git-tracked, hand-picked) syncs one way into the `companies` table, which is the master copy. freehire discoveries go only to the table. `"active": false` switches a company off; deleting a line does nothing.
- 2026-12-21: v0.1 is a link aggregator: no request per job, descriptions only when they come free with the listing. Auto-apply (fill only, you submit) moves to v0.2, on Greenhouse forms first. Ashby and Lever move to v0.3, Workday to v0.4.
- 2026-12-21: v0.1 has no browser automation. Every scraped link is kept (`matched` + `filter_reasons` instead of dropping). Links open in Chrome from NocoDB (URL field + Open button) or in bulk with `mise run open` (launches Chrome with the links, stamps `opened_at`).
- 2026-12-21: Roadmap reset: no browser automation for now. v0.2 adds Ashby and Lever, v0.3 Workday. Auto-apply, LinkedIn and learning are "later, not planned".
- 2026-12-21: Roadmap moved to `docs/ROADMAP.md`. Shared test contract in `docs/briefs/v0.1-contracts.md`.
- 2026-12-21: Every tester and coder change gets a reviewer pass (tests-only after red, full after green and each fix round). Nothing committed without a reviewer PASS.
- 2026-12-21: Dependencies approved and pinned: exact `==` pins in `pyproject.toml`, all transitive packages in `uv.lock`, uv itself via `required-version`, installs with `uv sync --locked`.
- 2026-12-21: TDD (red, green, refactor) and the coding standards are written into `CLAUDE.md`.

## Deferred

- (none yet)
