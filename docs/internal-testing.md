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

**Every command below passes `--env-file .env.test-environment` to
`docker compose` explicitly** (MED-008 repair cycle, Codex tooling
finding: Docker Compose only auto-loads a plain `.env`, never a
differently-named file — a prior version of this guide told you to
create `.env.test-environment` but no shown command actually read it,
so following the guide exactly left every value silently unset). Every
script below (`run-reset-test-environment.ps1`,
`run-backup-test-environment.ps1`, `run-restore-test-environment.ps1`)
also accepts its own `-EnvFile <path>` parameter (default
`.env.test-environment`) and refuses outright, before touching anything,
if the resolved file does not exist. Never use the real `.env` for this
environment.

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
(an already-existing account's password is never reset by a
reconciliation run — this is deliberate, not a gap: `seed()` only ever
creates what is missing, never mutates a field on a row that already
exists. Reset the environment first if you need to change an in-use
password; see "Resetting" below). Cleanup: unset the variables in your
shell, or delete your local `.env.test-environment` file, when you are
done — nothing reads them outside this environment.

## Startup

From the repository root, with `.env.test-environment` created and every
`SEED_*_PASSWORD` filled in (see above):

```
docker compose --env-file .env.test-environment -f docker-compose.yml -f docker-compose.test-env.yml --profile worker up --build
```

If you instead prefer to export the six `SEED_*_PASSWORD` variables in
your own shell (never committed either way), that still works —
`--env-file` values never override an already-exported shell variable
for the same name, Compose's own documented precedence.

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

The environment starts with an empty (but migrated) database. With
`.env.test-environment` filled in (see above — Compose itself refuses to
start this service and names the missing variable if any are unset),
seed it explicitly:

```
docker compose --env-file .env.test-environment -f docker-compose.yml -f docker-compose.test-env.yml --profile seed run --build --rm seed
```

`--build` is required here specifically (MED-008 repair cycle, Codex
finding) — `docker compose run` never rebuilds an image on its own, and
the `seed` service's profile is never active during the plain `up
--build` startup command above, so its image would otherwise silently
stay stale (built once, long ago) even after `backend`/`worker` are
rebuilt with current code — a code change to `app.seed` could then run
invisibly against an old copy with no error or warning at all.

This reconciles the dataset rather than checking a single marker (MED-008
repair cycle, Codex finding): every managed tenant, account, membership,
scheduling record, patient, and appointment is checked and created
independently by a stable natural key. Rerunning it prints one of three
statuses:

- `seeded` — the database was empty; the entire dataset was created for
  the first time.
- `reconciled` — at least one managed entity was missing (e.g. the
  isolation tenant, or one role account, was deleted) and has now been
  repaired, without touching anything that already existed correctly.
- `already_seeded` — every managed entity was already present; nothing
  was created.

**Atomic end-to-end** (Codex repair finding, MED-008 repair cycle 6): a
single run either creates/repairs the entire dataset, or - if anything
fails partway through, at any point, including mid-patient or
mid-appointment - leaves the database exactly as it was before that run
started. There is no partially-seeded state a failed run can leave
behind; simply rerun it. This is implemented without touching normal
production API behavior: `PatientService.create` and
`AppointmentService.create`/`confirm`/`cancel`/`complete`/`no_show`
accept an internal-only `commit=False` argument (default `True`,
unchanged for every real API route) that `app.seed` alone uses, so the
seed's own single commit/rollback is the only transaction boundary for
the whole run.

**Collision-proof managed appointment fixture identity** (MED-008 repair
cycle, Codex finding): each seeded patient's ONE designated appointment
fixture is identified by an explicit, deterministic UUIDv5 - derived
from a fixed internal namespace constant plus `"<tenant-slug>:<fixture-
key>"` (e.g. `"internal-test-clinic:boyan-confirmed"`) - never a
heuristic composite of (patient, room, service type). The earlier
(room, service type)-based identity could be satisfied by an ordinary
appointment created through the real UI for the same seeded patient
that happened to reuse the same seeded room/service pair (e.g. an
operator testing "book with a different provider" by hand), causing a
reseed to mistake that manual record for the managed fixture. A
deterministic UUID cannot be produced by the normal create flow (the
public API never accepts an appointment id - only `app.seed` derives
and passes one internally), so no manually or UI-created appointment -
regardless of how closely it resembles the fixture (same patient, room,
service, time, even the same status) - can ever be mistaken for it. The
fixture keys currently in use: `ana-scheduled`, `boyan-confirmed`,
`vesela-cancelled`, `georgi-completed`, `dara-no-show` (primary tenant),
and `owner-scheduled` (isolation tenant). Deterministic ids are never
public API input and never patient-visible - the `id` column already
exists on every appointment and is never shown to patients; no
migration was needed since `Appointment.id` already accepts an explicit
value at insert time.

A pre-existing appointment seeded by an EARLIER version of this module
(matched by the old room/service heuristic, never inserted under the
new deterministic id) is invisible to the new exact-id lookup - it is
never touched, reused, or deleted; a fresh, separate deterministic
fixture is created alongside it. This is deliberate, migration-free
legacy coexistence: on a long-running persistent environment upgraded
across this change, expect one extra (harmless, clearly synthetic)
appointment per pre-existing fixture until the environment is reset. To
see the pristine, original seed lifecycle states again after testing,
reset the environment to a clean database (see "Resetting" below)
rather than expecting a reseed to restore them - reconciliation only
ever recreates what is missing, it never resets what is present back to
its original state.

**Future-managed fixtures stay in a valid future window** (Codex repair
finding, MED-008 repair cycle 7): Ana's `scheduled` and Boyan's
`confirmed` fixtures are the only two "future-managed" appointments -
their whole purpose is a live, upcoming-appointment demo (and the
reminder rows due against them), so on a persistent environment that
runs for days or weeks between reseeds, they are reconciled back into a
valid future window (at least 24 hours, at most 30 days ahead) on every
run, not merely matched by identity and left to drift into the past.
When a rerun moves one forward, it does so through the real
`AppointmentService.reschedule()` call - never a raw database write -
so its stale pending reminders are correctly invalidated and fresh ones
materialized, exactly like a real reschedule. Vesela's `cancelled`,
Georgi's `completed`, and Dara's `no_show` fixtures are "historical" by
design and are NEVER moved forward, matching
`AppointmentService`'s own reschedulable-status rules exactly. An
operator's own change survives this reconciliation the same way it
always has: if you manually transition a fixture to any status other
than `scheduled`/`confirmed` (e.g. completing or cancelling it
yourself), a later reseed never overrides that - only a genuinely stale
`scheduled`/`confirmed` fixture is ever moved, and only in time, never
in status.

It never overwrites or deletes an existing row (including never
resetting an existing account's password — see "Rotation" below), never
duplicates an account/membership/patient/appointment, and never touches
a record you created manually through the UI. This extends to the two
settings/preference rows below: once a tenant's notification settings
row or a patient's communication-preference row exists, every field on
it — `sms_enabled`, `email_enabled`, `preferred_channel`, every event-
type toggle — is left exactly as it is, however you changed it (Codex
repair finding, MED-008 repair cycle 5: these two rows used to be
silently reset back to the seed's own default on every rerun). If you
disable tenant SMS or change a seeded patient's preferred channel
through the real settings/notification-history UI, a later reseed will
never revert that change; it only ever recreates the row itself if you
delete it outright, with the seed's original defaults. It refuses to run outside
`environment=test`/`development`, and it refuses (before creating any
account) if a required password variable is missing, empty, whitespace-
only, a placeholder marker, or fails the password policy — unless every
account is already present, in which case a pure artifact repair (e.g. a
deleted reminder rule) needs no password variables at all.

**Every supported notification channel is seeded, not just email**
(MED-008 repair cycle, Codex finding): one reminder rule is created per
channel in `app.seed.SUPPORTED_PATIENT_FACING_CHANNELS` (currently EMAIL
and SMS — read from the same `NotificationChannel` enum the rest of the
codebase uses, never a hand-maintained list). At the tenant's and each
seeded patient's respective FIRST creation only, SMS is turned on at the
tenant level (it defaults off) and exactly one seeded patient is set to
prefer SMS, so a clean initial seed produces a real, captured SMS
message alongside the EMAIL ones — see "Capture notifications" below.
This is a one-time, creation-time default, not a standing guarantee: if
you disable tenant SMS or move that patient off SMS afterward, a reseed
will not turn it back on (see the non-destructive contract above) — to
see the per-channel capture demo again, reset the environment to a
clean database first.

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
`app.services.notification_transport`). Both supported channels are
represented: the seed reconciles at least one real, terminally-processed
EMAIL message and one real SMS message (channel resolved from the
seeded patient's own communication preference, exactly the same
`preferred_channel` mechanism a real tenant would configure) — never a
hand-inserted row, always through the real claim/dispatch worker code
path. To see what would have been sent:

1. Log in as OWNER/MANAGER/OPERATOR (the roles with notification-history
   visibility per the role matrix).
2. Open **Calendar**, find an appointment, click **Notifications** on
   its card.
3. The panel shows event type, channel (EMAIL or SMS), status,
   timestamps, and (for roles allowed to see it) the rendered body —
   this is real data produced by the real dispatch code path during
   seeding, not a mock. The destination is always masked; no real
   synthetic phone number is ever dialable and no real synthetic email
   address ever receives mail.

## Smoke test

A fast, one-command health check after startup. Requires
`SEED_OWNER_PASSWORD` to be set — either already exported in your shell,
or loaded from `.env.test-environment` (the script loads that file
automatically if present, filling in only variables not already
exported; MED-008 repair cycle, Codex tooling finding). Fails fast,
before any HTTP call, naming only the variable if it is still not set
either way:

```
pwsh -NoProfile -File .ai-workflow/scripts/run-smoke-test.ps1
pwsh -NoProfile -File .ai-workflow/scripts/run-smoke-test.ps1 -EnvFile .env.test-environment
```

Checks frontend reachability, backend `/health`/`/ready`, migration
head, a real login, tenant context, patients/appointments/notification-
settings reads, and logout. Exits non-zero on the first failing step.

Add `-ReportPath <path>` to persist a compact, credential-free evidence
report (see `reports/feature-med-008-internal-test-environment-e2e-stabilization/smoke-validation.md`
for the canonical path this task's own evidence uses):

```
pwsh -NoProfile -File .ai-workflow/scripts/run-smoke-test.ps1 -ReportPath "reports/feature-med-008-internal-test-environment-e2e-stabilization/smoke-validation.md"
```

A report is written on **every** exit path, PASS or FAIL — including a
preflight failure (missing `SEED_OWNER_PASSWORD`, missing `.env.test-
environment`) that happens before any HTTP call is even attempted (MED-008
repair cycle, Codex finding: an earlier version of this script skipped
the report writer entirely on exactly those preflight failures, the
cases most relevant to diagnosing a broken setup). The report's
`overall_result` field is `PASS` or `FAIL`; on `FAIL`, `phase` says
whether the failure was in `preflight` or `runtime`, `failed_step` names
which check failed, and `safe_error_code` gives a deterministic,
non-secret code — never the password value, never the env file's
contents, never a raw exception/stack trace. A stale report from a
previous run is always fully replaced (atomic temp-file-then-rename),
never left in place looking like a still-valid PASS.

## End-to-end tests (Playwright)

All six `SEED_*_PASSWORD` variables must be set in the environment the
Playwright process runs in — either already exported, or loaded
automatically from the repository root's `.env.test-environment` if
present (`frontend/playwright.config.ts` loads it before any test file
runs; MED-008 repair cycle, Codex tooling finding). `frontend/e2e/
accounts.ts` still fails deterministically at load time, naming the
first missing variable, if any are absent either way:

```
cd frontend
npm run e2e:install   # one-time browser binary download
npm run e2e           # requires the stack to already be running and seeded
```

The suite's default URLs are `http://localhost:3000` (frontend) and
`http://localhost:8000` (backend) — always **`localhost`**, never
`127.0.0.1`, for either one. A browser treats those as different sites
for cookie purposes, so a login session established against one is
silently not sent on a request against the other; keep any override of
`PLAYWRIGHT_BASE_URL`/`PLAYWRIGHT_BACKEND_URL` on the same hostname.

Covers the core OWNER flow, role-boundary enforcement (backend-checked,
not just hidden buttons), tenant isolation, and CSRF/session rejection.
See `frontend/e2e/`.

The core OWNER flow discovers Boyan Sample's actual seeded appointment
date through the same authenticated session's API (Codex repair finding,
MED-008 repair cycle 7) - it never assumes a fixed `Date.now() + 5 days`
offset. On a persistent environment that has been running for a while,
the seed's own future-window reconciliation (see "Seeding synthetic
data" above) may have moved that appointment to a different day than a
hardcoded offset would predict; looking the real date up means this
scenario keeps passing without requiring a destructive reset just
because time has passed.

A second OWNER scenario (MED-008 repair cycle, Codex finding: the flow
above only ever browses pre-seeded data, never the actual product
workflow) drives its own freshly-created, uniquely-named synthetic
patient and appointment through the real UI end to end: create, confirm,
reschedule (asserting the pre-reschedule reminder is invalidated and a
new one materializes, per the "Seeding synthetic data" reminder contract
above), and cancel (asserting no active reminder remains). Every fixture
is namespaced by a per-run id (see `e2e/appointment-lifecycle-helpers.ts`'s
`uniqueRunId`), so repeated runs against a persistent environment never
collide; the final CANCELLED record is left in place rather than
destructively deleted. Each lifecycle phase is recorded as a named
Playwright `test.step` (`owner_patient_created`, `owner_appointment_created`,
… `owner_flow_cleanup`) and mapped one-to-one into
`playwright-validation.md`'s machine-readable summary by
`frontend/scripts/convert-playwright-json-to-evidence.ts` - a step that
never ran (spec missing, or the test aborted early) reports `NOT_RUN`,
never a fabricated `PASS`, and the overall Playwright result is never
`PASS` unless every one of those fields is.

**`overall_result` requires the COMPLETE MED-008 suite, never a focused
subset** (MED-008 repair cycle, Codex finding: a run filtered to just the
OWNER scenario - or any other subset - used to still report `overall_
result: PASS`, since only raw test failures and OWNER-step completeness
were checked). `playwright-validation.md`'s `overall_result` is now
gated on one single authoritative required-field list
(`REQUIRED_FIELDS` in `frontend/scripts/convert-playwright-json-to-
evidence.ts`) covering every mandatory scenario - `owner_flow`,
`manager_flow`, `operator_flow`, `content_editor_flow`, `auditor_flow`,
`tenant_isolation`, `csrf`, `session_rejection`, and all ten OWNER
lifecycle steps: `PASS` requires every one of them to be exactly `PASS`
(never `NOT_RUN`, never `FAIL`), in addition to zero raw test failures.
The report also records `required_fields_total/passed/failed/not_run`
and explicit `missing_required_fields`/`failed_required_fields` name
lists, so a reviewer never has to infer which scenario was skipped from
`overall_result` alone. Running `npx playwright test -g <pattern>` (or
any other filtered subset) is useful for local debugging, but its
resulting evidence can never certify MED-008 acceptance - always run
the complete suite (`npm run e2e:evidence`, no `-g` filter) before
treating `playwright-validation.md` as final evidence.

**A crashed/interrupted test never reports `PASS`** (MED-008 repair
cycle, Codex finding: a spec whose run was aborted mid-suite - Playwright
status `interrupted` - or that produced an unrecognized/malformed status
used to fall through to the same PASS-shaped default as a real pass).
`convert-playwright-json-to-evidence.ts`'s `normalizePlaywrightResultStatus`
now only ever returns `NOT_RUN` for an explicit `skipped` status (or a
spec with no test entries at all); every other status - `interrupted`,
`timedOut`, `failed`, an unknown string, a missing/malformed value, or a
test entry that produced zero recorded result attempts - is classified
`FAIL`. There is no default-PASS code path anywhere in this function.

**`npm run e2e:evidence` can never certify evidence from a stale prior
run** (MED-008 repair cycle, Codex finding: a crashed/killed Playwright
invocation used to leave `test-results/playwright-results.json`
untouched from whatever ran before it, and the converter would then
evidence that leftover JSON as if it belonged to the current run).
`run-e2e-with-evidence.ts` now generates a fresh, unique `run_id` and
records its own start time before doing anything else, **deletes any
pre-existing JSON before invoking Playwright** (failing closed - exiting
non-zero - if deletion itself fails), and passes `--run-id`/
`--started-at`/`--exit-code` to the converter. The converter
independently re-verifies the JSON it is about to trust was modified no
earlier than this run's own start time (`json_freshness_result`) and
parses cleanly (`json_parse_result`) before ever reading its contents -
a focused run, a killed process, or a leftover file from an earlier
attempt can never produce a passing report by accident.
`playwright-validation.md`'s machine-readable block now also records
`run_id`, `playwright_started_at_utc`, `playwright_json_modified_at_utc`,
`playwright_exit_code`, `tests_interrupted` (a whole-suite `interrupted`-
result count, independent of the required-field list - see
`docs/internal-test-runbook.md` for the full failure-mode table), and
`phase`/`safe_error_code` (matching the existing `run-smoke-test.ps1`
evidence convention) - a missing/stale/unparseable JSON always reports
`phase: playwright_execution` with a specific `safe_error_code`
(`PLAYWRIGHT_RESULT_MISSING`, `PLAYWRIGHT_RESULT_EMPTY`,
`PLAYWRIGHT_RESULT_STALE`, `PLAYWRIGHT_RESULT_UNPARSEABLE`, or
`PLAYWRIGHT_RESULT_INVALID`), never a silent/ambiguous `overall_result:
FAIL` with no further explanation.

## Stopping / restarting / persistence

```
docker compose --env-file .env.test-environment -f docker-compose.yml -f docker-compose.test-env.yml --profile worker down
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
comment for the exact safety guards. Like every other Compose-invoking
script here, it accepts `-EnvFile <path>` (default
`.env.test-environment`) and refuses outright if the file does not
exist.

## Backup / restore

```
pwsh -NoProfile -File .ai-workflow/scripts/run-backup-test-environment.ps1
pwsh -NoProfile -File .ai-workflow/scripts/run-restore-test-environment.ps1 -BackupFile <path> -ConfirmRestore
```

Both also accept `-EnvFile <path>` (default `.env.test-environment`).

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
