# Internal Test Environment — Operational Runbook (MED-008)

Companion to `docs/internal-testing.md` (tester-facing). This document
is for whoever operates the internal test environment (starts it,
diagnoses failures, recovers it).

## Service topology

| Service | Role | Started by default? |
|---|---|---|
| `postgres` | Database — **distinct named volume** `postgres-test-env-data` from local dev | yes |
| `redis` | Used only by login rate-limiting; fails open if unreachable | yes |
| `qdrant` | Vector store dependency (readiness-checked, not otherwise used by this task) | yes |
| `migration-runner` | One-shot: `alembic upgrade head`; gates backend/worker startup | yes (one-shot, exits) |
| `backend` | FastAPI app, production command (no `--reload`) | yes |
| `worker` | Notification worker, capture transport only | only with `--profile worker` |
| `frontend` | Next.js production build | yes |
| `seed` | One-shot: `python -m app.seed` | only with `--profile seed run --rm seed` |

Startup command (see `docs/internal-testing.md` for the full sequence):

```
docker compose --env-file .env.test-environment -f docker-compose.yml -f docker-compose.test-env.yml --profile worker up --build
```

`--env-file .env.test-environment` is required on every Compose
invocation below (MED-008 repair cycle, Codex tooling finding) — Docker
Compose only auto-loads a plain `.env`, never this differently-named
file. If a Compose command below fails with "required variable ... is
missing a value", the most common cause is either (a) `.env.test-
environment` does not exist yet (copy it from `.env.test-environment.
example` and fill in every `SEED_*_PASSWORD`), or (b) `--env-file` was
left off the command actually run.

## Health diagnosis

- `GET http://localhost:8000/health` — liveness only. If this fails, the
  backend process itself is down or unreachable.
- `GET http://localhost:8000/ready` — checks database/Redis/Qdrant
  connectivity AND migration head. A `"migration"` value of `"outdated"`
  means the schema is not at `7c4a9f2e1d63` — check `migration-runner`'s
  logs (`docker compose ... logs migration-runner`) for the actual
  failure; it never runs `alembic downgrade`, so a failure there always
  needs manual investigation, not an automatic rollback.
- Worker health: `docker compose ... ps worker` shows its Docker
  healthcheck status (`python -m app.worker_health`, checking a bare
  timestamp heartbeat file — see `app.core.worker_heartbeat`). A
  `unhealthy` worker with `backend` otherwise healthy usually means the
  worker process crashed after startup — check
  `docker compose ... logs worker`.
- Frontend health: `docker compose ... ps frontend`, or `curl -f
  http://localhost:3000/`.

## Common failure recovery

**Migration failure at startup** — `migration-runner` exits non-zero,
backend/worker never start. Read its logs
(`docker compose ... logs migration-runner`) for the Alembic error.
Never manually run `alembic downgrade` against this database as a first
response — investigate the actual migration error first (it is almost
always a schema-state mismatch from a partially-applied prior attempt,
in which case `run-reset-test-environment.ps1` is the safe recovery
path, since this environment's data is synthetic and disposable).

**Worker unhealthy** — check `docker compose ... logs worker` for an
unhandled exception in the claim loop. The worker heartbeat file is
written once per claim cycle (`app.core.worker_heartbeat.write_heartbeat`);
a stale heartbeat with no corresponding log error usually means the
container itself is wedged — restart it
(`docker compose ... restart worker`).

**Frontend failure** — check `docker compose ... logs frontend`. A
"Failed to fetch" error visible in the browser (not the container logs)
almost always means `CORS_ALLOWED_ORIGINS` on the `backend` service does
not include the origin the browser is actually using (e.g. you opened
`http://127.0.0.1:3000` but the allowlist only has
`http://localhost:3000` — these are different origins to a browser).
Fix by updating `docker-compose.test-env.yml`'s (or
`.env.test-environment`'s) `CORS_ALLOWED_ORIGINS` to include the exact
origin you are using, then `docker compose ... up -d backend`.

**Playwright login succeeds but every subsequent request 401s** (MED-008
repair cycle, Codex finding) — same root cause as the CORS failure
above, one level deeper: even with the right CORS origin, a browser
treats `localhost` and `127.0.0.1` as different SITES for **SameSite**
cookie purposes, not just different origins. If the page is opened at
`http://127.0.0.1:3000` while the backend is reached at
`http://localhost:8000` (or vice versa), the session cookie set at
login is silently never sent on the next request. Always use
`localhost` for both — this is now the default for
`frontend/playwright.config.ts`'s `baseURL` and `frontend/e2e/
accounts.ts`'s `BACKEND_URL`; never override only one of the two to
`127.0.0.1`.

**`playwright-validation.md` reports `overall_result: FAIL` even though
every test I ran passed** (MED-008 repair cycle, Codex finding) — check
`missing_required_fields`/`failed_required_fields` in that report's
machine-readable block. `overall_result` requires the COMPLETE MED-008
suite (OWNER lifecycle, MANAGER/OPERATOR/CONTENT_EDITOR/AUDITOR role
checks, tenant isolation, CSRF, session rejection) to have run and
passed — a filtered/focused run (`npx playwright test -g <pattern>`)
will correctly report the scenarios it didn't run as `NOT_RUN`, which
fails the whole report by design. Run `npm run e2e:evidence` with no
`-g` filter for evidence that can actually certify acceptance.

**`playwright-validation.md` reports `phase: playwright_execution`**
(MED-008 repair cycle, Codex finding) — the run never got as far as
evaluating test results at all; check `safe_error_code`:
`PLAYWRIGHT_RESULT_MISSING` means Playwright never produced a fresh
`test-results/playwright-results.json` at all (the process likely
crashed or was killed before writing it — check the console output
`npm run e2e:evidence` printed for the actual Playwright error);
`PLAYWRIGHT_RESULT_EMPTY` means the file exists but is zero bytes (an
interrupted write); `PLAYWRIGHT_RESULT_STALE` means a JSON file exists
but is older than this run's own recorded start time — this should
never happen under normal use (the wrapper deletes any prior JSON
before invoking Playwright), so treat it as a genuine tooling bug if
seen; `PLAYWRIGHT_RESULT_UNPARSEABLE`/`PLAYWRIGHT_RESULT_INVALID` mean a
JSON file was found but was not valid/well-formed. In every case, rerun
`npm run e2e:evidence` — a corrected rerun produces a brand new `run_id`
and always fully replaces the prior report, whether that prior report
was a stale FAIL or (in principle) a stale PASS.

**`playwright-validation.md` reports `overall_result: FAIL` with
`tests_interrupted` greater than zero, even though every required field
above it says `PASS`** (MED-008 repair cycle, Codex finding) — an
`interrupted` Playwright result (e.g. the run was cancelled mid-suite)
is never counted by Playwright's own pass/fail stats, so it can hide
outside the mandatory field list; `tests_interrupted` is an independent,
whole-suite scan that always forces `overall_result: FAIL` when it is
non-zero, regardless of the required fields. Rerun the complete suite
(`npm run e2e:evidence`, no `-g` filter, without cancelling it) for
evidence that can certify acceptance.

**Seed reports `reconciled` instead of `already_seeded`** — not a
failure. It means at least one managed entity (a tenant, account,
membership, room, service type, schedule, reminder rule, patient, or
appointment) was missing and has just been recreated — e.g. after a
manual `DELETE` in `psql`, or an interrupted prior seed run. Nothing
that already existed was touched (see `backend/app/seed.py`'s own
reconciliation contract). Re-run the seed again to confirm it now
reports `already_seeded`.

**Seed command exits non-zero mid-run** (a genuine failure, not the
"reconciled" case above) — the whole run rolled back atomically (Codex
repair finding, MED-008 repair cycle 6): nothing from that attempt was
left partially persisted, including any patient/appointment created just
before the failure. Simply rerun the seed command again; there is no
partial state to clean up manually first.

**Smoke evidence shows `overall_result: FAIL`** (when run with
`-ReportPath` — see `docs/internal-testing.md` → "Smoke test") — read
the report's `phase` field first: `preflight` means the script never
even made an HTTP call (e.g. `safe_error_code: missing_seed_owner_password`
— set `SEED_OWNER_PASSWORD` or fix `.env.test-environment`, then rerun);
`runtime` means it reached the stack but a specific check failed — the
`failed_step` field names exactly which one (e.g. `login succeeds`).
Neither the report nor this runbook ever needs the actual password value
to diagnose the failure. After correcting the underlying config, simply
rerun the same command with the same `-ReportPath` — the new run's
result (PASS or FAIL) always fully replaces whatever was written before;
a corrected rerun's PASS report can never be shadowed by a stale FAIL
(or vice versa).

**Database persistence** — the `postgres` service in this overlay uses
the named volume `postgres-test-env-data` (see `docker-compose.test-env.yml`),
never the plain developer `postgres-data` volume. `docker compose ...
down` (without `-v`) preserves it; `docker compose ... down -v` or the
guarded `run-reset-test-environment.ps1` remove it.

**Inspecting the database directly** (read-only diagnosis, never write
directly — use the seed/reset/restore tooling for mutations):

```
docker compose --env-file .env.test-environment -f docker-compose.yml -f docker-compose.test-env.yml exec postgres psql -U clinic -d clinic_admin
```

If you DO need to remove a specific row directly (e.g. to reproduce a
partial-seed-state bug report), a plain rerun of the seed afterward is
the correct recovery step — it reconciles exactly what you removed
without a destructive reset, as long as you did not also break a
foreign-key relationship the seed itself does not repair (e.g. deleting
a `tenants` row directly, instead of letting the seed's own natural-key
checks decide what to recreate).

## Backup / restore / reset

See `docs/internal-testing.md` for the tester-facing commands. Key
operational notes:

- Backups are `pg_dump` output run **inside** the postgres container —
  no credentials ever appear in this repository's scripts' own command
  lines or logs.
- Restore stops `backend`/`worker` first (to release their DB
  connections before `DROP DATABASE`), then starts them back up and
  verifies `/ready`'s `migration_up_to_date` before declaring success.
- Reset requires the explicit `-ConfirmReset` flag and only ever targets
  the exact named `postgres-test-env-data` volume — never a wildcard,
  never `docker volume prune`.

## Log inspection safety

`docker compose ... logs <service>` is always safe to run and share —
none of backend/worker/migration-runner/seed ever log: passwords,
session cookies, CSRF tokens, encryption keys, raw patient identifiers,
raw phone/email values, rendered notification bodies, or full database
connection URLs (see `SECURITY.md` → "Internal test environment"). If
you ever see one of those in a log line, that is itself a Blocker-
severity defect — stop and report it (see `docs/internal-testing.md` →
"Reporting a defect").

## Safe shutdown

```
docker compose --env-file .env.test-environment -f docker-compose.yml -f docker-compose.test-env.yml --profile worker down
```

Finishes in-flight requests, stops all containers, preserves the named
Postgres volume. Add `-v` only if you deliberately want to also remove
volumes (equivalent to what `run-reset-test-environment.ps1` does more
safely, with explicit confirmation).
