# Internal Testing Guide (MED-008)

This document covers the **internal test environment** — the first
reproducible, browser-testable deployment of the Clinic Admin Platform.
It is **not** production. See "Known limitations" below for exactly what
that means.

## Prerequisites

- Docker and Docker Compose (the same versions the normal local
  development workflow in `README.md` already requires).
- Ports `3000` (frontend), `8000` (backend), `5432` (Postgres — a
  distinct volume from your own local `postgres` service, see below),
  `6379` (Redis), and `6333`/`6334` (Qdrant) free on your machine.

Copy `.env.test-environment.example` to `.env.test-environment` and set
**every** `SEED_*_PASSWORD` variable to your own synthetic value — see
"Setting test-account credentials" below. Never commit the copied file
(it is gitignored).

## Setting test-account credentials

Every seeded account's password comes **exclusively** from an
environment variable. There is no committed password value anywhere in
this repository — not in `backend/app/seed.py`, not in this guide, not
in the smoke-test or Playwright scripts, and not in
`.env.test-environment.example` (which ships only the non-functional
placeholder `SET_ME` — the seed, smoke test, and E2E suite all reject
that placeholder explicitly, exactly like a missing variable).

Set these six variables locally before seeding (`export` on macOS/Linux,
`$env:NAME = "..."` in PowerShell, or in your own `.env.test-environment`
— never committed):

| Variable | Account |
|---|---|
| `SEED_OWNER_PASSWORD` | owner@internal-test.example.test |
| `SEED_MANAGER_PASSWORD` | manager@internal-test.example.test |
| `SEED_OPERATOR_PASSWORD` | operator@internal-test.example.test |
| `SEED_CONTENT_EDITOR_PASSWORD` | content-editor@internal-test.example.test |
| `SEED_AUDITOR_PASSWORD` | auditor@internal-test.example.test |
| `SEED_ISOLATION_OWNER_PASSWORD` | isolation-owner@internal-test.example.test (second, isolation-only tenant) |

Each value must be a real string of at least 12 characters (the same
password policy every real account uses — see
`app.core.passwords.PASSWORD_MIN_LENGTH`) and must not be a placeholder
like `SET_ME`/`CHANGE_ME`. The seed, smoke test, and Playwright suite all
fail fast — before any database mutation, HTTP call, or browser session —
with a message naming only the missing/invalid variable, never its
value, if any of these are unset.

Rotation: change the value of the relevant variable and re-run the seed
(existing accounts are not currently updated by a repeat seed — reset the
environment first if you need to change an in-use password; see
"Resetting" below). Cleanup: unset the variables in your shell, or delete
your local `.env.test-environment` file, when you are done — nothing
reads them outside this environment.

## Startup

From the repository root, with the six `SEED_*_PASSWORD` variables set
in your shell (or loaded from your own `.env.test-environment`):

```
docker compose -f docker-compose.yml -f docker-compose.test-env.yml --profile worker up --build
```

The `--profile worker` flag is required — the notification worker is
opt-in at the Compose level (a base-file convention this overlay
deliberately did not override — see `docker-compose.test-env.yml`'s own
comments) and this environment needs it always running.

Startup order is enforced by Compose health/completion conditions, never
`sleep`: Postgres becomes healthy → the one-shot `migration-runner`
service runs `alembic upgrade head` to completion → backend/worker start
→ frontend starts. If `migration-runner` fails, backend/worker never
start at all.

Open **http://localhost:3000**.

## Seeding synthetic data

The environment starts with an empty (but migrated) database. With the
six `SEED_*_PASSWORD` variables set (see above — Compose itself refuses
to start this service and names the missing variable if any are unset),
seed it explicitly:

```
docker compose -f docker-compose.yml -f docker-compose.test-env.yml --profile seed run --rm seed
```

This is idempotent — running it again when data already exists is a
safe no-op (see `backend/app/seed.py`). It refuses to run outside
`environment=test`/`development`, and it refuses (before any database
mutation) if any required password variable is missing, empty,
whitespace-only, a placeholder marker, or fails the password policy.

## Test accounts

All accounts use the email domain `@internal-test.example.test`; their
passwords are whatever you set the corresponding `SEED_*_PASSWORD`
variable to (see "Setting test-account credentials" above) — never a
value this document or any source file specifies.

A **second, isolated tenant** (its own OWNER account,
`isolation-owner@internal-test.example.test`) exists solely to prove
tenant isolation — never used by any other scenario.

## Role matrix

See `ARCHITECTURE.md` → "Appointment workflow and notifications" →
"Authorization matrix" for the authoritative, already-implemented role
matrix (OWNER/MANAGER/OPERATOR/CONTENT_EDITOR/AUDITOR). This environment
does not change or add to it — it only lets you exercise it as a real
logged-in user instead of via `curl`/pytest.

## Capture notifications

No real email/SMS is ever sent — the `development_capture` transport is
the only transport configured in this environment (see
`app.services.notification_transport`). To see what would have been
sent:

1. Log in as OWNER/MANAGER/OPERATOR (the roles with notification-history
   visibility per the role matrix).
2. Open **Calendar**, find an appointment, click **Notifications** on
   its card.
3. The panel shows event type, channel, status, timestamps, and (for
   roles allowed to see it) the rendered body — this is real data
   produced by the real dispatch code path during seeding, not a mock.

## Smoke test

A fast, one-command health check after startup. Requires
`SEED_OWNER_PASSWORD` to be set (the script fails fast, before any HTTP
call, naming only the variable if it is not):

```
$env:SEED_OWNER_PASSWORD = "<your synthetic owner password>"
pwsh -NoProfile -File .ai-workflow/scripts/run-smoke-test.ps1
```

Checks frontend reachability, backend `/health`/`/ready`, migration
head, a real login, tenant context, patients/appointments/notification-
settings reads, and logout. Exits non-zero on the first failing step.

## End-to-end tests (Playwright)

All six `SEED_*_PASSWORD` variables must be set in the environment the
Playwright process runs in (`frontend/e2e/accounts.ts` fails
deterministically at load time, naming the first missing variable, if
any are absent):

```
cd frontend
npm run e2e:install   # one-time browser binary download
npm run e2e           # requires the stack to already be running and seeded
```

Covers the core OWNER flow, role-boundary enforcement (backend-checked,
not just hidden buttons), tenant isolation, and CSRF/session rejection.
See `frontend/e2e/`.

## Stopping / restarting / persistence

```
docker compose -f docker-compose.yml -f docker-compose.test-env.yml --profile worker down
```

stops the stack **without** removing the Postgres volume — your seeded
data survives a stop/start cycle. To start again, re-run the startup
command above (the migration runner re-verifies the schema; it does not
re-seed).

## Resetting (destructive)

To wipe all internal-test data and start clean:

```
pwsh -NoProfile -File .ai-workflow/scripts/run-reset-test-environment.ps1 -ConfirmReset -Seed
```

`-ConfirmReset` is mandatory — there is no default that silently
proceeds. This removes **only** the internal test environment's own
named Postgres volume — never your local development database, never
the disposable integration-test database. See the script's own header
comment for the exact safety guards.

## Backup / restore

```
pwsh -NoProfile -File .ai-workflow/scripts/run-backup-test-environment.ps1
pwsh -NoProfile -File .ai-workflow/scripts/run-restore-test-environment.ps1 -BackupFile <path> -ConfirmRestore
```

Backups are written to `.internal-test-backups/` (gitignored). Restore
requires `-ConfirmRestore` and verifies the migration head via `/ready`
before reporting success.

## Known limitations

This environment does **not** include, and is not meant to demonstrate:

- a real production email/SMS provider (capture transport only);
- real patient data of any kind — every seeded value is synthetic;
- production TLS/HTTPS, production DNS, or public internet exposure by
  default (binds to `localhost` only);
- high availability, multi-region deployment, or production disaster
  recovery;
- a CI/CD pipeline;
- production monitoring/observability tooling beyond `/health`/`/ready`
  and structured logs;
- a real production deployment of any kind.

## Reporting a defect

Classify using the severity model in `tasks/current/task.md` → "Defect
severity model" (Blocker / Critical / Major / Minor). Include: the exact
step from the acceptance checklist below (or E2E scenario) that failed,
the account/role used, and the HTTP status/UI error shown — never a raw
stack trace screenshot containing real data (there should not be any).

## Acceptance checklist

PASS/FAIL, one row per line:

- [ ] Login (OWNER) succeeds
- [ ] Tenant context resolves (lands on Clinic administration)
- [ ] Staff list visible
- [ ] Patient creation works (with the synthetic-data warning visible)
- [ ] Patient search finds a seeded patient
- [ ] Appointment creation works
- [ ] Appointment confirmation works
- [ ] Calendar shows appointments across the seeded date range
- [ ] Reschedule works and invalidates the old reminder
- [ ] A newly-materialized reminder appears for the new time
- [ ] Cancellation works
- [ ] Notification history panel shows real captured messages
- [ ] Communication preferences editable
- [ ] Role restrictions hold for OPERATOR/CONTENT_EDITOR/AUDITOR
      (backend-enforced, confirmed via a direct API call, not just the UI)
- [ ] AUDITOR sees masked/restricted history only
- [ ] Data survives `docker compose ... down` + `up` (no volume removal)
- [ ] Backup succeeds
- [ ] Restore succeeds and login/data are intact afterward
- [ ] Browser refresh does not lose session
- [ ] Session expiry redirects to `/login` gracefully
- [ ] An invalid/missing CSRF token is rejected with a controlled error
- [ ] A stale-version conflict (concurrent edit) shows a controlled
      message, never a raw 500 or blank screen

See `docs/internal-test-runbook.md` for operational failure-recovery
procedures.
