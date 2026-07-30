# MED-008 — Internal Test Environment and End-to-End Stabilization

## 1. Task ID

MED-008

## 2. Title

Internal Test Environment and End-to-End Stabilization

## 3. Status

READY

## 4. Branch

`feature/med-008-internal-test-environment-e2e-stabilization`

## 5. Product-owner decision

The repository has no roadmap/backlog/milestone file, no GitHub issues, and
no GitHub milestones (confirmed by direct inspection — `gh issue list`,
`gh api repos/.../milestones` both return empty, and no
`*roadmap*`/`*backlog*`/`*milestone*` file exists anywhere in the tree).
The only in-repo forward-looking signal is `ARCHITECTURE.md`'s "Planned
modules" table, which lists six unimplemented/partial rows
(`practitioners`, `knowledge base`, `conversations`, `policy engine`,
persistent `audit`, `analytics`) with **no declared priority order**
among them — picking one unilaterally would have been an invented scope
decision, not a repository-derived one.

The product owner therefore made an **explicit, out-of-band decision**
that overrides the missing roadmap: MED-008 is **Internal Test
Environment and End-to-End Stabilization** — not a new business domain,
but turning the six already-merged foundations (MED-002 through MED-007)
into a reproducible, testable internal environment. This decision is the
authoritative source of truth for this task's identity, per the
initialization prompt that created this file. It does not contradict
anything in `ARCHITECTURE.md`'s "Planned modules" table (none of those
six rows are touched by this task) and does not require editing that
table, since MED-008 is infrastructure/stabilization work, not a new
"module" row.

## 6. Background

MED-002 through MED-007 (multi-tenant foundation, clinic/staff
administration, production authentication, appointments/calendar,
patient registry, and appointment workflow/notifications) are all merged
to `master` as of merge commit `9bdd8fb0d2030b5cb6f93b64dc0982177f548699`.
Each of those tasks proved itself exclusively through `pytest`
(unit/integration, against a disposable `postgres-test` service) and
`next build`/`eslint`/`tsc` — **no one has ever started the full stack
end-to-end** (`docker compose up`) as a real person would, logged in
through a browser, and clicked through a booking → confirmation →
reminder → notification-history flow. There is currently no
reproducible way for a human tester (or a future demo/UAT session) to
stand up a working copy of the whole system, populated with anything to
look at, and exercise it as a user.

This task closes that gap: it makes the existing, already-implemented
functionality **usable and demonstrable** by a real person, without
adding any new business domain, without a production deployment, and
without touching real patient data.

## 7. Current runtime architecture

Confirmed by direct inspection of `docker-compose.yml`,
`docker-compose.override.yml`, `backend/Dockerfile`,
`frontend/Dockerfile`, `backend/app/main.py`, `backend/app/api/health.py`,
`backend/app/core/config.py`, `.env.example`, and
`.ai-workflow/scripts/run-tests.ps1`/`run-local-integration-tests.ps1`:

* **Compose services today**: `postgres` (named volume `postgres-data`,
  healthcheck via `pg_isready`), `postgres-test` (opt-in `profiles:
  ["test"]`, `tmpfs`-only, never persists, used exclusively by the
  disposable integration-test workflow), `redis` (named volume,
  healthcheck), `qdrant` (named volume, no healthcheck), `backend`
  (built from `backend/Dockerfile`, depends on `postgres`
  `service_healthy` + `redis` `service_healthy` + `qdrant`
  `service_started`, has its own `/health`-based Docker healthcheck),
  `worker` (opt-in `profiles: ["worker"]`, same image as `backend`,
  `python -m app.worker`, depends only on `postgres` `service_healthy`,
  no healthcheck defined), `frontend` (built from `frontend/Dockerfile`,
  depends on `backend` with only `service_started`, no healthcheck).
  `docker-compose.override.yml` only remaps the host Postgres port to
  `5433` — a leftover from local dev convenience, not part of any
  formal "environment" concept.
* **Backend image**: `python:3.13-slim`, `pip install .` (no dev
  dependencies), `CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0",
  "--port", "8000"]` — **already a production-mode command**, no
  `--reload` flag anywhere in the image or compose file. This is already
  test/staging-appropriate; MED-008 does not need to "fix" backend
  reload behavior, only confirm and document it.
* **Frontend image**: multi-stage `node:24-slim`, `npm ci` → `npm run
  build` → final stage runs `npm run start` (`next start`) —
  **already a production build**, not `next dev`. Same conclusion as the
  backend: this is already test/staging-appropriate.
* **Migrations**: **not** run automatically anywhere. `backend/Dockerfile`
  copies `alembic.ini`/`alembic/` into the image but no compose service
  and no container `CMD`/entrypoint ever invokes `alembic upgrade head`.
  A developer runs it manually today. This is the single largest gap for
  a reproducible one-command environment.
* **Health/readiness**: `GET /health` (liveness only, no dependency
  checks, per `backend/app/api/health.py`) and `GET /ready` (checks
  `SELECT 1` against Postgres, `redis.ping()`, and
  `qdrant.get_collections()` independently, returns `{"status": "ok" |
  "degraded", "checks": {...}}`). **Neither endpoint checks the Alembic
  migration head** — a backend could report `ready` while running
  against a stale/partial schema. There is no worker health/heartbeat
  mechanism of any kind today (no endpoint, no DB row, no Docker
  healthcheck entry on the `worker` service).
* **Seed data**: no seed command, script, or CLI exists anywhere in the
  repository. The only synthetic-data generators today are the pytest
  fixtures/factories under `backend/tests/*factories.py` and
  `backend/tests/conftest.py` — real, working generators for tenants,
  memberships (all five `MembershipRole` values), patients, appointments,
  reminder rules, templates, etc., but they are pytest-fixture-scoped
  and rolled back per test (`SAVEPOINT`-per-test isolation) — none of
  them can run standalone against a long-lived database today.
* **Test/bootstrap accounts**: `backend/app/core/identity.py` +
  `Settings.development_identity_enabled` provide a **development-only**
  identity bypass (`X-Dev-User-Id`/`X-Tenant-Id` headers trusted as a
  claim, re-validated against the DB every request) — this is what the
  entire backend/integration test suite uses via `dev_headers(...)`
  helpers. It is explicitly forbidden outside `environment=="development"`
  (`Settings._validate_development_identity` raises otherwise). This is
  **not** a real login flow and must not be presented as the internal
  test environment's primary access path, since MED-004's real
  session/password authentication is the actual production code path
  this environment needs to exercise.
* **Environment gating in `Settings`** (`backend/app/core/config.py`):
  `session_cookie_secure` must be `true` whenever `environment !=
  "development"` (fails closed otherwise); `development_identity_enabled`
  must be `false` whenever `environment != "development"`; the three
  encryption/HMAC key placeholders (`patient_identifier_*`,
  `notification_destination_*`) are only accepted as the insecure
  all-zero default when `environment in ("development", "test")`. **This
  is an identified, real architecture gap for MED-008**: there is
  currently no environment value that simultaneously (a) allows the
  insecure placeholder keys (needs `"development"` or `"test"`), (b)
  keeps the real login flow authoritative rather than the dev-identity
  bypass (needs `environment != "development"`, i.e. `"test"`), and (c)
  works over plain HTTP without a locally-trusted TLS certificate (needs
  `session_cookie_secure=false`, which today is **only** permitted when
  `environment == "development"`). Reconciling this — most likely by
  loosening `_validate_cookie_security` to also accept `"test"`, since
  `"test"` is already a first-class value elsewhere in `Settings` — is
  explicit MED-008 implementation scope, not something to route around
  by secretly running the whole environment with
  `development_identity_enabled=true`.
* **CORS/CSRF**: no `CORSMiddleware` is registered in `app/main.py` today
  — the frontend and backend are assumed same-site (`localhost:3000` /
  `localhost:8000`, both bare `localhost`, which most browsers treat as
  same-site for `SameSite=Lax` cookie purposes) rather than cross-origin.
  `app.core.csrf` implements the double-submit `X-CSRF-Token` header
  check; the frontend's `app/lib/api.ts` already sends
  `credentials: "include"` and the CSRF header on every mutating call.
  This pattern should carry over to the internal test environment
  unchanged — no new CORS configuration is needed if the topology keeps
  frontend/backend on the same host under different ports (see
  "Environment topology" below), only if a reverse proxy changes the
  effective origin structure.
* **No reverse proxy exists today.** No nginx/Caddy/Traefik config
  anywhere in the repository.
* **No CI files exist** (`.github/workflows/` does not exist). Quality
  gates run only via `.ai-workflow/scripts/run-tests.ps1`, a local
  PowerShell script, invoked manually.
* **No backup/restore script exists** anywhere in the repository today.
* **No E2E framework dependency exists** in `frontend/package.json`
  (only `next`/`react`/`eslint`/`typescript` — no Playwright, no
  Cypress). `frontend/scripts/check-*.ts` are static-analysis policy
  checks (grep-like source scanners run via `npm run check:*`), not
  browser automation — a genuinely different category of tooling from
  what E2E needs.
* **Alembic**: `backend/alembic/env.py` already reads
  `get_settings().database_url` directly — no hardcoded URL, already
  environment-driven. Current head: `7c4a9f2e1d63` (parent
  `3f1a9c7d2b6e`), confirmed via `alembic current` against a disposable
  database and via direct inspection of the migration chain
  (`698717db91c1` → `a3f7c9e21d05` → `65f7891a7fc7` → `00e7f6cca017` →
  `3f1a9c7d2b6e` → `7c4a9f2e1d63`).

## 8. Problem statement

The platform's business functionality (MED-002 through MED-007) is real
and fully tested at the unit/integration level, but **no reproducible
procedure exists to run the whole system as a person would use it.**
Concretely, today:

1. Migrations must be applied by hand — no compose service does it, and
   nothing prevents `backend`/`worker` from starting against a
   stale/pre-migration schema.
2. There is no data to look at after a fresh `docker compose up` — no
   tenant, no user, no patient, no appointment exist until someone
   manually calls the API dozens of times.
3. There is no way to log in as a real user without either manually
   inserting rows or using the development-only identity bypass, which
   is explicitly forbidden outside `environment=="development"` and
   bypasses the real authentication code path this environment exists
   to exercise.
4. There is no automated way to verify the environment actually works
   (no smoke test, no E2E suite) — verifying "does it work" today means
   a person manually clicking through the UI with no repeatable
   checklist.
5. There is no backup/restore procedure for the test database, no
   worker health signal, and no documented reset procedure.
6. Nothing distinguishes this environment from a hypothetical production
   one in the UI, creating a real risk that a tester could be misled
   into treating synthetic data as real, or vice versa.

MED-008 exists to close these six gaps using **only already-existing
domain functionality** — no new business rules, no new patient-facing
feature, no new membership role, no new `Clinic`-like entity.

## 9. Goals

* A single documented command starts a complete, internally-consistent
  test stack: Postgres (migrated to head), backend (real auth, no
  reload), notification worker, frontend (production build), reachable
  from one browser URL.
* Deterministic, idempotent, environment-gated synthetic seed data:
  one primary tenant (plus a second tenant strictly for isolation
  testing), one real test user per `MembershipRole` value, staff/
  provider/room/service-type/availability records, patients, patient
  communication preferences, appointments spanning every relevant
  `AppointmentStatus`, notification settings, reminder rules, templates,
  and at least one captured notification per channel.
* Health/readiness signals a tester (or a future automation) can trust:
  backend liveness/readiness (extended to check migration head), worker
  heartbeat, frontend reachability.
* A one-command smoke test and a small, high-value browser E2E suite
  (Playwright) proving the core OWNER flow, each of the five roles'
  authorization boundaries (backend-enforced, not just hidden UI), and
  cross-tenant isolation.
* A tested backup/restore procedure for the test database.
* A visible "INTERNAL TEST ENVIRONMENT" banner and a patient-creation
  synthetic-data warning in the frontend, gated so they can never appear
  outside this environment.
* A tester guide and an operational runbook covering startup, reset,
  seed, backup/restore, log inspection, and known limitations.
* Zero open Blocker/Critical defects discovered while building and
  proving out this environment (see "Defect severity model").
* All 813 existing backend tests (255 unit + 558 integration) and all 59
  existing frontend focused checks continue to pass unmodified.

## 10. Non-goals

Production deployment of any kind; real patient data of any kind; a real
email or SMS provider (the MED-007 `development_capture` transport stays
the only transport); WhatsApp/Viber/push notifications/voice calls;
public/internet-facing exposure by default; production DNS; production
TLS certificates; Kubernetes; Terraform; any cloud-vendor-specific
tooling; high availability; multi-region deployment; production disaster
recovery; a production monitoring/observability platform (Prometheus/
Grafana/Datadog etc.); production SSO; external clinical integrations;
billing/insurance; any new medical/business domain module; a major visual
redesign of the existing frontend; a generic CI/CD platform (no
`.github/workflows` is added — quality gates remain
`.ai-workflow/scripts/run-tests.ps1`, run manually or by a future,
separately-scoped CI task); load testing at production scale; a new
`Clinic`-like entity; a sixth `MembershipRole` value.

## 11. Product boundary

MED-008 operates strictly on **existing** domain objects
(`Tenant`/`TenantMembership`/`MembershipRole`/`Patient`/`Appointment`/
`AppointmentReminderRule`/`NotificationTemplate`/
`TenantNotificationSettings`/`PatientCommunicationPreference`/
`NotificationOutbox`/`NotificationMessage`/
`NotificationDeliveryAttempt`) and existing API routes. It adds
**operational** surface only: a seed CLI/service, health-check
extensions, a worker heartbeat mechanism, a backup/restore script, a
smoke-test script, an E2E test suite, a frontend banner, and
documentation. It must not add a new API resource that represents
patient-facing or clinical functionality.

## 12. Environment topology

**Selected baseline** (Docker Compose, extending — not replacing — the
existing `docker-compose.yml`/`docker-compose.override.yml` pair with a
new, explicitly test-environment-scoped compose file, e.g.
`docker-compose.test-env.yml`, analogous in spirit to the existing
`profiles: ["test"]`/`profiles: ["worker"]` precedent):

* PostgreSQL — named, persistent volume (distinct from the developer's
  own `postgres-data` volume, so a tester's data never collides with or
  is silently reset by a developer's local `docker compose up`).
* A dedicated, one-shot **migration runner** service/step that executes
  `alembic upgrade head` and exits non-zero on failure — `backend`/
  `worker` must depend on its successful completion (`condition:
  service_completed_successfully`), never start against an unmigrated
  schema, and never race each other to apply migrations concurrently.
* An explicit, opt-in **seed** step (compose `profiles: ["seed"]` or an
  equivalent one-shot invocation) — never run automatically on every
  startup unless a test-environment-only setting explicitly enables it.
* `backend` — same production-mode image/command already in use today
  (no reload), pointed at the test-environment Postgres/keys/transport
  config.
* `worker` — same image, `python -m app.worker`, always started (not
  opt-in) in this topology, since a usable internal test environment
  needs reminders/notifications to actually process.
* `frontend` — same production build already in use today.
* **No reverse proxy is added in this initialization task's design by
  default** — same-origin-by-port (`localhost:3000` frontend,
  `localhost:8000` backend API, matching the existing dev pattern
  exactly) is the preferred baseline, since it needs zero new CORS
  configuration and the existing `SameSite=Lax` cookie behavior already
  works for it. A reverse proxy is **optional follow-up scope**, needed
  only if a genuine private-LAN multi-host requirement emerges (see
  "Network exposure" below) — it must not be added speculatively.
* Capture transport only (`NOTIFICATION_TRANSPORT_MODE=development_capture`,
  unchanged from today).

## 13. Development vs internal test vs production

* **Development** (unchanged): the existing local developer workflow —
  `docker compose up` (no new file), optionally with source reload for
  local iteration, `environment=development`,
  `development_identity_enabled` may be `true`. Not an acceptance
  environment; not touched by this task.
* **Internal test/staging** (this task): reproducible,
  production-mode builds (already true for both images today), no
  source bind mounts, no hot reload, its own named persistent Postgres
  volume, migration-runner-gated startup, worker always running,
  deterministic synthetic seed data, real login flow
  (`development_identity_enabled=false`), `environment=test` (see the
  identified `_validate_cookie_security` gap in "Current runtime
  architecture" — this task's implementation must resolve it so `test`
  is a valid, documented, non-development environment value), capture
  transport, documented reset procedure, internal-test banner.
* **Production**: explicitly out of scope. Nothing in this task creates,
  documents, or references a production deployment target.

This environment must never be labeled or described as "production" in
any documentation, banner, or configuration comment.

## 14. Configuration strategy

* `.env.example` stays placeholder-only (already true today — no change
  needed to its existing values' shape).
* A **new**, separate template file (e.g. `.env.test-environment.example`)
  for the internal test environment, following the exact same
  "placeholder + comment" convention already established in
  `.env.example` — never real secrets, never committed as a live `.env`.
* Required settings validated at startup (extending, not replacing,
  existing `Settings` validators): `environment=test`,
  `session_cookie_secure` consistent with the plain-HTTP-localhost
  reality of this environment (see the gap above — this is the specific
  validator change this task's implementation must make),
  `development_identity_enabled=false`, `notification_transport_mode=
  development_capture`, `notification_provider_enabled=false`, seed-mode
  toggle (a new setting, e.g. `seed_enabled`, defaulting to `false`,
  refusing to run whenever `environment` is not `test`/`development`),
  deterministic `NEXT_PUBLIC_API_BASE_URL` matching the chosen topology,
  the three existing key-pair placeholders (patient identifier,
  notification destination) using the already-accepted
  `environment in ("development", "test")` insecure-default path — no
  change needed there, only confirmation it applies to `test` too (it
  already does, per direct inspection of
  `resolve_patient_identifier_keys`/`resolve_notification_destination_keys`).
* No real `.env` is created or committed by this task or by its future
  implementation session — only the example/template file(s).

## 15. Docker Compose design

A new compose file layered on top of the existing `docker-compose.yml`
(via `-f docker-compose.yml -f docker-compose.test-env.yml`, or a fully
self-contained file — the implementation session decides based on
whichever keeps service definitions least duplicated), adding: a
migration-runner one-shot service, a seed one-shot service/profile, a
worker healthcheck, a frontend healthcheck, a distinct named Postgres
volume, and internal-test-specific environment values. It must not
change the semantics of the existing plain `docker compose up` developer
workflow, and must not silently reuse the developer's own
`postgres-data` volume.

## 16. Startup orchestration

One documented command (exact invocation decided and validated during
implementation, e.g. `docker compose -f docker-compose.yml -f
docker-compose.test-env.yml up --build`). Startup order, enforced via
Compose `depends_on`/`condition` (never `sleep`-based):

1. Postgres becomes healthy (`pg_isready`).
2. The migration-runner service runs `alembic upgrade head` to
   completion (exit 0) before anything downstream starts.
3. The seed step runs only if explicitly requested (a separate profile
   or one-shot invocation — never implicit).
4. `backend` starts (depends on migration-runner's successful
   completion, not merely Postgres health).
5. `worker` starts (same dependency).
6. `frontend` starts.
7. Health checks (backend `/ready`, worker heartbeat, frontend
   reachability) turn green.

## 17. Migration runner

A dedicated one-shot service/step (same backend image, different
command: `alembic upgrade head`), requirements: exits non-zero on any
failure; current expected resulting head is `7c4a9f2e1d63`; `backend`/
`worker` must not start until it exits 0 (`condition:
service_completed_successfully`); safe to re-run (Alembic's own
idempotent "already at head" behavior covers this — no custom
idempotency wrapper is needed); never runs `alembic downgrade`
automatically; logs contain no secrets (no `DATABASE_URL` password
printed — Alembic's own default logging does not print the connection
string, but the implementation must confirm this holds and redact if
not); clear success/failure signal in its own exit code and log output.
Exactly one migration-runner invocation gates startup — concurrent,
uncoordinated migration attempts by multiple `backend`/`worker` replicas
are not part of this topology (this environment runs exactly one replica
of each service).

## 18. Database persistence

The internal test environment's Postgres uses a **named, persistent**
volume, distinct from the developer's own `postgres-data` and from the
disposable `postgres-test` (`tmpfs`, never persists) used by the
integration test suite — three genuinely separate storage identities
must never collide. Documented operations (in the tester guide/runbook):
start, stop, restart-preserving-data, explicit reset (destructive,
requires an explicit confirmation flag — see "Reset safety"), remove
volume, inspect via `psql`, backup, restore.

## 19. Seed command

A CLI entrypoint (e.g. `python -m app.seed`, mirroring the existing
`python -m app.worker` precedent) or a dedicated one-shot compose
service/profile — never a public, unauthenticated API endpoint (see
"API/seed safety"). Requirements: idempotent (safe to invoke repeatedly
without duplicating or erroring on already-seeded data — using the same
deterministic-identifier + upsert/`ON CONFLICT DO NOTHING` pattern this
codebase already establishes for outbox idempotency); refuses to run
whenever `settings.environment` is not `test`/`development` (fail
closed, mirroring the `development_identity_enabled`/key-placeholder
validators' own environment-gating pattern); wraps all inserts in one
transaction so a failure never leaves partial synthetic data; produces
deterministic identifiers/values (fixed UUIDs or a fixed deterministic
generation seed) so tests/E2E scenarios can rely on exact values; never
touches or requires any real PII; every synthetic value is unambiguously
fake (see "Synthetic seed data").

## 20. Synthetic seed data

Minimum seeded entities, using only existing models:

* One primary test `Tenant` (e.g. slug `internal-test-clinic`) plus one
  second `Tenant` used **exclusively** for the tenant-isolation E2E
  scenario (never referenced by any other scenario, so a leak would be
  unambiguous).
* One `TenantMembership` + real `UserAccount` (MED-004 password-based
  account, not a dev-identity-only stub) per `MembershipRole` value
  (`OWNER`, `MANAGER`, `OPERATOR`, `CONTENT_EDITOR`, `AUDITOR`) in the
  primary tenant, plus a minimal one-`OWNER` membership in the second
  tenant for the isolation scenario.
* Staff/provider records, rooms, service types, and provider
  availability (MED-005) sufficient to book at least one conflict-free
  appointment per test scenario.
* `Patient` records (MED-006) with synthetic-only contact fields, and
  their `PatientCommunicationPreference` rows.
* `Appointment` rows spanning every relevant `AppointmentStatus`
  (`SCHEDULED`, `CONFIRMED`, `CANCELLED`, `COMPLETED`, `NO_SHOW`),
  including at least one already-rescheduled example so reminder
  invalidation history is visible.
* `TenantNotificationSettings` (defaults, per tenant),
  `AppointmentReminderRule` rows, `NotificationTemplate` rows (or
  reliance on the built-in default templates — implementation decides),
  and at least one already-`SENT`/captured `NotificationMessage` per
  channel so "capture notification" inspection has something to show
  immediately after seeding.
* At least one deliberately-archived/edge-case example (e.g. an
  `ARCHIVED` patient, a `CANCELLED` appointment with reminder
  invalidation history) to exercise history/audit views meaningfully.

No real ЕГН/ЛНЧ/phone/email — every value uses reserved/example
namespaces (`example.invalid`/`example.com` email domains, clearly
fake phone number ranges, clearly fake national-identifier-shaped but
never-real values) and is documented as synthetic in the tester guide.

## 21. Test accounts

Real MED-004 password-authenticated accounts (never the dev-identity
bypass), created exclusively by the seed process, never hardcoded into
application source. Passwords are forced-safe synthetic values,
overridable via environment variables the seed process reads (so a
tester can rotate them without touching source), never logged, never
written to any committed file, and documented (account emails + a
pointer to how the password is supplied, never the password itself
verbatim in a committed file — an environment-variable pointer is
sufficient) in the tester guide.

## 22. Health checks

Extends the existing `/health` (liveness, unchanged) and `/ready`
(existing db/redis/qdrant checks, extended with a new migration-head
check comparing the database's current Alembic version against
`7c4a9f2e1d63`) — never returning secrets, connection strings, stack
traces, detailed internal topology, or PII in the response body.
Frontend reachability is checked via a plain HTTP `GET` against its
root route returning 200. No reverse-proxy health check is needed in
the no-proxy baseline topology (see "Environment topology").

## 23. Worker health

A lightweight worker heartbeat: the simplest option consistent with "no
schema change unless proven necessary" (see "Migration policy") is a
periodic structured-log heartbeat line the smoke test/operational status
view can tail, or — only if implementation proves a persisted signal is
genuinely required for the smoke test to work reliably — a single
heartbeat timestamp row/table justified under "Migration policy"'s
narrow exception. No unauthenticated HTTP endpoint that can control or
restart the worker is added. The heartbeat must indicate: process alive,
database reachable, polling loop actively executing claim cycles — never
secrets or PII.

## 24. Smoke tests

One executable script (e.g. `scripts/smoke-test.ps1`/`.sh` or a small
Python script under `backend/scripts/`), runnable immediately after
startup, checking in order: frontend responds; backend `/ready` is
`"ok"`; database is at migration head; login succeeds with a seeded
test account; tenant context resolves; `GET /api/v1/patients` succeeds;
`GET /api/v1/appointments` succeeds; `GET /api/v1/notification-settings`
succeeds; the worker/capture-transport path shows at least one captured
notification; logout succeeds. Uses only synthetic seeded accounts,
contains no real secret, exits non-zero on the first failing step,
prints which step failed, never mutates data outside a clearly
namespaced synthetic scope (or cleans up anything it creates), and never
touches the normal developer database.

## 25. E2E strategy

No E2E framework exists in `frontend/package.json` today. **Playwright**
is selected (the only new frontend dependency this task adds, and only
a devDependency — no production bundle impact), since it is the
de facto standard for a Next.js app, needs no separate browser-driver
installation ceremony beyond its own bundled installer, and integrates
cleanly with `npm run` scripts alongside the existing `check:*` policy
scripts. The suite stays deliberately small and high-value (see
"Core E2E scenario"/"Role scenarios"/"Tenant-isolation scenario") — this
is explicitly not a comprehensive UI regression suite. It runs against
the real, already-running test compose stack (never a mocked backend),
uses stable selectors (`data-testid` attributes added only where a
scenario genuinely needs them — no speculative blanket instrumentation),
and uses deterministic seeded dates/data, never wall-clock-fragile
`minutes_ahead`-style windows or arbitrary `sleep`s (mirroring the
backend integration suite's own documented anti-flakiness precedent for
appointment scheduling).

## 26. Core E2E scenario

Deterministic happy path, using seeded data: log in as the seeded
`OWNER`; resolve tenant context; create a staff/provider record; create
a patient; search for that patient; create an appointment; confirm it;
view it on the calendar; reschedule it; confirm the old reminder is
invalidated and a new one materializes (verified via the notification
history view, not a raw DB query, to prove the UI surfaces this
correctly); cancel a separate seeded appointment; view notification
history; log out.

## 27. Role scenarios

Backend-enforced authorization is verified per role, not merely hidden
UI elements (a direct API call with the seeded role's session must
itself be rejected where policy requires it):

* **OWNER** — full settings and operational access.
* **MANAGER** — operational administration, matching MED-007's
  `NOTIFICATION_SETTINGS_WRITE_ROLES`/`CALENDAR_WRITE_ROLES`-equivalent
  scope.
* **OPERATOR** — appointment/patient operations; no notification-
  settings/reminder-rule write access (per the existing MED-007
  authorization matrix); no privileged settings beyond that policy.
* **CONTENT_EDITOR** — template read/write only (per MED-007); the API
  itself, not just the UI, rejects any attempt to read patient PII or
  notification history.
* **AUDITOR** — read-only, masked destinations, no rendered notification
  body (per MED-007's `NOTIFICATION_BODY_VISIBLE_ROLES` exclusion); any
  mutating call is rejected by the backend.

## 28. Tenant-isolation scenario

Using the second seeded tenant: a user authenticated against tenant A's
context cannot see tenant B's patients, appointments, or notification
history through the UI; a direct API call substituting a tenant-B
resource ID while authenticated against tenant A returns the same
tenant-safe `404` (never `403`, matching the existing IDOR-prevention
convention already proven throughout MED-002 through MED-007) the
backend already enforces; no tenant-B data appears in any tenant-A
frontend state (network tab / rendered DOM).

## 29. Internal test banner

A frontend banner reading exactly `INTERNAL TEST ENVIRONMENT`, rendered
only when a build-time/runtime configuration flag identifies the
environment as the internal test one (never inferred from
`NODE_ENV=production`, since the frontend's production build is used in
this environment on purpose — the flag must be an explicit, separate
signal, e.g. a `NEXT_PUBLIC_ENVIRONMENT_NAME` value the test-environment
compose file sets and the real deployment target — whenever one exists
in the future — would not set). Contains no secret, no internal
topology detail beyond the environment name itself.

## 30. Test-data warning

A short, visible warning on the patient-creation form specifically (not
every form) reading approximately: "Use only fictional information here
— do not enter real names, national identifiers, phone numbers, or email
addresses." Gated by the same environment flag as the banner above —
never shown in a hypothetical production build.

## 31. Tester guide

A new document, `docs/internal-testing.md`, covering: prerequisites
(Docker/Compose version); the exact startup command; the browser URL;
the seeded test accounts (emails + how their passwords are supplied, per
"Test accounts"); the role matrix (linking to the existing MED-007
authorization matrix rather than duplicating it verbatim); the reset
procedure; known limitations (explicitly listing every "Non-goals" item
relevant to a tester's expectations); an acceptance checklist (see next
section); how to report a defect (severity model reference); where
captured notifications are visible in the UI; how to inspect logs
safely (`docker compose logs <service>`, with a reminder of what must
never appear in them); how to stop the environment; how to preserve vs.
reset data. No real secret appears anywhere in this document.

## 32. Acceptance checklist

A concrete PASS/FAIL checklist (living in the tester guide), covering at
minimum: login; tenant selection; staff creation; patient creation;
appointment creation; calendar view; reschedule; cancel; notification
history; communication preferences; role-based restriction (per role);
audit-visible history for `AUDITOR`; data survives a `docker compose
restart`; backup produced and restored successfully; browser refresh
preserves session; session-expiry behavior is graceful; an invalid/
missing CSRF token is rejected with a controlled error (never a raw
500); a stale-version (optimistic-lock) conflict on reschedule/edit is
surfaced as a controlled, actionable error, never a raw 500 or blank
screen.

## 33. Defect severity model

* **Blocker** — the system cannot start; login is impossible; the
  migration runner fails; data corruption occurs; a cross-tenant data
  leak occurs; a secret is exposed (logs, API response, frontend
  bundle, or committed file).
* **Critical** — a core patient/appointment flow is broken; a role
  authorization bypass exists; the notification worker corrupts
  message/outbox state; a persistent 5xx occurs on any core-flow
  endpoint.
* **Major** — an important feature is broken but has a workaround; an
  incorrect status/history value is displayed; a serious usability
  blocker exists that does not meet the Critical bar.
* **Minor** — a visual/text issue or a non-blocking usability defect.

**Definition of Done requires zero open Blocker and zero open Critical
defects.** Major defects must be explicitly triaged (fixed, or
explicitly deferred with a documented reason); Minor defects are
documented as known limitations, never silently ignored, but are not a
merge blocker.

## 34. UX stabilization

Scope is limited to genuinely broken states surfaced while proving out
this environment — never a general visual redesign:

* useful empty states (e.g. "no patients yet") instead of blank areas;
* visible loading states for any request that can take a perceptible
  amount of time;
* controlled, human-readable error messages for stale-version conflicts,
  session expiry, missing/invalid CSRF, and API-unavailable/network
  errors — never a raw stack trace or an unhandled promise rejection in
  the browser console;
* a visible (non-crashing) indication if the notification worker
  appears unavailable (derived from the worker-heartbeat signal), not a
  blank screen;
* no PII ever printed to the browser console.

## 35. Backup

A reproducible `pg_dump`-based backup command/script targeting the
internal test environment's Postgres specifically (never the developer's
own `postgres`/`postgres-test` services). Requirements: timestamped
output filename; no credentials embedded in the filename or printed to
its own log output; output written to a directory excluded from version
control (added to `.gitignore`) and never inside a path Git already
tracks; clear success/failure exit code; documented as internal-test-only
in the tester guide/runbook, never presented as a production backup
strategy.

## 36. Restore test

A documented, executable restore procedure validated end-to-end during
implementation: create a backup; provision a fresh, empty test-only
database/volume; restore into it; confirm the restored database reports
the same Alembic head (`7c4a9f2e1d63`); confirm a seeded test account can
log in; confirm previously-seeded patient/appointment/notification-
history data is present and intact. Must never run against the normal
developer database, ever, even by accident — the restore script must
positively identify its target as the internal test environment's own
database name before proceeding (mirroring `backend/tests/db_safety.py`'s
own "positively identify the target before any destructive action" — see
`assert_safe_test_database_url`) precedent, not merely assume the caller
passed the right connection string.

## 37. Logging

Structured logs for backend, worker, the migration runner, and the seed
process (the frontend/production server's own stdout logging is
sufficient — no new frontend logging infrastructure is added). Logs must
never contain: passwords; session cookie values; CSRF tokens; encryption
keys; raw national identifiers; raw phone/email values; rendered
notification subject/body; full database connection URLs (only a
redacted host/database name, if logged at all). Correlation/request IDs
are reused if the existing audit infrastructure
(`app.core.audit.AuditEvent.correlation_id`) already provides one for a
given request path — this task does not invent a new, separate
correlation-ID mechanism if one already exists for the code path in
question.

## 38. Operational status

A minimal authenticated (or otherwise non-public) operational overview —
either a small backend endpoint or a section of the tester guide/runbook
— surfacing: per-service health (from `/ready`), current migration head,
worker heartbeat freshness, `notification_transport_mode` (confirming
`development_capture`), the running application's git commit SHA/version
string, and the environment name (`test`). Never exposed without
authentication beyond the existing safe `/health`/`/ready` summaries,
and never containing secrets or PII.

## 39. Security boundary

Explicit requirements for this environment: synthetic data only; a
visible `INTERNAL TEST` banner (see above); no production credentials of
any kind; no import of real patient data, ever; no internet exposure by
default (see "Network exposure"); explicit trusted-origin configuration
matching the chosen topology; safe cookies (`SameSite=Lax`, `HttpOnly`,
and a `Secure` value consistent with the plain-HTTP-localhost reality of
this environment, per the `_validate_cookie_security` fix in
"Configuration strategy"); CSRF protection active and unchanged from
today; no debug mode; no backend reload; full role enforcement and
tenant isolation exactly as already implemented in MED-002 through
MED-007 (this task adds no new authorization logic, it only proves the
existing logic end-to-end); encrypted sensitive fields exactly as
already implemented (MED-006 identifiers, MED-007 destinations); masked
frontend views exactly as already implemented; no PII in logs; no
secrets baked into any Docker image layer; no secret in the frontend
JavaScript bundle; no default production notification provider — capture
transport only.

## 40. Network exposure

Two supported modes, to be chosen by whoever runs the environment (this
task documents both, implements the localhost-default, and does not
implement the LAN mode unless a genuine concrete need is confirmed
during implementation):

* **Localhost mode (default)** — services bind to `127.0.0.1`/
  `localhost` only, matching the existing `docker-compose.yml` port
  publishing convention (`"8000:8000"` style, which Docker Desktop
  already scopes to the host by default on the platforms this repository
  targets); accessible only from the host machine.
* **Private-LAN mode (documented, optional follow-up)** — an explicit
  bind address, a documented firewall requirement, no public internet
  exposure under any circumstance, a known hostname/IP, a corresponding
  trusted-origin update, and a noted preference for HTTPS if a genuine
  multi-person LAN testing need ever requires it (deferred — see
  "Follow-up scope").

Ports must never bind to `0.0.0.0` by default without an explicit,
documented decision to enter private-LAN mode.

## 41. Reset safety

The reset command is **destructive by design** and therefore must:
require an explicit environment check (refuses to run unless it can
positively confirm its target is the internal test environment's own,
specifically-named database — never inferred from a generic-looking
connection string alone, mirroring `assert_safe_test_database_url`'s own
precedent); require an exact, hardcoded expected database name match;
require an explicit confirmation flag (e.g. `--confirm-reset-test-data`)
with no default that silently proceeds; refuse outright whenever
`settings.environment` is not `test`/`development`; never perform a
wildcard volume deletion (targets exactly the named test-environment
volume, never a glob). Reset never runs as part of normal startup.

## 42. API/seed safety

The seed process is a CLI/one-shot service invocation, **never** a
public or authenticated HTTP API endpoint — there is no `/seed` route
of any kind, mirroring the existing precedent that this codebase never
exposes a destructive/bulk operation through an ordinary API surface.

## 43. Migration policy

**No new business-domain migration is required by default.** Current
Alembic head remains `7c4a9f2e1d63` unless implementation discovers a
concrete, narrow operational need — specifically, only if the worker
heartbeat mechanism (see "Worker health") genuinely cannot be satisfied
by a structured-log line alone and a persisted heartbeat row proves
necessary. If — and only if — that narrow case is proven true during
implementation: the new migration's `down_revision` must be
`7c4a9f2e1d63`; it must add no columns/tables outside that single
narrow operational concern; it must not touch any MED-002–MED-007
business table; a downgrade path must exist. **This initialization
task itself creates no migration.**

## 44. Unit tests

Future implementation adds unit tests for: environment-config validation
(the new/updated `_validate_cookie_security` behavior for `environment=
"test"`, the new `seed_enabled` gating logic); production-mode seed
refusal (seed process raises/refuses when `environment` is not
`test`/`development`); the synthetic-data generator's determinism
(same seed invocation produces the same identifiers); idempotent seed
behavior (a second invocation does not create duplicates or raise);
the internal-test-banner/test-data-warning configuration flag's
resolution logic; the `/ready` migration-head check's redaction (no
connection string in the response); the worker-heartbeat status
resolution logic; reset-command safety-check logic (refusing an
unexpected database name/missing confirmation flag); backup-filename
safety (no credential leakage into the generated filename); trusted-
origin/config generation for the chosen topology; log-sanitization
helpers (no secret ever reaches a log call unredacted).

## 45. Integration tests

Future implementation adds integration tests (against the existing
disposable `postgres-test` workflow, never the internal test
environment's own persistent database) for: the new compose file's
config validity (`docker compose -f ... config`, mirroring the existing
`docker-compose-config`/`docker-compose-test-profile-config` quality
gates); the migration-runner job succeeding, and succeeding again on
repeat invocation; the seed process succeeding, and succeeding again
idempotently without duplication; all five roles' accounts being created
correctly; the two seeded tenants being genuinely isolated at the data
layer; seeded patient/appointment relationships resolving correctly;
backend readiness reflecting true dependency state; worker heartbeat
freshness; the capture transport recording at least one message;
restart-preserving-data behavior (stop/start without volume removal
retains rows); the explicit reset procedure actually clearing data only
when correctly invoked; production-mode seed refusal (a simulated
`environment="production"`-equivalent Settings instance is rejected);
invalid-config startup failure (a deliberately broken required setting
causes a clear, immediate failure, never a silent degraded start);
health-endpoint responses containing no secrets; a full backup-then-
restore cycle, followed by a post-restore login and data-presence
verification.

## 46. E2E tests

Future implementation adds a small Playwright suite covering exactly:
the core OWNER flow (see "Core E2E scenario"); the OPERATOR flow
boundary; the CONTENT_EDITOR restricted flow; the AUDITOR restricted
flow; the tenant-isolation scenario; a deliberately-induced stale-version
conflict surfaced correctly in the UI; session-expiry/re-login recovery;
the notification-capture flow being visible in the notification-history
UI; a restart-preserves-data check performed at the UI level (not just
the API level) for at least the core scenario's data. Uses stable
selectors and deterministic seeded data/dates — never arbitrary
`sleep()`, only Playwright's own deterministic wait primitives against
real state changes.

## 47. Smoke tests

A single command, runnable immediately after the stack reports healthy,
producing a concise PASS/FAIL report per step (see "Smoke tests" under
"Automated smoke test" above for the exact step list), the failing
step's name and HTTP status where relevant, never a secret/body dump,
and a non-zero process exit code on any failure.

## 48. Documentation

Future implementation updates: `README.md` (a new "Internal test
environment" section, distinct from the existing "local testing"
sections for each domain); `ARCHITECTURE.md` (a new section documenting
the test-environment topology, migration-runner, seed process, and
worker-heartbeat design — following this repository's established
"implemented — see ..." cross-reference convention in the "Planned
modules" table is not required here, since MED-008 is infrastructure,
not a new module row); `SECURITY.md` (the internal-test-environment
threat-model section: banner, synthetic-data-only guarantee, network-
exposure defaults, reset/backup safety controls); `.env.example` (no
change expected — only the new, separate test-environment template file
is added); the new `docs/internal-testing.md` tester guide; a backup/
restore section (may live in the tester guide or a separate
`docs/`-scoped runbook — implementation decides, but it must exist and
be discoverable from the tester guide); an operational runbook covering
startup/stop/restart/reset/seed/migrations/backup/restore/log-inspection;
E2E test instructions (how to run the Playwright suite locally against
the test compose stack).

## 49. Quality gates

Future MED-008 implementation must keep passing, unmodified in count or
deletion:

* 255 backend unit tests;
* 558 backend integration tests;
* 813 backend tests total;
* 59 frontend focused checks.

No test is deleted, skipped, or `xfail`-marked to hide a regression. The
implementation session may **add** to these counts (new unit/integration
tests per "Unit tests"/"Integration tests" above) but must not reduce
them.

## 50. Additional MED-008 gates

Definition of Done additionally requires: all 12 existing
`.ai-workflow/scripts/run-tests.ps1` quality gates PASS (unchanged);
the new test-environment compose config PASS (`docker compose -f ...
config`); the test-environment stack's images build successfully;
the migration-runner job PASS; the seed job PASS (and its idempotent
re-run PASS); backend readiness PASS; worker health PASS; frontend
health PASS; the smoke-test script PASS; the Playwright E2E suite PASS;
restart-persistence PASS; the backup/restore cycle PASS; production-mode
seed refusal PASS; no secret-scan findings in any new script/config/doc
this task adds; no real PII anywhere in seed fixtures/E2E fixtures;
the normal developer database left unchanged; `.env` left unchanged;
generated `reports/` left uncommitted.

## 51. Codex review

Future implementation uses the existing Incremental review tooling
(`.ai-workflow/scripts/run-review.ps1 -Incremental`), with:

* baseline: this task's own initialization commit (recorded exactly once
  it exists — see "Commit" below);
* target: the final MED-008 implementation HEAD.

The review packet must include: this `task.md`; the new/changed compose
file(s); both Dockerfiles if changed; the migration-runner/seed/smoke/
backup/restore scripts; the health-check changes; the Playwright E2E
suite; the frontend banner/warning components; the new configuration/
settings changes; `ARCHITECTURE.md`/`SECURITY.md`/`README.md`/the new
tester-guide document; compact quality evidence; compact E2E-run
evidence; compact backup/restore-run evidence. Required outcomes:
`ValidateProvenance` PASS; `ValidateDiffCollection` PASS;
`ValidateCompactEvidence` PASS; literal-path safety PASS; changed-file
completeness PASS (no Tier 0/1 omission); packet under the configured
budget; a completed Codex verdict of `APPROVED` with `0` findings. A
`CHANGES_REQUIRED` verdict means the implementation session stops and
reports findings verbatim — it does not attempt an automatic second
repair beyond the existing two-attempt repair-loop policy already
established project-wide (`.ai-workflow/config.json`
`maxRepairAttempts: 2`).

## 52. Acceptance criteria

* The test environment starts with one documented command.
* The database reaches migration head `7c4a9f2e1d63` (or a
  narrowly-justified successor, per "Migration policy") before backend/
  worker start.
* Backend reports ready; frontend is reachable; the worker is active and
  its heartbeat is fresh; the capture transport is active.
* Synthetic seed data exists: the primary tenant, the isolation-only
  second tenant, one real account per role, and the domain data listed
  in "Synthetic seed data".
* The core OWNER E2E scenario passes; OPERATOR/CONTENT_EDITOR/AUDITOR
  role-boundary scenarios pass (backend-enforced); the tenant-isolation
  scenario passes.
* Patient creation, the full appointment lifecycle (create/confirm/
  reschedule/cancel/complete/no-show), notification history, and stale-
  reminder-after-reschedule behavior all work as already implemented and
  are demonstrably visible through the UI.
* Restarting the stack (without volume removal) preserves data; the
  explicit reset procedure works and is safely gated; backup and restore
  both succeed and are verified end-to-end.
* Health checks, the smoke-test script, and the Playwright E2E suite all
  pass.
* No real PII, no real notification provider, no production secret
  anywhere in this task's output; no public internet exposure by
  default.
* All quality gates (existing 12 plus the new MED-008-specific ones)
  pass; Codex review reaches `APPROVED` with 0 findings; `reports/`
  stays uncommitted; `.env` stays unchanged; the normal developer
  database stays unchanged; no production deploy occurs at any point.

## 53. Definition of Done

MED-008 is complete only when all of the following exist and pass
together: the test/staging compose topology; production-mode frontend
build (already true, confirmed unchanged); backend without reload
(already true, confirmed unchanged); the notification worker running;
the migration runner; environment-configuration validation (including
the resolved `_validate_cookie_security`/`test`-environment gap);
the synthetic seed command; the documented test accounts; the two
seeded tenants; health/readiness checks (including the migration-head
check); worker heartbeat; a working capture-notification inspection
path; the internal-test banner; the test-data warning; the smoke-test
command; the Playwright E2E suite; the tester guide; the operational
runbook; the reset procedure; the backup procedure; the verified
restore test; the security-boundary documentation; zero open Blocker
defects; zero open Critical defects; all quality gates passing; Codex
`APPROVED` with 0 findings; no `reports/` committed; no secrets
committed; no real PII anywhere; no production deployment performed at
any point.

## 54. Implementation sequence

1. Inspect the current Docker/runtime architecture in detail (confirm
   the facts recorded in "Current runtime architecture" still hold at
   implementation time).
2. Finalize the test-environment topology decision (confirm no-proxy
   same-origin-by-port baseline remains sufficient; only add a reverse
   proxy if a concrete blocker is found).
3. Define and implement the environment configuration/safety controls,
   including the `_validate_cookie_security` fix for `environment=
   "test"` and the new `seed_enabled` setting.
4. Implement the test compose stack (new compose file, migration-runner
   service, seed profile, worker healthcheck, frontend healthcheck,
   named test-environment Postgres volume).
5. Implement the migration runner and confirm gated startup ordering.
6. Implement backend/worker/frontend health checks (migration-head
   check extension, worker heartbeat, frontend reachability check).
7. Implement the explicit seed CLI/service.
8. Implement the synthetic tenant/user/domain seed data described above.
9. Implement/confirm the capture-notification inspection workflow in
   the frontend (likely already sufficient via MED-007's existing
   notification-history panel — confirm, extend only if a genuine gap
   is found).
10. Implement the internal-test banner and the patient-creation
    test-data warning.
11. Implement the smoke-test script.
12. Add the Playwright E2E framework and harness (config, fixtures,
    seeded-data helpers).
13. Implement the core OWNER E2E scenario.
14. Implement the role E2E scenarios (OPERATOR/CONTENT_EDITOR/AUDITOR).
15. Implement the tenant-isolation E2E scenario.
16. Implement/verify the restart-persistence behavior and its test.
17. Implement the reset procedure and its safety checks.
18. Implement the backup script.
19. Implement and validate the restore procedure end-to-end.
20. Add/confirm logging redaction and security-relevant unit tests.
21. Update documentation (`README.md`, `ARCHITECTURE.md`, `SECURITY.md`,
    the new tester guide, the operational runbook).
22. Run the focused/affected backend and frontend tests.
23. Run the full test stack via the one-command startup.
24. Run the smoke tests.
25. Run the Playwright E2E suite.
26. Run the backup/restore test.
27. Run the full existing quality gates
    (`.ai-workflow/scripts/run-tests.ps1`) plus the new MED-008-specific
    gates.
28. Run the incremental Codex review (baseline = this task's
    initialization commit).
29. If Codex returns `CHANGES_REQUIRED`, fix only through a separately
    authorized repair cycle — never a same-session silent second
    attempt beyond the project's existing repair-loop policy.
30. Stop before push — wait for a separate, explicit instruction.

## 55. Explicit exclusions (not part of this task)

A reverse proxy (unless a concrete blocker is found during
implementation — see "Network exposure"); production TLS; a CI/CD
pipeline (`.github/workflows` or equivalent); a persisted worker-
heartbeat migration (unless the narrow exception in "Migration policy"
is proven necessary); any real provider integration of any kind; any
new patient-facing feature; any new membership role; any new `Clinic`-
like entity; a comprehensive/exhaustive UI regression suite (the E2E
suite stays deliberately small and high-value); load/performance testing
at any meaningful scale; a production monitoring/observability platform;
private-LAN network exposure (documented only, not implemented, unless
a genuine concrete need is confirmed during implementation).

## 56. Follow-up scope

A reverse proxy and private-LAN exposure mode, if a genuine multi-tester
concurrent-access need emerges; a lightweight CI pipeline running the
existing quality gates on every push (a separate, explicitly-scoped
future task, not silently added here); a persisted worker-heartbeat
table if a future need makes a structured-log heartbeat insufficient;
expanding the Playwright suite if a specific regression recurs that the
current minimal set would have caught; a real production deployment
task, entirely separate from and gated behind this internal test
environment succeeding.
