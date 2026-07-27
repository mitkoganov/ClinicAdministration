# MED-007 — Appointment Workflow and Notifications Foundation

**Status:** READY

**Branch:** `feature/med-007-appointment-workflow-notifications-foundation`

## Preconditions

This task builds on the approved and merged MED-002 (multi-tenant
foundation), MED-003 (clinic and staff administration), MED-004 (production
authentication), MED-005 (appointments and calendar foundation), and
MED-006 (patient registry foundation) work on `master` (merge commit
`328d518e2665229c231bdba1c6b05e7bca240190`, PR #5). Implementation happens
on `feature/med-007-appointment-workflow-notifications-foundation`,
branched from that commit.

## Background

MED-005 gave every `Appointment` a lifecycle (`SCHEDULED`/`CONFIRMED`/
`CANCELLED`/`COMPLETED`/`NO_SHOW`) with no notification of any kind sent to
a patient at any transition. MED-006 gave every `Patient` a contact record
with no communication-preference concept at all. `ARCHITECTURE.md`'s
"Planned modules" table already lists a `notifications` row
(`"Email/SMS/push delivery for appointment and account events"`), and both
`ARCHITECTURE.md` and `SECURITY.md` explicitly and repeatedly state **"No
email delivery exists"** for this codebase (see "Documentation" below for
exact line references this task must update).

MED-007 builds the **foundation** for reliable administrative
communication around the appointment lifecycle — settings, preferences,
templates, a transactional outbox, a background worker, and delivery
tracking — using only safe, non-production transport adapters. It does
**not** wire up a real SMS/email provider. After this task, the
"no email delivery exists" claim becomes **"no real/production delivery
exists — the delivery pipeline is built and tested end-to-end against a
safe development transport"**, and the documentation must say exactly
that, no more.

## Current architecture assumptions (read before implementing)

These are facts about the *existing* codebase this task must build on top
of, not aspirational design — re-verify them at implementation time.

* **`Appointment`** (`backend/app/models/appointment.py`): `id`,
  `tenant_id`, `provider_user_id` (bare UUID, no FK), `room_id` (nullable
  FK), `service_type_id` (FK), `patient_id` (nullable FK, MED-006),
  `starts_at`/`ends_at` (`DateTime(timezone=True)`), `status`
  (`AppointmentStatus`: `SCHEDULED`/`CONFIRMED`/`CANCELLED`/`COMPLETED`/
  `NO_SHOW`), `patient_display_name` (required), `patient_phone`/
  `patient_email` (nullable snapshot), `notes`, `cancellation_reason`,
  `created_by_user_id`/`updated_by_user_id`, `version` (optimistic lock,
  `ck_appointments_version_positive`), `created_at`/`updated_at`,
  `cancelled_at`. Two GiST exclusion constraints
  (`ex_appointments_provider_overlap`/`ex_appointments_room_overlap`,
  scoped to `BLOCKING_STATUSES = ("scheduled", "confirmed")`). This task
  adds **no new column** to `Appointment` — it only reacts to existing
  lifecycle transitions.
* **`AppointmentService`** (`backend/app/services/appointment_service.py`):
  `create`/`update_metadata`/`reschedule`/`cancel`/`confirm`/`complete`/
  `no_show`, every mutating method taking `context: TenantContext` first.
  **Commit/audit sequencing precedent this task must follow exactly**:
  validation failures raise inside a `try/except (ForbiddenError,
  ConflictError, NotFoundError)` that emits a `REJECTED` audit and
  re-raises **before any DB write**; a successful repository write is
  followed immediately by `self._db.commit()`, and **only after that
  commit** does the `SUCCESS` audit fire. `cancel()` has a documented
  idempotency short-circuit: cancelling an already-cancelled appointment
  returns the existing row with no new audit/commit. Exact existing audit
  event strings: `"appointment.created"`, `"appointment.metadata_updated"`,
  `"appointment.rescheduled"`, `"appointment.cancelled"`,
  `"appointment.confirmed"`, `"appointment.completed"`,
  `"appointment.no_show"`, `"appointment.override_used"`,
  `"appointment.patient_linked"`, `"appointment.patient_snapshot_created"`
  — `target_resource_type="appointment"` (singular lowercase noun, the
  universal convention every domain in this codebase follows).
* **`Patient`** (`backend/app/models/patient.py`): `primary_phone`/
  `secondary_phone`/`email` (all nullable), `status` (`PatientStatus`:
  `ACTIVE`/`ARCHIVED`), `version` (optimistic lock, mirrors
  `Appointment.version` exactly). **No communication-preference, consent,
  opt-in/opt-out, or channel concept exists anywhere in this codebase
  today** — confirmed by direct search; this is genuinely greenfield.
* **`PatientIdentifier`** (`backend/app/models/patient_identifier.py`) and
  its crypto: `app.core.identifier_encryption.encrypt_identifier(plaintext,
  *, key: bytes, key_id: int, aad: bytes) -> str` /
  `decrypt_identifier(envelope_b64, *, key_resolver: Callable[[int],
  bytes], aad: bytes) -> str` — a versioned AEAD envelope (byte 0 = format
  version, byte 1 = key id, bytes 2–13 = 12-byte nonce, remainder =
  AES-256-GCM ciphertext+tag), **pure and framework-free, genuinely
  reusable for any encrypted secret, not identifier-specific by
  construction**. `app.core.identifier_hmac.compute_lookup_hash(*, key:
  bytes, tenant_id, identifier_type: str, normalized_value: str) -> str`
  — keyed HMAC-SHA256 over a domain-separated string; also reusable. The
  AAD-building convention itself (`f"patient-identifier|{tenant_id}|
  {identifier_type.value}"`) lives in the **service** layer
  (`PatientIdentifierService._aad`), not the crypto module — this task
  follows the same split: reuse `encrypt_identifier`/`decrypt_identifier`/
  `compute_lookup_hash` verbatim, but write its own dedicated AAD-builder
  and its own **separate** key pair in `Settings` (key separation across
  unrelated domains, matching how the encryption key and HMAC key within
  MED-006 are already two separate secrets).
* **`app.core.config.resolve_patient_identifier_keys(settings)`**: a
  **lazy, fail-closed** check, deliberately *not* a `Settings`-level
  `model_validator` — `Settings()` is constructed ad-hoc throughout the
  test suite for unrelated purposes, so validating a feature-specific
  secret at general construction time would break those call sites. This
  task's analogous `resolve_notification_destination_keys(settings)`
  follows the identical pattern.
* **No email/SMS/notification settings field exists on `Settings` today.**
* **`app.core.audit`**: `AuditEvent(event_type, actor_user_id,
  target_resource_type, outcome, tenant_id=None, target_resource_id=None,
  correlation_id=None)`, `AuditOutcome.SUCCESS`/`REJECTED`,
  `emit_audit_event()` — a structured-logging sink only, no persistent
  store. Dot-separated `"<resource>.<past_tense_verb>"` event names,
  singular lowercase `target_resource_type`.
* **`app.core.authorization`** — the full existing role-set inventory this
  task's new constants must sit alongside: `READ_ROLES`, `WRITE_ROLES`,
  `DELETE_ROLES`; `CLINIC_WRITE_ROLES`, `STAFF_READ_ROLES`,
  `STAFF_MANAGE_ROLES`; `CALENDAR_READ_ROLES`, `CALENDAR_WRITE_ROLES`,
  `CALENDAR_CONFIG_ROLES`, `CALENDAR_OVERRIDE_ROLES`,
  `CALENDAR_CONTACT_VISIBLE_ROLES`; `PATIENT_READ_ROLES`,
  `PATIENT_WRITE_ROLES`, `PATIENT_IDENTIFIER_WRITE_ROLES`,
  `PATIENT_LIFECYCLE_ROLES`, `PATIENT_DUPLICATE_OVERRIDE_ROLES`,
  `PATIENT_CONTACT_VISIBLE_ROLES`. `MembershipRole` has exactly five real
  values: `OWNER`, `MANAGER`, `OPERATOR`, `CONTENT_EDITOR`, `AUDITOR` — no
  sixth may be added. `require_role(context, allowed)` is the
  authoritative, service-layer check; `require_roles(*allowed)` is the
  API-layer early-rejection dependency factory built on top of it.
* **`app.core.errors`**: `AppError(message, status_code=500, code=None)`.
  `CalendarConflictError(ConflictError)` and `PatientConflictError
  (ConflictError)` are each their **own** class with an identical
  `__init__(self, message: str, code: str)` shape — **this codebase
  deliberately does not factor them into one shared generic
  parameterized class**; this task's new `NotificationConflictError
  (ConflictError)` follows the exact same copy-shape convention, not a
  shared base.
* **`get_tenant_context`** (`app.core.tenant_context`) and `require_csrf`
  (`app.core.csrf`, header `X-CSRF-Token`, cookie `csrf_token`) are
  unchanged and reused as-is.
* **Migration chain**: `698717db91c1` → `a3f7c9e21d05` → `65f7891a7fc7` →
  `00e7f6cca017` → `3f1a9c7d2b6e` (current head). This task's
  `down_revision` **must** be `"3f1a9c7d2b6e"`. Never edit a released
  migration. Constraint naming: `ck_`/`uq_`/`ix_`/`ex_` prefixes; a
  partial unique index uses `Index(..., unique=True,
  postgresql_where=text("status = 'active'"))` (the exact precedent from
  `patient_identifiers`).
* **No worker/queue/scheduler/outbox infrastructure exists anywhere** in
  `docker-compose.yml` or `backend/` — confirmed by direct search. The
  **only** worker-adjacent artifact in the whole codebase is
  `app.core.background_context.BackgroundTenantContext` (`tenant_id`,
  `actor_user_id`, `correlation_id`, `to_dict`/`from_dict`) — an
  explicitly documented **placeholder contract for a future job queue
  that does not exist yet** ("No job queue exists yet — this only defines
  the contract a future worker must accept."). This task is that future
  worker; reuse `BackgroundTenantContext` as the worker's per-task tenant
  context carrier rather than inventing a parallel structure.
* **Redis** (`app.core.rate_limit`, `app.db.redis_client.get_redis_client`)
  is used **only** for login-rate-limiting today, and fails open if
  unreachable. This task's worker must not require Redis for correctness
  — PostgreSQL is the source of truth; Redis may be used only as an
  optional, non-load-bearing optimization if one is added at all (a
  foundation slice does not need to add one).
* **`FOR UPDATE` row-locking precedent**: `PatientRepository
  .get_by_id_for_update` and `MembershipRepository
  .lock_active_owner_ids` both use plain `.with_for_update()`. **No
  `SKIP LOCKED` usage exists anywhere yet** — this task's outbox-claiming
  query is the first use of that specific clause, extending (not
  contradicting) the established `FOR UPDATE` pattern.
* **`backend/pyproject.toml`** has no `jinja2`, `celery`, `rq`, `arq`,
  `twilio`, `sendgrid`, or `email-validator` today. Adding `jinja2` (for
  the sandboxed template renderer — see "Templates" below) is the one new
  dependency this task requires; do not add any messaging-provider SDK.
* **Pagination**: `{items, total, limit, offset}` envelope, `limit`/
  `offset` query params (`default=50, ge=1, le=200` / `default=0, ge=0`),
  consistent across rooms/service-types/appointments/patients — this
  task's new list endpoints follow the identical shape.
* **Frontend**: `frontend/app/lib/{calendar,patients}-api.ts` — snake_case
  typed clients wrapping `apiFetch<T>` from `app/lib/api.ts`, a
  `toQuery(params)` helper. `frontend/app/settings/` currently has only
  `staff/` as a resource subdirectory (plus shared `identity-banner.tsx`/
  `session-status.tsx`/`layout.tsx`) — new `/settings/notifications` and
  `/settings/notification-templates` are net-new sibling directories.
  `frontend/package.json` has no template-rendering dependency.
* **`ARCHITECTURE.md`'s "Planned modules" table already has a
  `notifications` row**: `"Email/SMS/push delivery for appointment and
  account events"` — unlike `appointments`/`patients`, it carries **no**
  `(implemented — see "...")` tag yet. This task adds that tag, pointing
  at a new "Notifications" section, and must be honest that only the
  foundation (not push, not a real provider) is implemented.
* **Exact documentation claims this task must update, not contradict**:
  `SECURITY.md` (~line 488): `"No email delivery exists for password-reset
  or invitation links — the backend issues and validates tokens, but
  nothing sends the email. Do not claim email delivery, MFA, or SSO exist
  anywhere in operator-facing material until they are actually
  implemented."`; `ARCHITECTURE.md` (~line 421): `"**No email delivery
  exists.**"`; `ARCHITECTURE.md` (~line 682): `"* No notification delivery
  (appointment confirmations/reminders) — matches the 'no email delivery
  exists' limitation already documented for MED-004."` After this task,
  these must be rewritten to say precisely: the delivery **pipeline**
  (outbox, worker, retry, templates, preferences) is implemented and
  tested end-to-end; **no real/production email or SMS provider is
  wired up** — every message in every environment goes through a safe,
  non-network development transport. Never claim more than that.
* **No backlog/roadmap/task-index file exists** — only `tasks/current/
  task.md` (this file). This task touches no separate index file.
* **Test factory precedent**: `backend/tests/calendar_factories.py
  ::CalendarTenancy` and `backend/tests/patient_factories.py
  ::PatientTenancy` are both `@dataclass`-wrapped, `@pytest.fixture`-built
  on top of the shared `tenancy` fixture from `tests/factories.py`. This
  task's new `backend/tests/notification_factories.py::NotificationTenancy`
  follows the identical shape.

## Goals

A production-**oriented** (architecturally real, operationally safe)
foundation for: appointment confirmation workflow policy, reminder rules,
notification templates with safe rendering, a transactional outbox,
delivery attempts with bounded retry, idempotency, manual resend, delivery
status/history, patient communication preferences, and a background
worker — using only development/test transport adapters. No real
production SMS/email integration.

## Non-goals (explicit exclusions)

MED-007 does **not** implement, and must not be scope-crept into
implementing: a real production SMS provider; a real production email
provider; WhatsApp/Viber/push notifications/voice calls/robocalling; a
patient portal or patient login; chatbot messaging; inbound email/SMS
processing; two-way messaging; marketing campaigns, bulk marketing, or
newsletters; clinical alerts, emergency alerts, prescription reminders, or
medication adherence; billing/insurance/payment notifications or payment
links; external calendar synchronization; a full workflow-automation/BPMN
engine; a generic event-bus platform (Kafka/RabbitMQ); production
deployment or production secrets; legal consent management beyond the
narrowly-scoped transactional communication preferences defined below
(never a marketing-consent system).

## Appointment workflow

Confirmation behaves as a policy layer over the **existing**
`AppointmentStatus` values — no new status is added. `SCHEDULED` remains
the creation status; manual `confirm()` (already implemented, unchanged)
moves it to `CONFIRMED`. This task adds:

* `TenantNotificationSettings.automatic_confirmation_enabled` — when true,
  `AppointmentService.create` may transition a newly created appointment
  straight to `CONFIRMED` (still going through the exact same
  `_transition`-equivalent validation, never bypassing the existing
  `_ALLOWED_TRANSITIONS` matrix); when false (the default), behavior is
  unchanged from today.
* A `patient.confirmed`-triggering event enqueues a notification (see
  "Notification triggers") whether confirmation was manual or automatic —
  the trigger is the **state transition**, not the calling code path.
* Terminal-state guards are unchanged: `CANCELLED`/`COMPLETED`/`NO_SHOW`
  appointments cannot be confirmed (already enforced by the existing
  `_ALLOWED_TRANSITIONS` map in `AppointmentService` — this task does not
  weaken it).
* Optimistic versioning and the existing commit-then-audit sequencing
  remain authoritative and unchanged; the **outbox insert joins the same
  transaction as the appointment mutation** (see "Atomic outbox enqueue").

## Notification event types

Canonical, dot-separated, past-tense event keys — mirroring the existing
`appointment.*` audit-event naming exactly (these are business event keys
stored on outbox/message rows, distinct from but consistently named with
audit event types):

* `appointment.created`
* `appointment.confirmed`
* `appointment.rescheduled`
* `appointment.cancelled`
* `appointment.reminder_due`
* `appointment.completed` / `appointment.no_show` — internal events only;
  **no patient-facing notification is triggered by default** for either
  (tenant policy may not enable one in this foundation — do not build a
  patient-facing "your appointment is complete" template by default).
* `notification.manual_resend` — a synthetic event key for a manually
  triggered resend, distinct from the original triggering event so audit
  history distinguishes "the system decided to notify" from "a human
  explicitly asked to notify again."

Re-running the same business operation must never enqueue a duplicate
notification for the same logical event (see "Idempotency").

## Tenant notification settings

New tenant-scoped model, `TenantNotificationSettings`
(`backend/app/models/notification_settings.py`), **one row per tenant**
(same "exactly one, lazily created" shape as `PatientNumberCounter`, but
here the row should be created eagerly — either at tenant creation or via
an idempotent `get-or-create-with-defaults` service method, since settings
must always resolve to *some* value, never `None`, for every mutation path
that reads them).

Fields: `tenant_id` (PK + FK `tenants.id`), `notifications_enabled: bool`
(default `True`), `email_enabled: bool` (default `True`),
`sms_enabled: bool` (default `False` — SMS requires a real provider far
more often than email does; default it off), `automatic_confirmation_enabled:
bool` (default `False`), `appointment_created_notification_enabled: bool`
(default `True`), `confirmation_notification_enabled: bool` (default
`True`), `reschedule_notification_enabled: bool` (default `True`),
`cancellation_notification_enabled: bool` (default `True`),
`reminder_notifications_enabled: bool` (default `True`),
`default_preferred_channel: NotificationChannel` (default `EMAIL`),
`sender_display_name: str | None` (max 200), `reminder_grace_minutes: int`
(default `15`, `ge=0, le=1440` — how long past a reminder's due time it
may still be sent before being skipped as stale; see "Due-time races"),
`max_retry_attempts: int` (default `5`, `ge=1, le=20`), `retry_backoff_
base_seconds: int` (default `60`, `ge=1`), `worker_batch_size: int`
(default `20`, `ge=1, le=200`), `default_locale: str` (default `"bg-BG"`
— this product is Bulgarian-first, matching the tenant default timezone
`Europe/Sofia` precedent from MED-005), `version: int` (optimistic lock,
same pattern as `Appointment.version`), `created_at`/`updated_at`.

No provider credentials of any kind are stored in this table or any other
DB row — provider secrets, if a real provider is ever added, belong in
environment/secret-manager configuration exclusively, following the exact
`Settings`-field precedent MED-006 already established for encryption
keys. "Quiet hours" are **explicitly deferred** — the task analysis for
this foundation slice does not need them, and adding them now would
expand scope without a concrete consumer; document this as future scope.

## Patient communication preferences

**Decision: a separate table**, `PatientCommunicationPreference`
(`backend/app/models/patient_communication_preference.py`), one row per
patient — following exactly the same "separate table, not columns on the
parent" rationale MED-006 already used for `PatientIdentifier` (per-channel
settings, consent/provenance timestamps, and future extensibility without
a migration touching `Patient` itself).

Fields: `id` (PK), `tenant_id` (denormalized, same rationale as
`PatientIdentifier.tenant_id` — every query stays single-table and
tenant-scoped without a join), `patient_id` (FK `patients.id`, **unique**
— exactly one preference row per patient), `email_enabled: bool` (default
`True`), `sms_enabled: bool` (default `True`), `preferred_channel:
NotificationChannel` (default `EMAIL`),
`appointment_created_notifications_enabled: bool` (default `True`),
`confirmation_notifications_enabled: bool` (default `True`),
`reminder_notifications_enabled: bool` (default `True`),
`reschedule_notifications_enabled: bool` (default `True`),
`cancellation_notifications_enabled: bool` (default `True`),
`locale: str | None` (nullable — falls back to tenant default when unset),
`updated_by_user_id: uuid.UUID | None` (bare column, no FK, same
precedent as every other actor column in this codebase), `version: int`,
`created_at`/`updated_at`.

This is a **transactional communication preference record, never a
marketing-consent system** — there is no "subscribe to newsletter" field,
no marketing-campaign flag, and no bulk-send eligibility flag. A patient
with every toggle disabled still receives zero notifications from this
system; nothing here ever unlocks a bulk/marketing send path, because no
such path exists in this task at all.

If no preference row exists yet for a patient (e.g. a patient created
before this task's migration, or before any preference was ever
explicitly set), the service layer treats that as "all defaults enabled,
per tenant `default_preferred_channel`" — never a hard failure. Creating
the row lazily on first read (an idempotent get-or-create, mirroring the
tenant-settings pattern above) or via a migration-time backfill of one
default row per existing patient are both acceptable; pick one and
document it (a backfill is simpler here since a default-valued row per
existing patient is genuinely safe, unlike duplicate-detection or
identifier data — there is nothing to get wrong).

## Destination source policy

**Decision**: at the moment a notification is queued (outbox → message
creation), the service resolves the **current** destination — from the
linked `Patient.primary_phone`/`Patient.email` if `Appointment.patient_id`
is set, otherwise from the appointment's own contact snapshot
(`patient_phone`/`patient_email`) for a legacy/unlinked appointment — and
**snapshots** that resolved value into the `NotificationMessage` row at
creation time. Sending never re-resolves the destination at the last
moment; a historical delivery record is therefore immutable even if the
patient's contact info changes afterward. This mirrors MED-006's own
appointment-snapshot policy exactly (copy once at the triggering moment,
never retroactively rewritten) — document this parallel explicitly in
`ARCHITECTURE.md`.

## Destination privacy

The resolved destination is protected exactly like a MED-006 national
identifier: an authenticated AEAD ciphertext (reusing `app.core
.identifier_encryption.encrypt_identifier`/`decrypt_identifier` verbatim,
pure functions, no changes needed to that module) plus a masked display
form (reusing `app.core.identifier_masking.mask_identifier` for the
"show last 4 characters" shape) for API responses. **New, separate**
`Settings` secrets — `notification_destination_encryption_key`,
`notification_destination_encryption_key_id`, `notification_destination_
lookup_hmac_key` — never reuse the patient-identifier keys (key
separation across unrelated domains is the established precedent: even
within MED-006, the encryption key and HMAC key are two distinct
secrets). A new `resolve_notification_destination_keys(settings)` in
`app.core.config`, identical lazy fail-closed shape to
`resolve_patient_identifier_keys`. A new AAD-builder (e.g. `f"notification-
destination|{tenant_id}|{channel.value}"`), living in the service layer
(mirroring where `PatientIdentifierService._aad` lives), not the crypto
module. No plaintext destination in logs, audit payloads, error messages,
or URLs — enforced by never constructing those code paths with the
decrypted value in scope longer than the immediate send operation. A
lookup hash (via `compute_lookup_hash`, reused verbatim) is optional in
this foundation — only add it if a concrete duplicate-suppression or
lookup need actually requires it; do not add unused columns speculatively.

## Reminder rules

Tenant-scoped, `AppointmentReminderRule`
(`backend/app/models/reminder_rule.py`). Fields: `id`, `tenant_id` (FK),
`channel: NotificationChannel`, `offset_minutes: int` (positive, `ge=15,
le=43200` — 15 minutes to 30 days; document these bounds as a deliberate,
conservative default a tenant cannot exceed, not an arbitrary guess:
reminding less than 15 minutes ahead is operationally useless given
realistic delivery latency, and more than 30 days ahead is outside any
reasonable appointment-booking horizon this product already enforces
elsewhere — `MAX_BOOKING_HORIZON_DAYS = 365` in `AppointmentService`, so
30 days is comfortably inside that), `enabled: bool` (default `True`),
`event_type: str` (fixed to `"appointment.reminder_due"` for this
foundation — a single reminder event type, multiple rules per
channel/offset), `priority: int` (default `0`, ordering hint only, not a
uniqueness key), `created_by_user_id`, `updated_by_user_id`, `version`,
`created_at`/`updated_at`.

Constraints: `ck_appointment_reminder_rules_offset_range` (`offset_minutes
BETWEEN 15 AND 43200`), a partial unique index
`uq_appointment_reminder_rules_tenant_channel_offset_active`
(`(tenant_id, channel, offset_minutes) WHERE enabled = true` — mirroring
the exact `patient_identifiers` partial-unique-index precedent) so a
tenant cannot have two *active* rules with the same channel+offset, while
a disabled historical rule never blocks creating a new active one.

## Tenant timezone and DST

Reminder due-time calculation reuses the **exact** existing pattern
`PatientService._tenant_local_today` already established for DOB
validation: fetch the `Tenant` row, `resolve_timezone(tenant.timezone)`
(from `app.core.timezone`, unchanged), and compute against tenant-local
wall-clock time, never naive UTC. Due time = `appointment.starts_at -
timedelta(minutes=rule.offset_minutes)`, computed and **persisted as a
UTC-aware `datetime`** (never a naive value, never a separately-stored
local-time string) — the offset arithmetic happens on the UTC instant,
which is DST-safe by construction (subtracting minutes from an aware UTC
datetime is unambiguous regardless of DST; DST only matters when
*displaying* a local time or evaluating a tenant-local calendar boundary,
neither of which reminder-due-time math needs). Document this explicitly:
reminders do not need the tenant's local wall-clock at all for their own
due-time math — only rendering the appointment's local date/time *inside*
the message template needs `resolve_timezone`.

## Templates

Tenant-scoped, `NotificationTemplate`
(`backend/app/models/notification_template.py`). Dimensions: `tenant_id`,
`channel: NotificationChannel`, `event_type: str`, `locale: str` (default
`"bg-BG"`), `subject: str | None` (nullable — SMS has no subject),
`body: str` (plain text; max length bounded per channel — see
"Template validation"), `enabled: bool`, `version: int`,
`created_by_user_id`, `updated_by_user_id`, `created_at`/`updated_at`.
Unique per `(tenant_id, channel, event_type, locale)` **among enabled
templates** — same partial-unique-index shape as reminder rules, so
editing creates a new version rather than requiring an in-place
destructive overwrite if history matters (a plain versioned-overwrite via
optimistic locking is also acceptable for this foundation — pick one
approach and apply it consistently; a full multi-version history table is
explicit future scope, not required now).

`NotificationChannel(StrEnum)`: `EMAIL = "email"`, `SMS = "sms"`,
`INTERNAL = "internal"` (the last one is the development/test-only
transport's own channel — see "Development transports" — never used for
a real tenant-facing template by default).

Application-level default fallback templates (a small, hardcoded,
`bg-BG`-default set covering every event type/channel this task defines)
are the chosen bootstrap strategy — **not** a migration-inserted seed row.
This avoids an unsafe migration-time assumption about tenant data while
guaranteeing every tenant always has *something* to render, even before
any admin has customized a template: the rendering service falls back to
the built-in default when no enabled tenant-specific template exists for
a given `(channel, event_type, locale)`.

## Template variable allowlist

Explicit allowlist, never arbitrary object traversal: `patient_display_name`,
`appointment_date` (tenant-local, formatted per locale), `appointment_time`
(tenant-local), `provider_display_name` (best-effort — this codebase has
no practitioner-profile module yet per MED-005's own documented
limitation, so this resolves to a bare user id today; document that
honestly rather than inventing a display-name source that doesn't exist),
`room_name` (nullable), `service_type_name`, `tenant_display_name`,
`cancellation_reason_category` (a short category string only — never the
free-text `Appointment.cancellation_reason` verbatim, since that field is
operator-facing and may contain more detail than should be echoed back to
a patient), `previous_appointment_date`/`previous_appointment_time`
(reschedule only). No clinical data, no raw national identifier, no
internal IDs, no secrets.

## Template rendering security

Use `jinja2`'s `SandboxedEnvironment` with `StrictUndefined` (raises on
any undefined variable rather than silently rendering empty string),
explicit context construction (only the allowlisted keys above are ever
passed in — never `vars(appointment)` or similar), no `FileSystemLoader`
(use `DictLoader` or render `body`/`subject` as ad-hoc template strings
directly via `env.from_string(...)`), autoescape enabled for `EMAIL`
(HTML-safety even though this foundation only renders plain text — cheap
insurance) and disabled for `SMS`/`INTERNAL`. This is the one new
dependency this task adds to `backend/pyproject.toml`
(`jinja2>=3.1`) — confirmed absent today. No custom template language,
no `eval`, no unrestricted Jinja `Environment`.

## Template validation

At create/update: parse the template with the sandboxed environment and
render it once against a **fully-populated synthetic context** (every
allowlisted variable set to a safe placeholder value) to catch
undefined-variable/syntax errors immediately, never deferred to send
time — `StrictUndefined` means any variable referenced in the template
that is *not* in the allowlist-derived context raises at this validation
step, which is exactly the "unknown variable → validation error"
requirement. Maximum lengths: `subject` ≤200 characters, `body` ≤4000
characters for `EMAIL`, ≤1600 characters for `SMS` (roughly 10 concatenated
SMS segments — a generous foundation ceiling, not a real carrier
guarantee) with a *soft* warning surfaced in the API response (not a hard
rejection) if the rendered length would exceed a single 160-character SMS
segment, since real segmentation depends on encoding/provider and this
foundation makes no delivery-cost claim. No secret values, no clinical
data, no raw national identifier may appear as literal template text
(a simple substring/keyword check is sufficient for this foundation; a
full DLP scan is out of scope). Preview uses either a fully-synthetic
context (always available, any role that can view templates) or a
specific real appointment's context (only for a caller who could already
view that appointment/patient under the existing authorization rules —
never a bypass of patient-visibility rules via the preview endpoint).

## Default templates

Covered above under "Templates" — application-level default fallback,
never a migration-inserted seed row. Do not hardcode Bulgarian-only
behavior structurally (the `locale` field is real and respected), but the
foundation's own built-in defaults are `bg-BG`-only, matching this
product's Bulgarian-first default (`Tenant.timezone` defaults to
`Europe/Sofia`) — adding other locale defaults is explicit future scope.

## Transactional outbox

`NotificationOutbox` (`backend/app/models/notification_outbox.py`).
Fields: `id`, `tenant_id`, `aggregate_type: str` (e.g. `"appointment"`),
`aggregate_id: uuid.UUID` (the appointment id), `event_type: str`,
`idempotency_key: str` (see "Idempotency"), `payload: dict` (JSONB — only
**references**, never raw PII: appointment id, patient id if linked,
event-specific metadata like the reminder rule id or the previous
starts_at for a reschedule notice — never a phone/email/rendered body),
`status: OutboxStatus`, `available_at: datetime` (when this row becomes
eligible for claiming — `now()` for immediate events, the computed
reminder due-time for reminders), `attempt_count: int` (default `0`),
`max_attempts: int` (copied from tenant settings at enqueue time, so a
later settings change doesn't retroactively alter an in-flight row's
contract), `locked_at: datetime | None`, `locked_by: str | None` (a worker
instance identifier, e.g. hostname+pid, not a DB FK), `last_error_code:
str | None`, `created_at`/`updated_at`, `processed_at: datetime | None`.

`OutboxStatus(StrEnum)`: `PENDING`, `PROCESSING`, `PROCESSED`, `FAILED`,
`CANCELLED`. Transition matrix: `PENDING → PROCESSING` (claim) →
`PROCESSED` (success) or back to `PENDING` (retryable failure, with
`available_at` pushed forward) or `FAILED` (permanent failure or
attempts exhausted); `PENDING`/`PROCESSING` → `CANCELLED` (reschedule/
cancel invalidation — see "Reminder invalidation"). No transition out of
`PROCESSED`, `FAILED`, or `CANCELLED` — all three are terminal.

Stale `PROCESSING` recovery: a row whose `locked_at` is older than a
configurable lease duration (a fixed foundation constant, e.g. 5 minutes,
generous relative to any realistic single-send duration) is eligible to
be reclaimed back to `PENDING` by any worker's reconciliation pass —
`attempt_count` is **not** reset on recovery (a crashed attempt still
counts toward the bound), and recovery itself is logged/audited without
any PII (row id, tenant id, how long it was stuck — never destination or
body).

## Atomic outbox enqueue

The business mutation and its outbox insert(s) share **one** DB
transaction — never a post-commit, separately-committed enqueue step.
Concretely, inside `AppointmentService.create`/`confirm`/`reschedule`/
`cancel` (the exact methods already identified in "Appointment
integration" below), immediately before that method's own existing
`self._db.commit()` call: insert the applicable `NotificationOutbox`
row(s) (and, for reschedule/cancel, mark obsolete pending reminder outbox
rows `CANCELLED` in the same transaction) using the **same** `Session`,
then let the existing commit cover both. If the appointment mutation
fails for any reason, the outbox insert never happens (same transaction,
same rollback). This task does not change the existing appointment audit
sequencing (`SUCCESS` audit still fires only after commit, exactly as
today) — the outbox insert is simply one more statement inside the same
transaction boundary that already exists, not a new sequencing rule.

## Idempotency

A unique `idempotency_key` (string, built deterministically, never
random) on `NotificationOutbox`, enforced by a DB unique constraint
(`uq_notification_outbox_tenant_idempotency_key`) — never an
application-level `exists()` check alone, since that has an obvious
race window under concurrent/retried requests. Construction:

* created/confirmed/rescheduled/cancelled notice: `f"{tenant_id}:
  {appointment_id}:{event_type}:{appointment_version}"` — the appointment's
  own `version` at the moment of the triggering mutation makes a retried
  API call (same version) produce the same key (caught by the unique
  constraint, not double-enqueued), while a genuinely new mutation (new
  version) produces a new key.
* reminder: `f"{tenant_id}:{appointment_id}:{reminder_rule_id}:
  {appointment_version}:{channel}"` — re-generating the reminder schedule
  after a reschedule (new version) naturally produces new keys, while
  re-running the same generation for the same version is a no-op via the
  constraint.

A unique-constraint violation on enqueue is caught and treated as
**success** (the notification is already queued) — never surfaced as a
user-facing error, since it is the intended, safe outcome of a retried
request, not a real conflict from the caller's point of view.

## Notification message model

`NotificationMessage` (`backend/app/models/notification_message.py`) — the
immutable logical record created once the outbox row is claimed and about
to be sent (or, for a foundation that prefers simplicity, created
directly at enqueue time in the same transaction as the outbox row —
pick one; creating it at enqueue time is the simpler foundation choice
and is what the field list below assumes, with `status` starting at
`QUEUED`).

Fields: `id`, `tenant_id`, `patient_id: uuid.UUID | None`,
`appointment_id: uuid.UUID | None`, `outbox_id` (FK), `channel`,
`event_type`, `template_id: uuid.UUID | None` (null if the built-in
default fallback was used), `template_version: int | None`, `locale`,
`destination_ciphertext: str` (versioned AEAD envelope, see "Destination
privacy"), `destination_masked: str` (precomputed, e.g. `***@***.bg`-style
or last-4-digits shape depending on channel — define one masking rule per
channel and apply it consistently), `subject_rendered: str | None`,
`body_rendered: str`, `status: MessageStatus`, `idempotency_key` (denorm.
from the outbox row for direct lookup), `created_at`, `queued_at`,
`sent_at: datetime | None`, `delivered_at: datetime | None`, `failed_at:
datetime | None`, `cancelled_at: datetime | None`.

Rendered `subject`/`body` **are** persisted (snapshotted at creation) —
auditability requires being able to see exactly what was sent, and a
later template edit must never retroactively change what a historical
message record shows. This rendered content can contain PII (the
patient's own name, appointment details) and must be protected by the
same field-level authorization rules as any other patient-identifying
data (see "Field-level visibility") — it does not need its own separate
encryption layer beyond that authorization boundary, since (unlike a raw
national identifier) it is operationally necessary to display to an
authorized staff member investigating a delivery issue, and encrypting it
would only complicate that legitimate operational need without a
matching privacy benefit beyond what role-based redaction already
provides.

`MessageStatus(StrEnum)`: `QUEUED`, `SENDING`, `SENT`, `DELIVERED` (only if
a transport actually reports delivery confirmation — the development
transport never does, so this value exists for the contract but the
foundation's own transport never produces it), `RETRY_SCHEDULED`, `FAILED`,
`CANCELLED`, `SKIPPED` (used when a worker re-check finds the message no
longer eligible — see "Due-time races" — distinct from `CANCELLED`, which
means an explicit human/system cancellation happened, versus `SKIPPED`,
which means "this became moot before it could be sent"). No API route
allows an arbitrary status write — every transition happens exclusively
through a specific service method (dispatch, mark-sent, mark-failed,
cancel), never a generic `PATCH /notifications/{id}` with a `status`
field.

## Delivery attempt model

`NotificationDeliveryAttempt`
(`backend/app/models/notification_delivery_attempt.py`). Fields: `id`,
`tenant_id`, `message_id` (FK), `attempt_number: int` (`ge=1`),
`transport: str` (e.g. `"development_capture"`, `"development_console"` —
see "Development transports"), `provider_message_id: str | None`,
`started_at`, `completed_at: datetime | None`, `outcome:
DeliveryOutcome`, `retryable: bool`, `error_code: str | None`,
`sanitized_error: str | None` (a short, provider-agnostic description —
never a raw provider exception message, which could contain the
destination or other PII), `response_metadata: dict | None` (JSONB, only
safe, non-PII fields — e.g. a provider's rate-limit-remaining header;
never headers containing credentials or the destination).

`DeliveryOutcome(StrEnum)`: `SUCCESS`, `RETRYABLE_FAILURE`,
`PERMANENT_FAILURE`, `CANCELLED`. Never persist: raw provider response
bodies that might contain PII, credentials, auth headers, the full
destination, or a duplicate copy of the rendered message (that already
lives on `NotificationMessage`).

## Status transition matrices

`OutboxStatus`: `PENDING → PROCESSING → {PROCESSED, PENDING (retry),
FAILED}`; `{PENDING, PROCESSING} → CANCELLED`. `MessageStatus`: `QUEUED →
SENDING → {SENT, RETRY_SCHEDULED, FAILED, SKIPPED}`; `RETRY_SCHEDULED →
SENDING` (next attempt); `SENT → DELIVERED` (only if a future transport
supports it); any pre-terminal state `→ CANCELLED` (explicit
cancellation). Enforce every transition through an explicit allowed-map
in the service layer (the exact same pattern
`AppointmentService._ALLOWED_TRANSITIONS` already established) — never an
unconditional field write.

## Transport abstraction

A `NotificationTransport` protocol/interface
(`backend/app/services/notification_transport.py`):
`send(message: NotificationMessage, *, destination_plaintext: str) ->
TransportResult`, where `TransportResult` carries `success: bool`,
`provider_message_id: str | None`, `retryable: bool`, `error_code: str |
None`, `sanitized_metadata: dict`. Provider-specific exceptions are caught
and translated at the transport boundary — a `NotificationDispatchService`
calling a transport never handles a raw provider SDK exception type
directly.

## Development transports

Two safe, non-network adapters, both explicitly forbidden from leaking
PII: `CaptureNotificationTransport` (default — records a
`SentTestNotification`-style row in a dedicated **test/dev-only** table or
in-memory structure the worker/tests can assert against; never writes to
stdout/stderr) and an in-memory fake used directly by unit/integration
tests (no DB round-trip needed for a pure unit test). If a console/log
transport is added at all for local manual debugging, it must **never**
log the destination or rendered body — at most an event type, message id,
and channel. No real SMTP client, no real SMS API client, no network call
of any kind, in any environment this task configures by default.

## Provider configuration

A minimal config abstraction for a *future* real provider, without adding
one now: `Settings` fields `notification_transport_mode: str` (default
`"development_capture"`), `notification_provider_name: str | None`
(default `None`), `notification_provider_enabled: bool` (default
`False`), `notification_provider_timeout_seconds: int` (default `10`).
No provider SDK dependency is added in this task — these fields exist
purely so a future task can wire in a real transport by adding a new
`NotificationTransport` implementation and flipping `notification_
transport_mode`, without touching the outbox/worker/message model layer
at all.

## Worker foundation

A **DB-backed** worker — no Redis/Celery/RQ/ARQ dependency, matching the
"PostgreSQL is the source of truth, Redis is only ever an optional
non-load-bearing optimization" principle already established by this
codebase's login-rate-limiter (`app.core.rate_limit`, fails open without
Redis). A new command/entrypoint (e.g. `backend/app/worker.py`, run via
`python -m app.worker` — define the exact invocation and, if useful,
add it as a new, clearly-labeled `worker` service in `docker-compose.yml`
with `profiles: ["worker"]`, mirroring `postgres-test`'s own `profiles:
["test"]` precedent for an opt-in-only service) polls the outbox in
bounded batches (`TenantNotificationSettings.worker_batch_size`, tenant
by tenant or globally — a single global polling loop scanning across all
tenants' due rows is the simpler foundation choice), processes a batch,
sleeps a fixed short interval, repeats, and shuts down gracefully on
SIGTERM (finish the current batch, do not claim a new one).

## Claiming and lease recovery

The claim query is the **first use of `FOR UPDATE SKIP LOCKED`** in this
codebase (extending, not contradicting, the existing plain-`FOR UPDATE`
precedent in `PatientRepository.get_by_id_for_update`/
`MembershipRepository.lock_active_owner_ids`):

```sql
SELECT id FROM notification_outbox
WHERE status = 'pending' AND available_at <= now()
ORDER BY available_at ASC
LIMIT :batch_size
FOR UPDATE SKIP LOCKED
```

followed by an atomic `UPDATE ... SET status = 'processing', locked_at =
now(), locked_by = :worker_id WHERE id IN (:claimed_ids)` in the same
transaction — two workers can never claim the same row, since `SKIP
LOCKED` makes a row already locked by another transaction simply
invisible to the second worker's claim query rather than blocking on it.
Stale-lease recovery (a separate, periodic reconciliation query -
`UPDATE ... SET status='pending' WHERE status='processing' AND locked_at
< now() - interval` — runs on a longer cadence than the main claim loop,
e.g. once per N claim cycles) resets `status`/`locked_at`/`locked_by`
without touching `attempt_count`.

## Retry policy

`max_attempts` (from `TenantNotificationSettings.max_retry_attempts`,
copied onto the outbox row at enqueue time). Exponential backoff:
`available_at = now() + timedelta(seconds=retry_backoff_base_seconds *
(2 ** (attempt_count - 1)))`, capped at a fixed foundation ceiling (e.g.
1 hour) so backoff cannot grow unbounded, with optional jitter (a small
random fraction of the computed delay) to avoid thundering-herd retries
across many simultaneously-failing messages — jitter is a nice-to-have,
not a correctness requirement; document it as such. A `RETRYABLE_FAILURE`
below `max_attempts` returns the outbox row to `PENDING` with the new
`available_at`; at or above `max_attempts`, or any `PERMANENT_FAILURE`
regardless of attempt count, the row/message move to `FAILED` (terminal —
no automatic further retry; a human may still trigger "Manual send/
resend," which is a **new** logical send, not a resumption of the same
exhausted attempt chain).

## Crash safety

This foundation provides **at-least-once** delivery-attempt processing
and **best-effort** exactly-once *logical message creation* (guaranteed by
the idempotency unique constraint) — it does **not** and cannot guarantee
exactly-once *external* delivery, since a crash between "provider call
succeeded" and "DB status update committed" is possible with any
transport that doesn't itself support an idempotency key the caller can
re-present. Document this honestly in `ARCHITECTURE.md`/`SECURITY.md`:
never claim guaranteed exactly-once external send. The development
transport used in this task is itself idempotent-safe in practice (it is
a DB/in-memory capture, not a real network call), so this limitation is
mostly forward-looking documentation for whenever a real provider is
added — a future provider integration should forward the message's own
`id` (or `idempotency_key`) as the provider's own idempotency key if that
provider supports one.

## Reminder generation strategy

**Decision: materialize reminder outbox rows at appointment create/
reschedule time** (Option A from the product brief), not a pure periodic
scanner. At `AppointmentService.create`/`reschedule`, for every enabled
`AppointmentReminderRule` matching the appointment's tenant/channel
policy, compute the due time and insert a `NotificationOutbox` row with
`available_at` set to that due time, in the **same transaction** as the
appointment mutation (see "Atomic outbox enqueue"). A **secondary,
periodic reconciliation scanner** (part of the same worker process, run
on a longer interval than the main claim loop) exists only for recovery —
e.g. a reminder rule was created *after* an appointment already existed,
or a bulk data-repair scenario — never as the primary generation path.
This avoids relying on OS cron as a sole source of truth (the worker
process itself, polling PostgreSQL, is the source of truth; whatever
schedules the worker process to run — a systemd timer, a Docker restart
policy, cron invoking the entrypoint — is deployment-detail, not a
correctness dependency).

## Reminder invalidation

Reschedule: all pending (`PENDING`/`PROCESSING`) reminder outbox rows for
the appointment are marked `CANCELLED` in the same transaction as the
reschedule mutation, and new reminder rows are generated against the new
`starts_at` and the appointment's new `version` (so their idempotency
keys naturally differ from the cancelled ones — no key collision).
Already-`PROCESSED` reminder history rows are never touched — they remain
as an accurate historical record of what was actually sent before the
reschedule. Cancel: same invalidation for all pending reminders, plus
(per tenant policy) a `notification.cancelled`... — i.e. an
`appointment.cancelled` outbox row may itself be enqueued if the setting
is on. Complete/no-show: pending reminders are cancelled (there is no
reason to remind about an appointment that already happened), no new
notification is enqueued by default.

## Due-time races

A worker claiming a reminder row **re-checks the appointment's current
status and version** immediately before calling the transport — if the
appointment has since been cancelled, rescheduled to a different version,
or the message's own snapshot is otherwise stale, the worker marks the
message `SKIPPED` (not `CANCELLED` — the distinction from "Notification
message model" above: nobody explicitly cancelled *this* message, it
simply became moot) and makes **no transport call at all**. This
eligibility re-check plus the outbox-cancellation-on-reschedule/cancel
above together bound the race window to "worker claimed a row, then the
appointment changed before the worker's own re-check ran" — an
unavoidable, explicitly-documented residual race inherent to any
asynchronous worker, not a correctness bug.

## Manual send/resend

Authorized actions: send-confirmation-now, send-reminder-now
(irrespective of the rule schedule), resend-failed-message,
cancel-queued-message. All require CSRF, role authorization (see
"Authorization matrix"), and go through the **same** outbox/idempotency
path as an automatic trigger — a manual resend uses the
`notification.manual_resend` event key (distinct idempotency key from the
original), never bypasses the outbox to call a transport directly. A
resend requires a short reason category (mirroring the MED-006
duplicate-override-reason precedent) for audit clarity. **No endpoint
accepts an arbitrary destination override** — every send uses the
snapshotted/current eligible destination per the destination-source
policy above; staff cannot use this system to message an arbitrary phone
number or email address.

## Preview

A template-preview endpoint renders against either a fully-synthetic
context (always available to any role permitted to view templates) or a
specific real appointment's context (only for a caller who could already
view that appointment under existing authorization — the preview
endpoint performs the identical authorization check `AppointmentService
.get` already performs, never a separate weaker check). Preview never
sends, never creates an outbox row, never creates a delivery attempt, and
never returns more PII than the normal appointment/patient detail view
already would for that caller's role.

## Authorization matrix

Using only the real five `MembershipRole` values.

| Operation | OWNER | MANAGER | OPERATOR | CONTENT_EDITOR | AUDITOR |
|---|---|---|---|---|---|
| View tenant notification settings | yes | yes | yes | no | yes |
| Edit tenant notification settings | yes | yes | no | no | no |
| View reminder rules | yes | yes | yes | no | yes |
| Edit reminder rules | yes | yes | no | no | no |
| View templates | yes | yes | yes | yes | yes |
| Edit templates | yes | yes | no | yes | no |
| Preview templates (synthetic) | yes | yes | yes | yes | yes |
| Preview templates (real appointment) | yes | yes | yes | no | no |
| View appointment/patient notification history | yes | yes | yes | no | yes (masked) |
| Manual send / send reminder now | yes | yes | yes | no | no |
| Resend failed | yes | yes | limited\* | no | no |
| Cancel queued | yes | yes | yes | no | no |
| View delivery errors (sanitized) | yes | yes | yes | no | yes (masked) |
| View masked destination | yes | yes | yes | no | yes |
| View rendered message body | yes | yes | yes | no | no |
| Update patient communication preferences | yes | yes | yes | no | no |

\*`OPERATOR` resend is limited to messages tied to appointments they have
ordinary `CALENDAR_WRITE_ROLES` access to (i.e. no special elevation
beyond what they can already do to the appointment itself) — never
global/cross-provider resend authority.

New role-set constants in `app.core.authorization`, following the exact
`PATIENT_*_ROLES` naming shape: `NOTIFICATION_SETTINGS_READ_ROLES =
{OWNER, MANAGER, OPERATOR, AUDITOR}`, `NOTIFICATION_SETTINGS_WRITE_ROLES =
{OWNER, MANAGER}`, `NOTIFICATION_TEMPLATE_READ_ROLES = READ_ROLES` (every
role — templates carry no PII by themselves, only variable placeholders),
`NOTIFICATION_TEMPLATE_WRITE_ROLES = {OWNER, MANAGER, CONTENT_EDITOR}`,
`NOTIFICATION_HISTORY_READ_ROLES = {OWNER, MANAGER, OPERATOR, AUDITOR}`,
`NOTIFICATION_SEND_ROLES = {OWNER, MANAGER, OPERATOR}`,
`NOTIFICATION_BODY_VISIBLE_ROLES = {OWNER, MANAGER, OPERATOR}` (mirrors
`CALENDAR_CONTACT_VISIBLE_ROLES`/`PATIENT_CONTACT_VISIBLE_ROLES`
precedent — `AUDITOR` sees masked/redacted history, never the raw body).
`CONTENT_EDITOR` gets template read/write only — no destination, no
history, no send authority, no PII — a narrow, deliberate exception to
the "CONTENT_EDITOR has zero PII access" pattern MED-006 established,
justified because template *content* (subject/body with placeholder
variables, never a rendered instance with real PII) is not patient data.

## Field-level visibility

Centralized serialization per response shape, following the proven
`_serialize()` chokepoint pattern from `app.api.appointments`/
`app.api.patients` exactly: `NotificationMessageDetailRead` (full, only
for `NOTIFICATION_BODY_VISIBLE_ROLES`) vs `NotificationMessageRestrictedRead`
(masked destination, no rendered body, sanitized status only — for
`AUDITOR`). Delivery-attempt detail schemas never include
`response_metadata`/raw provider fields for a restricted caller. No route
calls the "full" schema's `model_validate` directly from outside its
owning serializer function.

## Audit requirements

Reuses `app.core.audit` exactly. Minimum events: `notification
.settings_updated`, `notification.reminder_rule_created`, `notification
.reminder_rule_updated`, `notification.template_created`, `notification
.template_updated`, `notification.queued`, `notification.sent`,
`notification.delivery_failed`, `notification.retry_scheduled`,
`notification.cancelled`, `notification.manual_send_requested`,
`notification.manual_retry_requested`, `notification.preference_updated`,
`notification.outbox_recovered`. `target_resource_type` values: singular
lowercase nouns matching the resource — `"notification"` for message/
outbox events, `"notification_template"`, `"reminder_rule"`,
`"notification_settings"`, `"patient_communication_preference"`. Never
audit every worker poll — only state changes. Safe metadata only (message
id, appointment id, patient id, channel, event type, status, attempt
number, sanitized error code, actor, tenant, template id/version, rule
id) — never destination plaintext, rendered body, subject with PII,
patient name, phone, email, provider response body, credentials, or
secrets. Success audit only after committed state, exactly like every
other domain in this codebase.

## API surface

Following `/api/v1` conventions exactly (`Depends(get_tenant_context)`,
`Depends(require_csrf)` on every mutating route, `{items, total, limit,
offset}` list envelope).

* `GET /api/v1/notification-settings`, `PATCH /api/v1/notification-settings`
* `GET /api/v1/reminder-rules`, `POST /api/v1/reminder-rules`, `PATCH
  /api/v1/reminder-rules/{rule_id}`, `POST /api/v1/reminder-rules/
  {rule_id}/deactivate`, `POST /api/v1/reminder-rules/{rule_id}/reactivate`
* `GET /api/v1/notification-templates`, `POST /api/v1/notification-
  templates`, `GET /api/v1/notification-templates/{template_id}`, `PATCH
  /api/v1/notification-templates/{template_id}`, `POST /api/v1/
  notification-templates/preview`
* `GET /api/v1/appointments/{appointment_id}/notifications`, `POST
  /api/v1/appointments/{appointment_id}/notifications/send`, `POST
  /api/v1/appointments/{appointment_id}/notifications/reminder`
* `GET /api/v1/notifications/{notification_id}`, `POST /api/v1/
  notifications/{notification_id}/retry`, `POST /api/v1/notifications/
  {notification_id}/cancel`
* `GET /api/v1/patients/{patient_id}/communication-preferences`, `PATCH
  /api/v1/patients/{patient_id}/communication-preferences`
* `GET /api/v1/patients/{patient_id}/notifications`

No unrestricted internal worker-control endpoint is exposed — if any
operational status endpoint is added (e.g. "how many pending outbox rows
right now"), it is read-only, role-gated to `OWNER`/`MANAGER`, and never
allows triggering a claim/send cycle on demand from the API.

## Mutation security

Every mutation: authenticated session, active tenant context, role
authorization (service-layer authoritative), CSRF, Pydantic validation
(`extra="forbid"`), optimistic concurrency where a `version` column
exists, one service-owned transaction, idempotency where applicable, safe
audit after commit, controlled rollback. A client never sets: `tenant_id`,
raw `status`, `attempt_count`, `provider_message_id`, the encrypted
destination, `locked_at`/`locked_by`, any timestamp, or the audit actor.
Idempotency keys are always server-derived — no client-supplied
idempotency key in this foundation's API surface.

## Error contract

New `NotificationConflictError(ConflictError)` — `__init__(self, message:
str, code: str)`, copy-shaped like `CalendarConflictError`/
`PatientConflictError`, not a shared generic base (matches this
codebase's established precedent of NOT factoring these into one
parameterized class). Codes: `notification_settings_not_found` (404 via
plain `NotFoundError`, not this class), `notification_channel_disabled`,
`notification_preference_disabled`, `notification_destination_missing`,
`notification_template_not_found` (404), `notification_template_disabled`,
`notification_template_invalid`, `notification_unknown_variable`,
`notification_already_queued` (used only if idempotency needs a rare
explicit surfaced case beyond the silent-success default),
`notification_not_sendable`, `notification_already_sent`,
`notification_cancelled`, `notification_retry_exhausted`,
`notification_delivery_failed`, `notification_transport_unavailable`,
`notification_outbox_conflict`, `notification_stale`, `reminder_rule_
conflict`, `reminder_not_due`, `appointment_not_eligible_for_notification`,
`stale_version` (reused verbatim, matching the codebase-wide convention).
Never return a raw transport exception or database error; never reveal
cross-tenant existence (404, never 403, for any cross-tenant lookup).

## Database and migration

One new Alembic revision, `down_revision = "3f1a9c7d2b6e"` (verify this
is still the actual current head at implementation time — if another
task has merged a new head, rebase the revision chain accordingly, never
by editing `3f1a9c7d2b6e` itself). Adds: `tenant_notification_settings`,
`patient_communication_preferences`, `appointment_reminder_rules`,
`notification_templates`, `notification_outbox`, `notification_messages`,
`notification_delivery_attempts`. No new column on `appointments` or
`patients`. Existing tenants get `tenant_notification_settings` via an
**application-level get-or-create** the first time any notification-aware
code path touches that tenant (never a migration-time bulk insert
guessing at every existing tenant row, though a migration-time backfill
is also acceptable if simpler — pick one, document it, and if a backfill
is chosen, it must use only safe, universal defaults, never inferring
tenant-specific values). Existing patients may get a default
`patient_communication_preference` row via a safe backfill (see "Patient
communication preferences" above — this one is safe to backfill since
every value is a universal default, unlike tenant-specific settings).
Full symmetric `downgrade()`. Every constraint named per the `ck_`/`uq_`/
`ix_`/`ex_` convention.

## Constraints

Minimum: tenant FKs everywhere; `uq_patient_communication_preferences_
patient` (one row per patient); `tenant_notification_settings.tenant_id`
as its own PK (one row per tenant, same shape as `PatientNumberCounter`);
partial-unique for active reminder rules and enabled templates (per
above); `uq_notification_outbox_tenant_idempotency_key`; `uq_notification_
messages_idempotency_key` (denormalized copy, or omit if the outbox's key
is sufficient — avoid a redundant constraint if the message always has
exactly one outbox row and the relationship is 1:1); positive
`offset_minutes`/`max_attempts`/`attempt_number`; `version >= 1` on every
versioned table (matching `ck_appointments_version_positive`/
`ck_patients_version_positive` exactly); valid, explicit status-value
`CHECK` constraints matching each enum's plain-`VARCHAR` (`native_enum=
False`) convention.

## Repository architecture

`TenantNotificationSettingsRepository`, `PatientCommunicationPreference
Repository`, `ReminderRuleRepository`, `NotificationTemplateRepository`,
`NotificationOutboxRepository` (including the `FOR UPDATE SKIP LOCKED`
claim query and the stale-lease-recovery query),
`NotificationMessageRepository`, `NotificationDeliveryAttemptRepository`.
All tenant-scoped, single-query lookups (never unscoped-then-compare), no
autonomous commits, no transport calls, no template rendering, no
encryption/decryption — those stay in the service layer, matching every
existing repository in this codebase exactly.

## Service architecture

`NotificationSettingsService`, `PatientCommunicationPreferenceService`,
`ReminderRuleService`, `NotificationTemplateService` (validation +
rendering, using the sandboxed Jinja environment), `NotificationOutbox
Service` (enqueue, called from `AppointmentService`'s existing mutation
methods), `NotificationDispatchService` (claim → render-if-needed → send
→ record attempt → update message/outbox status — the worker's core
loop body), `NotificationWorkerService` (the polling loop, batch
management, lease recovery, graceful shutdown), `ReminderSchedulingService`
(materializes reminder outbox rows at create/reschedule). Authorization,
policy evaluation, destination resolution/encryption, idempotency,
transactions, retries, and audit all live here — never in an API route,
never in a repository, matching the established boundary exactly.

## Appointment integration

Exact `AppointmentService` methods this task touches: `create` (enqueue
`appointment.created` if enabled; enqueue `appointment.confirmed`
instead/also if `automatic_confirmation_enabled`; materialize reminder
rows), `confirm` (enqueue `appointment.confirmed`), `reschedule` (cancel
obsolete pending reminders; enqueue `appointment.rescheduled`;
re-materialize reminders against the new `starts_at`/version), `cancel`
(cancel all pending notifications for this appointment; enqueue
`appointment.cancelled` if enabled), `complete`/`no_show` (cancel pending
reminders only — no patient-facing notification by default). Every one of
these insertions happens inside that method's **existing** transaction,
immediately before its existing `self._db.commit()` — this task edits
each of those six methods to add outbox/reminder statements, but never
changes their existing validation, authorization, or audit behavior. No
transport call ever happens inside an `AppointmentService` method — only
an outbox row is written; the worker sends later, out-of-band.

## Frontend

`/settings/notifications` (tenant settings — channel toggles, automatic
confirmation, retry policy, sender name, default locale;
version/stale-conflict handling; role-aware controls, matching
`/settings/rooms`'s established page shape). `/settings/notification-
templates` (list by event/channel/locale; edit subject/body; a variable-
allowlist help panel; safe preview; validation errors; enabled toggle;
`CONTENT_EDITOR` can reach this page, unlike every other `/settings/*`
page in this codebase). `/settings/reminder-rules` (list/create/edit/
activate/deactivate; channel; offset; duplicate-rule-conflict surfaced
clearly; reject non-positive offsets client-side too, mirroring backend
validation). Appointment detail (within `/calendar`) gains a notification-
history panel: status, channel, event type, masked destination, queued/
sent/failed timestamps, attempt count, sanitized error code, manual
send/retry/cancel actions, permission-aware. Patient profile
(`/patients/{patientId}`) gains a communication-preferences section:
email/SMS toggles, preferred channel, per-event toggles,
version/stale-conflict handling. A `frontend/app/lib/notifications-api.ts`
typed client mirrors `calendar-api.ts`/`patients-api.ts` conventions
exactly (snake_case, `apiFetch<T>`, `toQuery`).

## Frontend privacy

No destination plaintext in any URL, `localStorage`, `sessionStorage`, or
console log. No rendered message body persisted in browser storage. No
provider raw response ever reaches the UI. Only the masked destination
the API already returns is ever displayed. No frontend control allows
entering an arbitrary recipient. Sensitive preview state is cleared after
use/navigation-away, matching MED-006's own frontend-privacy precedent.

## Testing scope

**Unit**: tenant-local reminder due-time calculation (fixed-clock,
injected `today`/`now`, mirroring MED-006's own `validate_date_of_birth_
not_future` pattern — never a real wall-clock-dependent test); DST
spring-forward/fall-back display formatting (due-time math itself is
UTC-only and DST-independent per "Tenant timezone and DST" above — the
DST-sensitive unit tests target *template rendering* of a local date/time,
not due-time arithmetic); reminder-offset boundary validation; template
variable-allowlist extraction and unknown-variable rejection under
`StrictUndefined`; sandboxed-renderer restriction tests (confirm no
attribute traversal/filesystem access is reachable); destination masking
per channel; destination encryption roundtrip/tamper detection (reusing
the exact test shapes MED-006 already wrote for `identifier_encryption`,
adapted to the new AAD); idempotency-key generation determinism; retry
backoff calculation and cap; max-attempt terminal behavior; stale-lease
detection boundary; every status-transition matrix (outbox and message);
appointment-event-to-notification-event mapping; reschedule/cancel
invalidation logic (pure function level where feasible); safe
error-sanitization (confirm a raw provider exception never survives to a
persisted `sanitized_error`). No real contact data anywhere in any
fixture.

**Integration** (real disposable Postgres, same `postgres-test` workflow):
settings get/update/defaults/tenant-isolation/authorization/CSRF/
optimistic-locking/audit; preferences get/update/role-restrictions/
tenant-isolation/no-marketing-semantics/audit-without-PII; templates
create/update/list/unique-dimension-conflict/unknown-variable-rejection/
disabled-template-fallback/safe-preview/tenant-isolation/authorization/
stale-version/audit; reminder rules create/update/deactivate/invalid-
offset/duplicate-rule-conflict/tenant-isolation/authorization/stale-
version; outbox atomicity (appointment mutation + outbox row in one
transaction; a failed mutation creates no outbox row; a duplicate API
retry creates exactly one outbox row via the idempotency constraint;
cancel/reschedule invalidates old reminders; complete/no-show cancels
reminders; cross-tenant isolation); delivery (fake transport success/
retryable/permanent failure; provider message id safe storage; no
destination/body in logs/audit; masked API response; unauthorized detail
restricted); appointment integration (created/confirmed/rescheduled/
cancelled/reminder-due/no-reminder-after-cancel/no-reminder-after-start/
preference-disabled/channel-disabled/destination-missing/manual-send/
resend/reschedule-race/stale-appointment-version/legacy-snapshot-only-
appointment); history (appointment and patient notification history,
pagination, deterministic ordering, tenant isolation, field-level
redaction).

**Concurrency** (real separate connections/threads, mirroring
`test_patient_concurrency.py`'s established shape exactly — never a
sequential simulation): duplicate-outbox-enqueue race (two near-
simultaneous triggering requests → exactly one outbox row, via the
idempotency constraint, not a lock); two workers claiming the same batch
window → no overlap (`SKIP LOCKED` proof, mirroring how MED-006 proved
`FOR UPDATE`'s blocking behavior with a real second connection); worker
claim vs. appointment cancellation race (claim happens, then cancel
commits, then the worker's own re-check must observe the cancellation and
`SKIP`, not send); stale-lease recovery under a simulated crashed worker
(a row manually left in `PROCESSING` past the lease window, recovered by
the next reconciliation pass); optimistic-lock races on settings/
templates/rules/preferences (exactly one winner, mirroring `test_
concurrent_update_same_expected_version_exactly_one_wins`).

**Frontend focused checks**: settings payload construction; reminder-
offset validation; template variable-allowlist help rendering; masked-
destination display; restricted-history rendering (no raw destination/
body for a role that shouldn't see it); retry/cancel action
role-gating; preference payload construction; stale-version handling; no
raw destination in any constructed URL; no message body written to
storage; no PII in console. Frontend lint/typecheck/build.

## Security requirements

Strict tenant isolation everywhere; role-based configuration/history
access exactly per the matrix above; encrypted destination at rest
(separate keys from MED-006's identifier keys); no plaintext destination
or rendered body in logs/audit; no provider secrets in the database ever;
no provider credentials reachable from the frontend; CSRF on every
mutation; existing stale-session/inactive-membership enforcement reused
unchanged; optimistic concurrency on every versioned mutation;
transactional outbox (atomic with the triggering business mutation);
DB-enforced idempotency (never application-only `exists()`); bounded
retries with a hard terminal `FAILED` state; stale-lease recovery; a
sandboxed, allowlisted template renderer with no code execution and no
filesystem/network access; no arbitrary recipient input anywhere; no
generic marketing/bulk-send path (this system cannot be repurposed into
one — there is no endpoint that accepts a caller-supplied recipient list);
no unrestricted worker-control API; sanitized transport-error storage; an
explicit, honest at-least-once (never claimed exactly-once external)
delivery semantics statement; no production provider enabled by default,
ever.

## Documentation requirements

Implementation must update, precisely and without overclaiming:

* **`ARCHITECTURE.md`** — a new "Appointment workflow and notifications"
  section (mirroring "Patient registry"'s structure: domain model,
  outbox/worker design, authorization matrix, known limitations); update
  the `notifications` "Planned modules" row to `(implemented — see
  "Appointment workflow and notifications")`, but qualify it precisely:
  the *pipeline* is implemented, not a real delivery provider; rewrite
  the ~line-421 `"**No email delivery exists.**"` bullet and the
  ~line-682 `"* No notification delivery..."` bullet to state the new,
  accurate boundary (pipeline implemented and tested end-to-end against
  a safe development transport; no real/production provider wired up).
* **`SECURITY.md`** — a new "Notifications threat model" section (named
  threats: destination exposure at rest/in transit/in logs, duplicate
  send via retry, worker double-claim, stale lease, template injection/
  code execution, arbitrary-recipient abuse, marketing-path abuse,
  cross-tenant history leakage — each with its specific mitigation and a
  pointer to the regression test proving it); rewrite the ~line-488 "No
  email delivery exists" bullet to the same accurate boundary as above.
* **`README.md`** — a new "Appointment workflow and notifications (local
  testing)" section mirroring the "Patient registry (local testing)"
  section's shape (migration step; the two new required `.env`/
  `.env.example` secret placeholders with the same insecure-default-only-
  in-development pattern MED-006 established; how to run the worker
  locally; how to inspect captured development-transport messages).

Never claim guaranteed delivery. Never claim exactly-once external send.
Never claim legal/marketing-consent compliance certification.

## Migration evidence requirements

Same disposable-Postgres workflow every prior task established. Validate,
in order: parent revision is `3f1a9c7d2b6e`; upgrade to the new head
succeeds; every new table present with its documented columns/
constraints; the partial-unique indexes for active reminder rules and
enabled templates behave correctly (direct-SQL proof, same style as
MED-006's tenant-scoped-identifier-uniqueness proof); the outbox
idempotency unique constraint rejects a duplicate key and allows a
different one; existing `appointments`/`patients` data is unaffected;
downgrade removes every MED-007 object cleanly; re-upgrade succeeds;
final head confirmed; explicit confirmation the normal development
database was never touched.

## Quality gates

All 12 existing gates plus a new worker-specific test category (unit +
integration + concurrency, all runnable via the existing `pytest`
invocation — no separate CI job is required unless implementation finds
one genuinely necessary). **All 713 existing backend tests and all 54
existing frontend focused checks must continue to pass unchanged.** No
fixed future total test count is mandated.

## Codex review

Incremental review, baseline = this task's own initialization commit
(created by this task). Never the MED-006 baseline, never FullBranch.
Same compact-evidence mechanism already built in `.ai-workflow/scripts/
run-review.ps1` (including its `-LiteralPath` fix for bracketed frontend
route file names, already committed) — reuse unmodified unless a genuine
new tooling gap is found, in which case follow the same
tooling-repair-only discipline already established (fix the tooling, not
product code, in a separate commit). Required: `ValidateProvenance`/
`ValidateDiffCollection`/`ValidateCompactEvidence`/changed-file-
completeness all PASS, no critical omissions, a completed verdict of
`APPROVED` with 0 findings before any push. On `CHANGES_REQUIRED`, stop
and report every finding exactly — never silently auto-repair beyond the
two-attempt limit `CLAUDE.md` already establishes.

## Acceptance criteria

Tenant notification settings are tenant-scoped with safe defaults;
communication preferences are patient-scoped, tenant-safe, and never a
marketing-consent system; templates are tenant/channel/event/locale
scoped with a sandboxed, allowlisted renderer that rejects unknown
variables; appointment mutation and outbox enqueue are atomic in one
transaction; duplicate enqueue is blocked by a DB uniqueness constraint,
never an application-only check; worker claims are `FOR UPDATE SKIP
LOCKED`-safe, proven under real concurrent connections; stale leases
recover without resetting attempt counts; retries are bounded with a
terminal `FAILED` state; no production transport is wired up by default;
the development transport never leaks PII; destinations are snapshotted
at enqueue time and encrypted at rest with dedicated (non-reused) keys;
every API response returns a masked destination, never plaintext;
rendered-body visibility is role-controlled; reminder due-time math is
UTC-safe and DST-independent by construction; reschedule/cancel/complete/
no-show invalidate obsolete pending reminders; a worker re-checks
appointment eligibility immediately before every send; preference and
channel settings are actually enforced before enqueue; manual resend is
authorized, idempotent, and reason-audited; no endpoint accepts an
arbitrary recipient; no marketing/bulk-send path exists anywhere; audit
payloads never contain PII; appointment and patient notification history
work with correct field-level redaction; settings/template/rule/
preference frontend pages work; migration upgrade/downgrade/re-upgrade
passes; concurrency tests prove claiming and idempotency behavior under
real races; the full quality-gate suite passes; Codex review is
`APPROVED` with 0 findings; reports are never committed; `.env` is
untouched; the normal development database is never used for validation;
no push/PR/merge/deploy happens without a separate, explicit instruction.

## Definition of Done

Settings/preferences/rules/templates models+services+APIs; sandboxed
renderer; transactional outbox with DB-enforced idempotency; notification
messages and delivery attempts; transport abstraction with a safe
development adapter; a DB-backed worker with `SKIP LOCKED` claiming,
bounded retry, and stale-lease recovery; reminder materialization and
invalidation wired into the six identified `AppointmentService` methods;
manual send/resend/cancel; the full authorization matrix; audit
integration; frontend settings/templates/reminder-rules/history/
preferences pages; migration implemented and validated; unit,
integration, concurrency, and frontend tests; documentation updated
honestly (no overclaiming); full quality gates passing; Codex `APPROVED`
with 0 findings; no report committed; no secret committed; `.env`
unchanged; normal dev DB unchanged; the implementation session stops
before any push/PR/merge/deploy unless separately, explicitly instructed
— matching every prior MED task's established handoff boundary exactly.

## Implementation sequence

1. Re-read `ARCHITECTURE.md`/`SECURITY.md`/this task in full immediately
   before starting (this specification may have been summarized by the
   time implementation begins — the actual file is authoritative).
2. Finalize the notification authorization matrix against the real
   `MembershipRole` values (re-verify unchanged).
3. Finalize event types and their exact `AppointmentService` integration
   points.
4. Finalize the destination/content privacy policy (encryption key
   naming, AAD construction, masking rule per channel).
5. Build the sandboxed template-renderer module first, with its own unit
   tests, before wiring it into any service — it must be independently
   correct and safe first (add `jinja2` to `pyproject.toml` here).
6. Build the destination encryption/masking wrapper (reusing
   `identifier_encryption`/`identifier_masking` verbatim) with its own
   unit tests.
7. Write the Alembic migration; validate against disposable Postgres.
8. Models.
9. Repositories (including the `SKIP LOCKED` claim query and stale-lease
   recovery query, each with an isolated concurrency test as soon as
   they exist — this is the highest-risk piece worth proving early).
10. `NotificationSettingsService`/`PatientCommunicationPreferenceService`/
    `ReminderRuleService`/`NotificationTemplateService`.
11. `NotificationOutboxService` (enqueue + idempotency).
12. Wire outbox enqueue into `AppointmentService.create`/`confirm`/
    `reschedule`/`cancel`/`complete`/`no_show`, one method at a time,
    with a regression test per method before moving to the next.
13. `ReminderSchedulingService` (materialization + invalidation).
14. Development transport(s).
15. `NotificationDispatchService` + `NotificationWorkerService`
    (claim → render → send → record → update, then the polling loop).
16. Manual send/resend/cancel + preview.
17. API schemas and routes.
18. Audit integration throughout (not bolted on at the end).
19. Backend unit tests (continuously, not only at the end).
20. Backend integration tests.
21. Concurrency/worker tests.
22. Frontend API client, settings page, reminder-rules page,
    templates page.
23. Frontend appointment-history panel and patient-preferences section.
24. Frontend focused checks.
25. Documentation (`ARCHITECTURE.md`/`SECURITY.md`/`README.md`) —
    including the required rewrites of the "no email delivery exists"
    claims, done honestly.
26. Migration validation (full list above).
27. Full quality gates.
28. Incremental Codex review (baseline = this task's init commit).
29. Small, logical local commits throughout (mirroring every prior MED
    task's multi-commit implementation history, never one giant commit).
30. Stop before push — wait for separate, explicit instruction.

## Explicit follow-up scope (not part of this task)

A real production email/SMS provider integration; push notifications;
two-way/inbound messaging; a patient portal; quiet-hours scheduling;
multi-version template history beyond simple optimistic-locked overwrite;
a lookup-hash index on destinations (only if a concrete future need
requires exact-match destination search); Redis-backed worker
optimization (if polling-interval latency ever proves insufficient);
marketing/bulk communication (explicitly out of scope forever unless a
separate, explicitly-scoped, human-approved task decides otherwise); any
clinical notification content of any kind.
