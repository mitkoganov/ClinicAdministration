# MED-006 — Patient Registry Foundation

**Status:** READY

**Branch:** `feature/med-006-patient-registry-foundation`

## Preconditions

This task builds on the approved and merged MED-002 (multi-tenant
foundation), MED-003 (clinic and staff administration), MED-004 (production
authentication and user identity), and MED-005 (appointments and calendar
foundation) work on `master` (merge commit `63a7ae768559793097e9c6a3ae5656b00583a725`,
PR #4). Implementation happens on `feature/med-006-patient-registry-foundation`,
branched from that commit.

`tasks/current/task.md` for MED-005 explicitly named this as the natural next
task twice: `"full patient registry (deferred to a future MED-006-style
task)"` and `"Never claim notifications, billing, or a full patient registry
exist."` This task is that deferred slice.

## Background

MED-005 gave every `Appointment` a **contact snapshot** —
`patient_display_name` (required), `patient_phone`/`patient_email`
(optional) — captured at booking time. There is still no searchable,
centralized, tenant-scoped record of "who is this patient" independent of
any one appointment. Front-desk staff cannot look up a returning patient,
cannot see their appointment history as a person rather than a list of
disconnected bookings, and every new appointment re-types the same contact
details from scratch with no de-duplication.

MED-006 introduces that central, tenant-scoped **Patient Registry** as an
**administrative identity and contact directory** — not a clinical record.
It links to `Appointment` via a new nullable `Appointment.patient_id`, while
preserving the existing per-appointment contact snapshot as an immutable
historical fact.

## Current architecture assumptions (read before implementing)

These are facts about the *existing* codebase this task must build on top
of, not aspirational design — re-verify them at implementation time.

* **Tenant model** (`backend/app/models/tenant.py`): `Tenant.id` is
  `Uuid(as_uuid=True)`, `Tenant.timezone` (added in MED-005) is the IANA
  timezone string every date/time calculation for that tenant resolves
  through. No `clinics` table exists; "clinic" is the user-facing term for
  `Tenant`. Every new tenant-scoped table in this task uses a `tenant_id`
  column (`ForeignKey("tenants.id")`), never `clinic_id`.
* **Membership model** (`backend/app/models/membership.py`):
  `MembershipRole(StrEnum)` has exactly five values —
  `OWNER = "owner"`, `MANAGER = "manager"`, `OPERATOR = "operator"`,
  `CONTENT_EDITOR = "content_editor"`, `AUDITOR = "auditor"`. Do not invent
  a sixth. `MembershipStatus(StrEnum)` is `ACTIVE`/`INACTIVE`.
  `TenantMembership.user_id` has **no** foreign key to `UserAccount.id`
  (deliberate, predates MED-004; released migrations are never edited).
* **User identity** (`backend/app/models/user_account.py`): `UserAccount`
  (MED-004) is the login identity; it carries no tenant-specific role.
  `created_by_user_id`/`updated_by_user_id`-style columns elsewhere in this
  codebase (e.g. `Appointment`) are bare `Uuid` columns with no FK,
  mirroring `TenantMembership.user_id`'s precedent — this task's `Patient`
  model follows the same precedent for its own actor columns.
* **Appointment model** (`backend/app/models/appointment.py`): already has
  `patient_display_name` (`String(200)`, not null,
  `ck_appointments_patient_display_name_not_blank`), `patient_phone`
  (`String(32)`, nullable, normalized via
  `app.models.appointment.normalize_patient_phone`), `patient_email`
  (`String(320)`, nullable, normalized via
  `app.models.user_account.normalize_email`), `notes` (`Text`, nullable,
  max 2000 via `ck_appointments_notes_length`), `version` (optimistic lock,
  `ck_appointments_version_positive`), `created_by_user_id`,
  `updated_by_user_id`. This task adds a nullable `patient_id` column to
  this table; it does **not** remove or rename any existing column.
* **ID type**: every model uses `Uuid(as_uuid=True)` primary keys with
  `default=uuid.uuid4` (never Postgres-native `UUID`, never a sequential
  integer PK).
* **Timestamps**: `DateTime(timezone=True)`, `server_default=func.now()`
  for `created_at`, additionally `onupdate=func.now()` for `updated_at`.
* **Enums**: every lifecycle/status column is a Python `StrEnum` mapped via
  `SAEnum(EnumClass, name=..., native_enum=False, length=<n>,
  values_callable=lambda enum_cls: [m.value for m in enum_cls])` — a plain
  `VARCHAR` + no DB `CHECK` (confirmed convention, e.g. `calendar_blocks
  .block_type`), never a native Postgres `ENUM` type. Status columns
  elsewhere in this codebase are consistently a **two-value**
  `ACTIVE`/`INACTIVE` enum (`TenantStatus`, `MembershipStatus`,
  `UserAccountStatus`, `ClinicRoomStatus`, `ServiceTypeStatus`,
  `ProviderScheduleStatus`) — this task's `PatientStatus` uses the same
  two-value shape (`ACTIVE`/`ARCHIVED`, see "Patient lifecycle" below),
  not a boolean flag and not a physical delete.
* **Constraint naming**: `ck_<table>_<description>` (CheckConstraint),
  `uq_<table>_<columns>` (UniqueConstraint), `ix_<table>_<columns>` (Index),
  `ex_<table>_<description>` (ExcludeConstraint, Postgres GiST only). No
  explicit `fk_` prefix convention exists — foreign keys are left with
  SQLAlchemy's default naming.
* **Authorization boundary**: the **service layer** is authoritative.
  `require_roles(*roles)` at the API layer
  (`backend/app/core/authorization.py`) is early-rejection convenience
  only; every service method independently calls `require_role(context,
  allowed_set)` before mutating, so a service stays safe even if a future
  caller (a background job, another service) bypasses the API layer.
  `require_role`/`require_roles` fail closed (`ForbiddenError`, 403) on a
  missing context, never a 500.
* **Cross-tenant 404 pattern**: every repository method takes `tenant_id`
  explicitly and issues **one** query with `tenant_id` in the `WHERE`
  clause (e.g. `AppointmentRepository.get_by_id(tenant_id, appointment_id)`)
  — never an unscoped lookup followed by a tenant comparison. A missing row
  and a foreign-tenant row are indistinguishable; the service raises
  `NotFoundError` (404) in both cases (see
  `backend/app/core/errors.py::NotFoundError`'s docstring — this is
  deliberate IDOR/enumeration prevention, not an oversight).
* **Error contract** (`backend/app/core/errors.py`): `AppError(message,
  status_code=500, code=None)` is the base; `code` is optional and additive
  — the JSON body is always `{"detail": ...}`, with `"code"` present only
  when set. Existing subclasses: `NotFoundError`(404), `ForbiddenError`
  (403), `ConflictError`(409), `UnauthorizedError`(401),
  `InvalidSessionError`(401, cookie-clearing marker), `RateLimitedError`
  (429), `InvalidTokenError`(400), `WeakPasswordError`(422),
  `CalendarConflictError(ConflictError)` — takes a **required** `code: str`
  (e.g. `CalendarConflictError("...", code="appointment_conflict")`). This
  task introduces an analogous `PatientConflictError(ConflictError)` (or
  reuses `CalendarConflictError`'s exact shape under a new name) for its own
  machine-readable 409 codes — do not overload `CalendarConflictError`
  itself across unrelated domains.
* **CSRF**: enforced via a FastAPI dependency, not a decorator —
  `dependencies=[Depends(require_csrf)]` from `app.core.csrf` on every
  mutating route. Header `X-CSRF-Token`, cookie `csrf_token`.
* **Audit** (`backend/app/core/audit.py`): `AuditEvent(event_type: str,
  actor_user_id: uuid.UUID | None, target_resource_type: str, outcome:
  AuditOutcome, tenant_id=None, target_resource_id=None,
  correlation_id=None)` fed to `emit_audit_event()` — a structured-logging
  sink only, no persistent audit store yet (documented, permitted interim
  design). Real event-name convention is dot-separated
  `"<resource>.<past_tense_verb>"`, all lowercase, `target_resource_type`
  singular lowercase noun with no dot (e.g. `"appointment.created"`,
  `"appointment.metadata_updated"`, `target_resource_type="appointment"`).
  This task's events (see "Audit requirements" below) follow the exact same
  shape with `target_resource_type="patient"` or `"patient_identifier"`.
  Success audit only after `db.commit()`; a rejected mutation emits an
  `AuditOutcome.REJECTED` event and never claims the mutation happened.
* **Pagination**: every existing list endpoint (rooms, service types,
  provider schedules, appointments, staff/memberships) uses plain
  `limit`/`offset` query parameters — never a cursor. Convention:
  `limit: int = Query(default=50, ge=1, le=200)`, `offset: int =
  Query(default=0, ge=0)` (the staff/membership endpoint alone uses
  `default=20`/`le=100` — MED-006 follows the more common `default=50,
  le=200` shape used by rooms/service-types/schedules/appointments). The
  response envelope is always `{items: [...], total: int, limit: int,
  offset: int}` (see `ClinicRoomList`, `AppointmentServiceTypeList`,
  `AppointmentList` in `backend/app/schemas/calendar.py`) — a
  `func.count()` query and a `.limit().offset()` query sharing the same
  filter conditions, both ordered deterministically
  (`.order_by(<column>.asc(), Model.id.asc())`).
* **No free-text search exists anywhere yet**. Every current list filter is
  an exact-match enum/UUID/date `Query(...)` parameter — there is no
  precedent for `ILIKE`, `pg_trgm`, or any text-search index in this
  codebase. This task is the first to need one; do not assume infrastructure
  that isn't there.
* **No encryption/HMAC/masking helper exists anywhere in `backend/app`**.
  Confirmed by direct search: the only cryptographic primitive currently in
  use is `hmac.compare_digest` for constant-time comparison of a hashed,
  high-entropy random session token (`app/core/session_tokens.py` — plain
  SHA-256, not a keyed HMAC, because the token itself is already
  high-entropy; this is a different problem from deterministically hashing
  a low-entropy identifier like an ЕГН, which **must** use a keyed
  HMAC to resist offline guessing). Password hashing (MED-004) uses
  Argon2id via `argon2-cffi` (`app/core/passwords.py`) — a one-way hash,
  not reversible encryption, and not reusable for identifiers that must be
  decryptable for authorized display. **`backend/pyproject.toml` has no
  `cryptography`/`pynacl`/`itsdangerous`/`passlib` dependency today** — this
  task must add `cryptography` (the maintained, widely-audited Python TLS/
  crypto library; already a transitive dependency of several packages in
  most Python environments, but not currently declared directly) to
  `[project] dependencies` and use its AEAD primitives (`AESGCM` from
  `cryptography.hazmat.primitives.ciphers.aead`) — do not hand-roll cipher
  construction.
* **Migration chain**: `698717db91c1` (tenant foundation) →
  `a3f7c9e21d05` (staff listing indexes) → `65f7891a7fc7` (authentication
  foundation) → `00e7f6cca017` (appointments and calendar foundation,
  current head). This task's migration's `down_revision` **must** be
  `"00e7f6cca017"`. Never edit any released migration.
* **Test factories**: `backend/tests/factories.py::Tenancy` — real `Tenant`
  rows (`tenant_a`, `tenant_b`, `inactive_tenant`) plus bare
  `uuid.uuid4()` user ids per role (`owner_a`, `manager_a`, `operator_a`,
  `content_editor_a`, `auditor_a`, `inactive_member_a`, `dual_member`,
  `stranger`, `owner_b`), built via a `_membership(db, tenant, user_id,
  role, status=ACTIVE)` helper. `backend/tests/calendar_factories.py
  ::CalendarTenancy` wraps `Tenancy` with calendar-specific fixtures
  (`room_a`, `service_type_a`, `schedules_a`) via a `@dataclass` +
  `@pytest.fixture` pair. This task follows the exact same layering: a new
  `backend/tests/patient_factories.py::PatientTenancy` (or similar) that
  wraps `Tenancy`, never a separate identity system.
* **Frontend structure**: `frontend/app/calendar/page.tsx` is a
  single-page authenticated route; `frontend/app/settings/<resource>/
  page.tsx` is the per-resource configuration pattern (`rooms/`,
  `service-types/`, `schedules/`, `blocks/`, `staff/`, `clinic/`,
  `security/`). `frontend/app/lib/api.ts` is the shared `apiFetch<T>()`
  wrapper (session cookie + CSRF header, dev-identity headers when
  configured, `ApiError{status, detail, code?}`). `frontend/app/lib/
  calendar-api.ts` is the per-domain typed client convention: snake_case
  fields mirroring backend schemas exactly (no camelCase translation),
  `XList = {items, total, limit, offset}`, `listX(params)`, `createX(...)`,
  `updateX(id, patch)`, resource-specific action POSTs. This task adds a
  new top-level `frontend/app/patients/` route (mirroring `calendar/`, not
  nested under `settings/`, since the patient registry is an operational
  daily-use screen, not a configuration screen) and a new
  `frontend/app/lib/patients-api.ts` following `calendar-api.ts`'s exact
  conventions.
* **ARCHITECTURE.md's "Planned modules" table** has no `patients` row yet
  — this task's implementation phase adds one (see "Documentation" below).
  **SECURITY.md** already states "No real patient data may be entered into
  this repository... at any stage of foundation development" — this
  remains true; only synthetic data is ever used, in code, tests, or local
  manual exploration.
* **No backlog/roadmap/task-index file exists** anywhere in this
  repository. `tasks/` contains only `tasks/current/task.md` (this file,
  rotated per task) and an empty `tasks/archive/`. This initialization task
  therefore touches no separate index file — do not create one.

## Goals

Add a centralized, tenant-scoped **Patient Registry** that becomes the
authoritative source for administrative patient identity and contact data,
while remaining a strictly administrative record — not a clinical one.

Minimal capabilities (all described in full below): create, view, edit,
archive/reactivate, search, filter, paginate, duplicate-detect, tenant-scope,
role-gate PII visibility, audit, link to appointments, provide a patient
picker in appointment create/edit, preserve historical appointment
snapshots unchanged, frontend registry + profile, PostgreSQL migration,
unit/integration/frontend tests, Codex review.

## Non-goals (explicit exclusions)

MED-006 does **not** implement, and must not be scope-crept into
implementing:

* medical examinations, clinical encounters, diagnoses, medical history/
  anamnesis, allergies, prescriptions, medications, lab results, imaging,
  medical documents, clinical notes;
* IVF treatment cycles, pregnancy records, consent-document workflow;
* insurance claims, billing, payments;
* external national registry integration (НЗИС, НЗОК), automatic ЕГН
  verification against any external system;
* public patient portal, patient self-login;
* email/SMS notifications, reminder delivery, chatbot booking;
* automatic destructive patient-record merge (see "Duplicate merge" below —
  detection and a manual-review marker only);
* production deployment.

`Patient.notes` (if included at all — see "Domain model" below) is
administrative front-desk context only (e.g. "prefers morning slots"),
never clinical information, mirroring `Appointment.notes`'s existing
documented boundary.

## Domain model

### `Patient` (new model, `backend/app/models/patient.py`)

Tenant-scoped, following every existing convention above (`Uuid(as_uuid=
True)` PK, `DateTime(timezone=True)` timestamps, `SAEnum(...,
native_enum=False, ...)` status).

| Field | Type | Nullable | Notes |
|---|---|---|---|
| `id` | `Uuid` | no | PK, `default=uuid.uuid4` |
| `tenant_id` | `Uuid` | no | `ForeignKey("tenants.id")` |
| `patient_number` | `String(20)` | no | server-generated, immutable, unique per tenant (`uq_patients_tenant_patient_number`) — see "Patient number policy" |
| `first_name` | `String(200)` | no | non-blank (`ck_patients_first_name_not_blank`, mirrors `ck_appointments_patient_display_name_not_blank`) |
| `middle_name` | `String(200)` | yes | |
| `last_name` | `String(200)` | no | non-blank (`ck_patients_last_name_not_blank`) |
| `preferred_name` | `String(200)` | yes | display override, e.g. a nickname |
| `date_of_birth` | `Date` | yes | never required — see "Minimal record" below |
| `administrative_sex` | `SAEnum(PatientAdministrativeSex, native_enum=False)` | yes | see "Sex / administrative gender" |
| `primary_phone` | `String(32)` | yes | normalized via the **same** `app.models.appointment.normalize_patient_phone` helper (reused, not duplicated) |
| `secondary_phone` | `String(32)` | yes | same normalization |
| `email` | `String(320)` | yes | normalized via the **same** `app.models.user_account.normalize_email` helper (reused) |
| `address_line1` | `String(200)` | yes | |
| `address_line2` | `String(200)` | yes | |
| `city` | `String(120)` | yes | |
| `postal_code` | `String(20)` | yes | |
| `country_code` | `String(2)` | yes | ISO 3166-1 alpha-2, validated |
| `notes` | `Text` | yes | administrative only, max 1000 chars (`ck_patients_notes_length`) |
| `status` | `SAEnum(PatientStatus, native_enum=False)` | no | `ACTIVE` / `ARCHIVED`, default `ACTIVE` |
| `archived_at` | `DateTime(timezone=True)` | yes | set exactly when `status` transitions to `ARCHIVED`, cleared on reactivation |
| `archive_reason` | `String(300)` | yes | free text, administrative only |
| `duplicate_of_patient_id` | `Uuid` | yes | `ForeignKey("patients.id")`, nullable manual-review marker — see "Duplicate merge" |
| `created_by_user_id` | `Uuid` | no | bare column, no FK — mirrors `Appointment.created_by_user_id`/`TenantMembership.user_id` precedent |
| `updated_by_user_id` | `Uuid` | yes | same precedent |
| `version` | `int` | no | optimistic lock, default `1`, `ck_patients_version_positive` — mirrors `Appointment.version` exactly |
| `created_at` | `DateTime(timezone=True)` | no | `server_default=func.now()` |
| `updated_at` | `DateTime(timezone=True)` | no | `server_default=func.now()`, `onupdate=func.now()` |

Indexes: `ix_patients_tenant_id`, `ix_patients_tenant_id_status` (mirrors
`ix_tenant_memberships_tenant_id_status`), a normalized-name search index
(see "Search design").

```python
class PatientStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"

class PatientAdministrativeSex(StrEnum):
    FEMALE = "female"
    MALE = "male"
    OTHER = "other"
    UNKNOWN = "unknown"
```

`PatientAdministrativeSex` exists only because at least one current or
near-term scheduling/identity need requires it (task discretion at
implementation time — if no such need materializes, the field may ship as
unused-but-present rather than driving any behavior; it must never be
inferred from ЕГН and silently override an explicitly entered value — an
ЕГН-derived hint is at most a suggested default on the create form, never
authoritative, and the UI must label it as a suggestion).

### Minimal record

A `Patient` may be created with only: a name (first + last; middle/
preferred optional) and **at least one** contact point (`primary_phone` OR
`email`) OR a `date_of_birth`. `date_of_birth` and every identifier are
optional. This still prevents a fully-empty "ghost" record: the service
layer's create validation requires name (non-blank first+last) **and** at
least one of `{primary_phone, secondary_phone, email, date_of_birth}` —
raise `422 insufficient_patient_data` otherwise. No national identifier is
ever required to create a patient.

### `PatientIdentifier` (new model, `backend/app/repositories/patient_identifier.py`
/ `backend/app/models/patient_identifier.py`)

**Decision: a separate table (Option B from the product brief), not fields
on `Patient`.** Rationale, to be echoed in `ARCHITECTURE.md`: a patient may
plausibly need more than one identifier type over time (ЕГН now, a foreign
passport later, a ЛНЧ if residency status changes); a separate table gives
clean per-identifier uniqueness scoping, per-identifier audit rows, and lets
identifier types be added later (a new `identifier_type` enum value plus a
new row) without a schema migration touching `Patient` itself. This is a
one-time complexity cost (one extra join for "does this patient have an
ЕГН") that pays for itself the first time a second identifier type is
needed — putting multiple identifier slots directly on `Patient` (e.g.
`egn_ciphertext`, `lnch_ciphertext`, ...) would require a schema migration
per new type and complicate the "at most one active identifier of type X
per patient" invariant.

| Field | Type | Nullable | Notes |
|---|---|---|---|
| `id` | `Uuid` | no | PK |
| `tenant_id` | `Uuid` | no | `ForeignKey("tenants.id")` — denormalized from `patient.tenant_id` deliberately, so every uniqueness/lookup query stays single-table and tenant-scoped without a join, mirroring how `Appointment.tenant_id` is stored directly rather than derived through `service_type_id` |
| `patient_id` | `Uuid` | no | `ForeignKey("patients.id")` |
| `identifier_type` | `SAEnum(PatientIdentifierType, native_enum=False)` | no | `EGN` / `LNCH` / `FOREIGN` / `OTHER` |
| `ciphertext` | `Text` | no | versioned AEAD envelope — see "Identifier encryption" |
| `lookup_hash` | `String(64)` | no | keyed HMAC-SHA256, hex-encoded (64 chars) — see "Deterministic lookup hash" |
| `masked_suffix` | `String(8)` | no | pre-computed masked display value, e.g. `"******1234"` — see "Identifier masking" |
| `issuing_country` | `String(2)` | yes | ISO 3166-1 alpha-2, relevant for `FOREIGN`/`OTHER` |
| `status` | `SAEnum(PatientIdentifierStatus, native_enum=False)` | no | `ACTIVE` / `SUPERSEDED`, default `ACTIVE` — a replaced identifier is marked `SUPERSEDED`, never deleted, preserving audit history |
| `created_at` | `DateTime(timezone=True)` | no | |
| `created_by_user_id` | `Uuid` | no | bare column, no FK |

Constraints: `uq_patient_identifiers_tenant_lookup_hash_active` — a
**partial** unique index on `(tenant_id, lookup_hash) WHERE status =
'active'`, so uniqueness applies only among active identifiers (a
superseded one no longer blocks reuse); `ix_patient_identifiers_patient_id`;
`ix_patient_identifiers_tenant_id`. No plaintext column exists anywhere in
this table — `ciphertext` and `lookup_hash` are the only representations
persisted.

```python
class PatientIdentifierType(StrEnum):
    EGN = "egn"
    LNCH = "lnch"
    FOREIGN = "foreign"
    OTHER = "other"

class PatientIdentifierStatus(StrEnum):
    ACTIVE = "active"
    SUPERSEDED = "superseded"
```

### `PatientNumberCounter` (new model, tenant-scoped sequence table)

See "Patient number policy" below for why this exists instead of
`MAX(patient_number) + 1` or a bare global sequence.

| Field | Type | Nullable | Notes |
|---|---|---|---|
| `tenant_id` | `Uuid` | no | PK **and** `ForeignKey("tenants.id")` — one counter row per tenant |
| `next_value` | `BigInteger` | no | default `1` |

### `Appointment.patient_id` (new nullable column on the existing table)

`patient_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True),
ForeignKey("patients.id"), nullable=True)` plus
`ix_appointments_tenant_id_patient_id`. Nullable — see "Legacy appointment
compatibility" and "Appointment create compatibility" below. No existing
`Appointment` column is renamed, removed, or made non-nullable.

## Patient number policy

Tenant-scoped, human-readable, server-generated, immutable, never
client-supplied, never derived from or containing a national identifier.

**Format**: `"P-" + zero-padded 6-digit tenant-local sequence`, e.g.
`"P-000001"`, `"P-000042"`. Chosen over a bare number (ambiguous with a
phone extension in speech) and over a random short code (not sequential,
harder for staff to sanity-check "this is roughly our Nth patient", and
loses the free duplicate-typo detection a sequential number gives when
misread over the phone). Capped at 999,999 patients per tenant before a
7th digit is needed — the `BigInteger` counter has no such cap; only the
zero-padding width would need revisiting far in the future, and that is
an additive, non-breaking format change (existing numbers stay valid).

**Race-safety**: uses the new `PatientNumberCounter` table, one row per
tenant. Allocation happens inside the same DB transaction as the `Patient`
insert:

```sql
INSERT INTO patient_number_counters (tenant_id, next_value)
VALUES (:tenant_id, 2)
ON CONFLICT (tenant_id) DO UPDATE
  SET next_value = patient_number_counters.next_value + 1
RETURNING next_value - 1;
```

This single atomic `UPSERT ... RETURNING` both lazily creates the
counter row for a tenant's first patient and atomically increments/reads
it for every subsequent one — the `UPDATE` branch takes a row-level lock
for the duration of the statement, so two concurrent creates for the same
tenant serialize on this one row and never observe the same `next_value`.
**Never** implement this as a separate `SELECT ... FOR UPDATE` then
`UPDATE` in two statements (a window exists between them under some
isolation levels); the single `INSERT ... ON CONFLICT ... RETURNING`
statement is atomic by construction. The unique constraint on
`(tenant_id, patient_number)` on `Patient` itself remains as a
defense-in-depth backstop (it must never actually fire in normal
operation — if it does, that indicates a bug in the counter logic, not a
legitimate retry path).

Immutability: `patient_number` has no PATCH-able field in
`PatientUpdate`/`PatientMetadataUpdate` schemas at all — not merely
ignored, but structurally absent, so `extra="forbid"` rejects any client
attempt to set or change it (mirrors `AppointmentMetadataUpdate` rejecting
`starts_at`/`provider_user_id`).

## Name and contact normalization

* **Names**: stored exactly as entered — no automatic title-casing, no
  transliteration. Unicode-aware `str.strip()` plus internal whitespace
  collapse (`re.sub(r"\s+", " ", value.strip())`) is the only normalization
  applied to the *stored* value, mirroring how `Appointment` names are
  handled today (task.md's own metadata-update validation already does a
  strip+blank check, not a case transform). Cyrillic and Latin scripts are
  both first-class — no encoding assumption beyond UTF-8 (already the
  project-wide default). Maximum length 200 per name field (matches
  `patient_display_name`'s existing `String(200)`).
* **Search normalization** (a *derived*, not stored-in-place, value — see
  "Search design"): casefold (`str.casefold()`, correct for both scripts,
  not `str.lower()`) plus the same whitespace-collapse, stored in a
  dedicated indexed column so the display value is never mutated by the
  need to search it.
* **Phones**: reuse `app.models.appointment.normalize_patient_phone`
  exactly (strip to digits + single leading `+`) — do not write a second,
  divergent phone-normalization function. Exact-match search only in this
  task (no fuzzy/partial phone matching) — see "Search design".
* **Email**: reuse `app.models.user_account.normalize_email` exactly
  (`strip().lower()`) — same reuse principle. Exact-match search only.
* **Address**: administrative-only, four plain fields (`address_line1/2`,
  `city`, `postal_code`, `country_code`) — no international address-
  validation engine, no geocoding. `country_code` validated as a two-letter
  ISO 3166-1 alpha-2 code (a fixed lookup table, not a live external
  service). Never used as a duplicate-detection signal (see "Duplicate
  strategy" — address is deliberately excluded from every match rule,
  since shared households would produce false positives).

## Sex / administrative gender

`administrative_sex` (`PatientAdministrativeSex`: `FEMALE`/`MALE`/`OTHER`/
`UNKNOWN`) is present on the model but entirely **optional** and **never
authoritative from an external source**. If ЕГН parsing surfaces a
sex-encoding hint (the 9th digit's parity — even = female, odd = male, per
the standard ЕГН algorithm), the create/edit **frontend form** may offer it
as a pre-filled suggestion the user can accept or override; the
**backend never overwrites an explicitly-set `administrative_sex` from an
ЕГН-derived hint**, and the API schema/service layer treats them as
completely independent fields with no coupling. This field exists to
support scheduling/identity display needs already implicit in
`practitioners`-adjacent product intent, not a clinical categorization —
do not add any other sensitive identity taxonomy beyond these four values
without a separate, explicitly-scoped task.

## National identifiers

### Identifier types (`PatientIdentifierType`)

`EGN` (Bulgarian national ID), `LNCH` (Bulgarian foreign-resident number),
`FOREIGN` (any other country's national ID, tagged with `issuing_country`),
`OTHER` (passport or any administrative identifier not covered above).
Model design (the `PatientIdentifier` table — see "Domain model") already
supports adding a fifth type later as a pure enum-value + data addition,
with no schema migration to `Patient` itself.

### ЕГН validation

Implemented as a pure, unit-testable validator
(`backend/app/core/patient_identifiers.py::validate_egn(value: str) ->
EgnDetails` or similar — exact module name at implementation discretion,
but it must be a `backend/app/core/` pure-function module with **zero**
database/service dependencies, following `app.core.slug`'s existing
"pure, independently unit-testable validator" precedent).

Required checks, in order, each with a distinct, testable failure mode:

1. **Format**: exactly 10 ASCII digits after normalization (strip
   whitespace only — no other transformation). Anything else →
   `invalid_national_identifier`.
2. **Encoded date**: digits 1–6 are `YYMMDD`. Month encoding carries the
   century: month `01–12` → 1900s, month `21–32` → 2000s (subtract 20),
   month `41–52` → 1800s (subtract 40). The resulting real calendar date
   (accounting for the correct century, leap years, and 28/29/30/31-day
   months) must exist — e.g. `YY=00, MM=32, DD=29` decodes to `2000-02-29`
   (valid, leap year) but `YY=01, MM=32, DD=29` (`2001-02-29`) must be
   rejected. This is the one part of the algorithm most naive
   implementations get wrong (treating month `21–32` as a modulo without
   checking day-of-month validity for the decoded century) — the unit
   tests in this task must include at least one boundary case per century
   band and one non-leap-year `Feb 29` rejection case.
3. **Checksum**: weights `[2, 4, 8, 5, 10, 9, 7, 3, 6]` applied to digits
   1–9, summed, `mod 11`; if the result is `10`, the check digit is `0`,
   otherwise the check digit equals the result. Compare against digit 10.
   Mismatch → `invalid_national_identifier`.

Return value (`EgnDetails` or equivalent) carries the decoded
`date_of_birth` and the sex-parity hint described above — both **derived,
advisory** facts, never persisted as a separate authoritative column (the
already-modeled `Patient.date_of_birth`/`administrative_sex` fields are
the only place either fact is ever stored, and only if the user accepts
the suggestion).

Never accept "any 10-digit string" as valid. Never use the raw ЕГН as a
primary key, as `patient_number`, or as an index key directly (only its
HMAC digest and its AEAD ciphertext are ever persisted or indexed).

### ЛНЧ validation

Same 10-digit/checksum shape as ЕГН (Bulgarian ЛНЧ reuses the same
checksum algorithm) but the encoded-date rule does not apply the same way
(ЛНЧ month digits are offset by 40 unconditionally, not date-decodable the
same way, and are not required to encode a real calendar date in every
issuing case) — implement `validate_lnch` as its own function with its own
tests; do not silently fall through ЕГН's date logic for it. If, at
implementation time, verified Bulgarian ЛНЧ validation rules cannot be
confirmed precisely enough to test deterministically, ЛНЧ may ship as
**format-and-checksum validation only** (10 digits + the shared checksum),
explicitly documented as a narrower validation than ЕГН's — never silently
claim full validation that wasn't actually implemented.

### `FOREIGN`/`OTHER` identifiers

No format validation beyond non-empty, reasonable maximum length (64
characters after normalization), and the same encryption/HMAC/masking
treatment as ЕГН/ЛНЧ. `issuing_country` is required when
`identifier_type` is `FOREIGN`, optional (and ignored if present) for
`OTHER`.

## Identifier encryption

**New abstraction required — none exists today** (confirmed by direct
search; see "Current architecture assumptions"). Introduce
`backend/app/core/identifier_encryption.py` (name at implementation
discretion, but a new `app/core/` module, not folded into `passwords.py`
or `session_tokens.py`, which solve different problems).

Add `cryptography` to `backend/pyproject.toml`'s `[project] dependencies`
(the standard, maintained Python crypto library — do not hand-roll AEAD
construction, do not pick an unmaintained alternative).

**Ciphertext envelope** (versioned, so a future key-rotation or algorithm
change never breaks decrypting older rows):

```
byte 0       : format version (0x01 for this task)
byte 1       : key id (0x01 for the single key this task ships with —
               present from day one specifically so a *future* rotation
               to key id 0x02 requires no envelope-format migration)
bytes 2–13   : 12-byte random nonce (AES-GCM standard nonce length)
bytes 14..   : AES-256-GCM ciphertext (includes the 16-byte auth tag)
```

Base64-encoded for storage in the `Text` column. AES-256-GCM via
`cryptography.hazmat.primitives.ciphers.aead.AESGCM` — authenticated
encryption (confidentiality + integrity in one primitive; a tampered
ciphertext fails to decrypt rather than silently returning garbage).

**Key sourcing**: a new `Settings` field (e.g.
`patient_identifier_encryption_key: str`), a base64-encoded 32-byte value,
loaded exclusively from the environment via Pydantic Settings (matching
every other secret in this codebase — "Secrets are supplied exclusively
through environment variables" per `SECURITY.md`). A `field_validator`
must reject a key that does not decode to exactly 32 bytes, and reject a
missing/empty value at `Settings()` construction time in any
non-development environment (mirroring the existing
`_validate_development_identity`/`_validate_cookie_security` fail-closed
pattern in `app/core/config.py`) — **no automatically generated ephemeral
key, ever**, and no hardcoded fallback key under any circumstance,
including tests (tests use an explicit, clearly-fake, non-secret test key
set only in test configuration/fixtures, never a real one, never committed
as anything resembling a production secret). This task's initialization
phase does **not** modify `.env` — implementation adds the new variable
name to `.env.example` with a placeholder value and documents it in
`README.md`, but a real value is a human's job, not this task's.

**Key rotation readiness**: the key-id byte in the envelope, plus a design
note (in `ARCHITECTURE.md`, added at implementation time) describing that
a future rotation adds a second key id to a small in-code key map,
re-encrypts existing rows lazily (on next write) or via a dedicated
follow-up migration task — this task ships only ever writing key id
`0x01` and reading whichever key id an envelope declares, from a
(for now single-entry) map.

**Failure modes**: decryption failure (wrong/missing key, corrupted
envelope, unsupported version byte) raises a domain error mapped to
`500 encryption_unavailable` (temporary path — likely `identifier_decryption_failed`
for row-specific corruption vs. `encryption_unavailable` for a missing/
invalid key entirely) — never a raw exception leaking cipher internals,
never a silent `None`/empty-string fallback that could be mistaken for "no
identifier".

**No plaintext identifier is ever**: persisted to any column, written to
any log line (structured or not), included in any audit payload, included
in any error message/response body, included in any URL/query string, or
present in any test fixture beyond a local in-memory value used to build a
synthetic ciphertext for that one test.

## Deterministic lookup hash

A **separate** secret from the encryption key (key separation is a
standard practice — compromising one must not compromise the other): a new
`Settings` field (e.g. `patient_identifier_lookup_hmac_key`), also a
base64-encoded 32-byte value, same fail-closed validation shape as the
encryption key.

`lookup_hash = hmac.new(hmac_key, f"{tenant_id}:{identifier_type}:
{normalized_value}".encode(), hashlib.sha256).hexdigest()` — **keyed**
HMAC-SHA256 (never unsalted/unkeyed SHA-256 on its own, which would be
offline-guessable for a 10-digit space). Tenant id and identifier type are
included in the HMAC input specifically so the same real-world identifier
produces **different** digests across tenants and across identifier types
— this is what makes "uniqueness per tenant" (see below) actually hold at
the database level via a single-column-family unique index, without a
separate global-uniqueness leak.

**Uniqueness scope: per tenant, not global.** The same person may have
independent `Patient` rows with the same underlying ЕГН in `tenant_a` and
`tenant_b` — this task's `PatientIdentifier.tenant_id` +
`lookup_hash` composite partial-unique index enforces "no two *active*
identifiers with the same digest within one tenant", and the HMAC's
tenant-scoped input additionally guarantees no accidental cross-tenant
collision could ever be mistaken for a match even if someone inspected the
raw hash values directly. Cross-tenant duplicate matching is explicitly
**out of scope** for this task (see "Duplicate strategy").

The raw identifier is **never** used as, or convertible from, any database
index — only `lookup_hash` is indexed/queried for exact-match lookup.
`lookup_hash` is never returned to the frontend in any response schema,
never logged, and never appears in an audit payload.

**Key rotation** for the HMAC key is a two-step migration-free process
(documented in `ARCHITECTURE.md`, not implemented in this task): a
rotation requires re-deriving every existing row's `lookup_hash` with the
new key in a background job before the old key can be retired, since — unlike
the encryption envelope — there is no per-row key-id tag on the hash
itself in this foundation slice; a future task may add one if rotation
frequency ends up requiring it.

## Identifier masking

`masked_suffix` is **pre-computed and stored** at write time (not
recomputed on every read) — e.g. `"******1234"` for a 10-digit ЕГН ending
`1234`. Rule: show the last 4 characters of the *normalized* value if its
length is `> 4`; if length is `<= 4`, show **zero** characters (fully
masked, e.g. `"****"` sized to the identifier's length) — a short
identifier's last 4 characters would otherwise reveal the entire value.
The masking character is `*`; the total displayed string length always
equals the real normalized length (not a fixed width), so the response
never leaks length information beyond what a fully-masked identifier
already would.

* A normal `PatientDetailRead` response returns only `masked_suffix` (plus
  `identifier_type`, `issuing_country`, `status`) for each identifier —
  never the ciphertext, never the lookup hash.
* **No full plaintext reveal endpoint exists in this task.** This is a
  deliberate foundation-stage limitation, not an oversight — document it
  explicitly in `ARCHITECTURE.md`'s "Known limitations" for this module,
  the same way MED-005 documents its own known limitations.
* The **replace-identifier** action (see "API surface") accepts a new
  plaintext value from an authorized caller and returns only the new
  `masked_suffix` — it never echoes the value back, so a client cannot use
  "edit" as a side-channel to read back what was stored.

## Contact data details

Covered inline under "Name and contact normalization" above (phones,
email) and "Domain model" (address fields) — no separate section needed
beyond what's already specified there. Field-level PII visibility for
these (who can see raw vs. masked contact data) is specified under
"Authorization and privacy" below, following exactly the same shape MED-005
already established for `patient_phone`/`patient_email` on `Appointment`.

## Duplicate detection

### Strategy

Two tiers, both **tenant-scoped only** (see "Deterministic lookup hash" —
no cross-tenant matching in this task):

**Exact duplicate checks** (block or hard-conflict, depending on which
signal fired):
* same tenant + active identifier `lookup_hash` → `409
  patient_identifier_conflict` (this is a **hard block**, not a warning —
  an active, unique identifier match means "this is provably the same
  person's registered ID", so there is no ambiguity to warn about).
* same tenant + normalized `primary_phone` or `secondary_phone` (exact
  match, either field against either field) → **strong duplicate warning**,
  not a hard block (a shared household/reception phone number is a
  realistic false-positive).
* same tenant + normalized `email` (exact match) → **strong duplicate
  warning**, not a hard block (same rationale as phone).
* same tenant + normalized-casefolded full name (`first_name` +
  `last_name`, `middle_name` ignored for this check) + same `date_of_birth`
  → **strong duplicate warning**.

**Probable duplicate checks** (lower-confidence, informational,
score-carrying, conservative — explicitly **not** a black-box ML model and
**not** an external service call):
* similar name (exact casefolded match on `last_name` **and** first 3
  characters of casefolded `first_name` match) + same `date_of_birth`.
* exact casefolded full-name match + same `primary_phone` (name matches
  but no DOB on file, phone corroborates).
* exact casefolded full-name match + same `email`.

A conservative fixed-weight scoring model is sufficient: each matching
signal above contributes a fixed point value (e.g. identifier=100,
phone=40, email=40, name+dob=60, name-prefix+dob=35,
name+phone-no-dob=30, name+email-no-dob=30); a candidate crosses the
"probable duplicate" threshold at, e.g., `>= 30` and the "strong duplicate
warning" threshold at `>= 60`; exact identifier match always short-circuits
to the hard `409` regardless of score. Do not build a generalized ML
scoring pipeline — a short, explicit, unit-tested scoring function is the
entire "engine" this task needs.

### Duplicate response

* Exact active-identifier conflict → `409
  patient_identifier_conflict` — no override possible for this one (an
  identifier conflict means the record already exists; the correct action
  is to find and use the existing record, not create a new one under
  override).
* Strong exact duplicate (phone/email/name+dob) → `409
  patient_duplicate_warning` **by default**, but the create/update request
  may include an explicit `duplicate_override: true` + `override_reason:
  str` (a short enum-like category string, e.g. `"confirmed_different_
  person"`, `"insufficient_evidence"`) to proceed anyway — only for roles
  permitted to override (see "Authorization matrix"). Without an override,
  the client receives the conflict and the list of candidates; the record
  is **not** created/updated.
* Probable duplicate (lower tier) → the create/update call still
  **succeeds** (`201`/`200`), but the response body includes a
  `duplicate_candidates: [...]` array as a non-blocking, machine-readable
  warning — the frontend surfaces this as a dismissible notice, not a
  blocking error.
* An unauthorized caller attempting `duplicate_override: true` → `403`
  (never silently downgraded to "proceed without override" — that would
  let an unauthorized request bypass the warning by accident).
* Every override use is audited (`patient.duplicate_override_used`) with
  the `override_reason` category and the count/ids of the candidates
  overridden — never the candidates' PII beyond their ids.

**Duplicate candidate response shape** (used in both the `409` body and
the non-blocking `duplicate_candidates` array) — deliberately minimal:

```json
{
  "patient_id": "...",
  "patient_number": "P-000042",
  "display_name": "...",
  "date_of_birth": "1990-01-01",   // present only if caller's role may see DOB
  "masked_phone": "***4567",       // present only if caller's role has contact visibility, else omitted
  "masked_email": "j***@***.com",  // same
  "match_reasons": ["same_phone", "same_name_dob"],
  "confidence_score": 70,
  "status": "active"
}
```

Never includes `national identifier` (raw or masked) in a duplicate
candidate — even the masked form is excluded here, since duplicate
checking does not require displaying identifiers, and every additional
field returned is additional attack surface for a search-as-enumeration
abuse pattern (see "Search authorization").

### Duplicate merge

**Not implemented in this task.** Scope is limited to detection, a
candidate list, and the manual-review marker (`Patient
.duplicate_of_patient_id`, settable via a dedicated, low-traffic
administrative action — not a general PATCH field — restricted to
`OWNER`/`MANAGER`). No appointment reassignment, no destructive merge, no
undo workflow. **Future-scope note** (to carry into `ARCHITECTURE.md`'s
"Planned modules" or a dedicated follow-up task): a true merge operation
would need to (a) reassign every `Appointment.patient_id` from the source
to the target record, (b) preserve a full source/target audit trail, (c)
define an explicit undo policy or an irreversible-with-confirmation
design, and (d) decide whether the "loser" record's identifiers survive as
`SUPERSEDED` rows on the target or remain attached to the (now archived)
source — none of which this task decides.

## Patient lifecycle

### Active/archive behavior

`Patient` is never hard-deleted — no `DELETE` endpoint exists at all, only
`archive`/`reactivate` actions, matching the "no cascade delete toward
appointments" requirement and this codebase's existing precedent of
never physically deleting a row with history (`TenantMembership`,
`Appointment` — both use a status field, never a `DELETE`).

* **Archive** (`POST /api/v1/patients/{patient_id}/archive`): sets
  `status=ARCHIVED`, `archived_at=now()`, optional `archive_reason` from
  the request body, requires `expected_version` (optimistic lock — see
  below). Restricted to roles in "Authorization matrix".
* An archived patient: remains fully visible/readable to every role that
  could already see it (masking rules unchanged by archive status); is
  **excluded by default** from the patient picker's search results (an
  explicit `include_archived=true` query parameter opts back in, gated to
  roles permitted to reactivate); its historical appointments are
  untouched and still display normally; its identifiers remain intact
  (never cleared on archive); can only be un-archived via **Reactivate**.
* **Reactivate** (`POST /api/v1/patients/{patient_id}/reactivate`): sets
  `status=ACTIVE`, clears `archived_at`/`archive_reason`, requires
  `expected_version`. Restricted to the same roles as archive (see matrix).
* Every archive/reactivate transition is audited
  (`patient.archived`/`patient.reactivated`) with before/after status and
  the actor — never the archive reason text itself if it could plausibly
  contain PII beyond a short category (document this expectation on the
  request schema's field description so a future implementer keeps
  `archive_reason` short and categorical, not a free-text PII dump).

### Optimistic concurrency

Uses `Patient.version` — the **exact same pattern** already proven by
`Appointment.version` (`ck_appointments_version_positive`,
`AppointmentRepository.update_with_version`): every mutating
`PatientRepository` method takes `expected_version` and issues one atomic
`UPDATE ... WHERE id = :id AND tenant_id = :tenant_id AND version =
:expected_version`; a zero-row result → `409 stale_version` (reusing
exactly this string, matching `CalendarConflictError`'s existing
`"stale_version"` code so a frontend that already handles this code for
appointments needs no new branch to also handle it for patients). Covers:
edit (identity/contact fields), archive, reactivate, identifier
replacement, duplicate-override-carrying updates. No method allows a lost
update — a caller that doesn't know the current version cannot mutate at
all (`expected_version` is a required field on every mutating request
schema, never optional/defaulted).

## Appointment integration

### Patient relationship

`Appointment.patient_id` (nullable, `ForeignKey("patients.id")`) — see
"Domain model". Rules:

* A `patient_id` supplied on create/reschedule **must** resolve to a
  `Patient` in the **same tenant** as the appointment — cross-tenant
  reference → `404` (never a 403 — same IDOR-prevention rule as every
  other cross-tenant lookup in this codebase).
* The referenced `Patient` must have `status=ACTIVE` for a **new**
  appointment create — an archived patient cannot be selected for a new
  booking. An explicit admin override (role-gated, likely `OWNER`/
  `MANAGER` — finalize against "Authorization matrix") may bypass this for
  a documented edge case (e.g. booking a follow-up before reactivating);
  if implemented, the override must be an explicit flag on the request,
  never an implicit fallback, and must be audited
  (`appointment.patient_linked` with an `override_used: true` marker in
  safe metadata).
* Historical `Appointment` rows are never retroactively mutated by a
  `Patient` change — see "Snapshot policy" below.

### Snapshot policy

At `Appointment` create (or reschedule, if patient reassignment is
permitted there — implementation should default to **not** allowing
`patient_id` reassignment on reschedule/metadata-update in this task,
since that changes "whose appointment history this is" retroactively;
`patient_id` is set once at create and is otherwise immutable through this
task's API, matching the spirit of `patient_number`'s immutability):

1. The service loads the `Patient` tenant-scoped (`NotFoundError` on
   miss/cross-tenant).
2. Checks `status == ACTIVE` (see above).
3. Copies, **server-side only**, into the appointment's existing contact-
   snapshot columns: `patient_display_name` (built from `Patient`'s
   name fields per a documented, deterministic rule — e.g.
   `preferred_name` if set, else `f"{first_name} {last_name}"`),
   `patient_phone` (from `primary_phone`, per current operational
   visibility policy — same role-gated redaction that already applies to
   these columns is unaffected by this change), `patient_email`.
4. A client that supplies **both** `patient_id` and any of
   `patient_display_name`/`patient_phone`/`patient_email` explicitly on
   the same create request has those explicit values **rejected/ignored
   in favor of the server-derived snapshot** — a client must never be able
   to make an appointment's snapshot say something different from the
   linked `Patient`'s actual data at booking time (this is the "spoofed
   snapshot ignored/rejected" requirement). The exact mechanism (422
   rejection of the conflicting fields vs. silent override) is an
   implementation decision, but silent override must be logged/documented
   clearly enough that "ignored" is provably true in a test, not just
   assumed.
5. `Appointment.patient_id` is stored alongside the snapshot.

After this point, the snapshot is **immutable historical fact** except
through the existing `AppointmentMetadataUpdate` PATCH path (which already
allows explicitly clearing/changing `patient_display_name`/`patient_phone`/
`patient_email`/`notes`/`room_id` per MED-005's own semantics) — a
`Patient` record being edited later **never** cascades into any existing
`Appointment` row's snapshot. Future appointments created against the
same (now-updated) `Patient` naturally get the new data at their own
create time.

**Appointment detail display** (frontend, at implementation time) must
show both, clearly labeled: the live `Patient` registry identity (name,
number, current contact — a link to `/patients/{id}` when `patient_id` is
set) **and** the appointment-time snapshot (as it already does today) —
never conflate them into one ambiguous field.

### Legacy appointment compatibility

Every `Appointment` row created before this task's migration has
`patient_id = NULL`. This is permanently valid, not a transitional state
requiring cleanup:

* The migration does **not** attempt to backfill `patient_id` for
  existing rows by matching on name/phone/email — an automatic match
  could easily be wrong, and a wrong retroactive link is worse than no
  link. No backfill script, no heuristic matching, in this task.
* `Appointment.patient_id IS NULL` remains a fully valid, permanently
  supported state, not just at migration time — a legacy or
  intentionally-unlinked appointment (see "Appointment create
  compatibility" below) must never be treated by any query/report as
  broken/incomplete.
* Frontend appointment detail/list views show an "unlinked" indicator
  (not an error state) when `patient_id` is `NULL`, with an optional
  administrative "link to existing patient" action (out of scope to fully
  specify here — a reasonable minimal implementation is allowed, but must
  not become a full retroactive-bulk-linking tool in this task).

### Appointment create compatibility

Backward-compatible transition, preserving the current contract:

* `patient_id` is **optional** on `AppointmentCreate` (and
  `AppointmentRescheduleRequest`, unchanged there). Existing/legacy manual
  contact-snapshot entry (typing display name/phone/email directly, no
  `patient_id`) **remains available** in this task — do not remove it —
  but is visually/procedurally deprioritized in the frontend in favor of
  the patient picker (see "Frontend" below), and any manual-entry path a
  future task tightens further (e.g. restricting it to specific roles) is
  explicitly **not** decided here; this task keeps it open to every role
  that could already create an appointment, unchanged.
* If `patient_id` is supplied: snapshot is server-derived per "Snapshot
  policy" above; conflicting client-supplied snapshot fields are rejected/
  overridden per rule 4 above.
* If `patient_id` is omitted: current MED-005 behavior is unchanged
  exactly — the client-supplied `patient_display_name`/`patient_phone`/
  `patient_email`/`notes` are used as-is, with the existing validation
  (non-blank display name, etc.) — this task adds nothing new to that
  path except that `patient_id` stays `NULL`.

## Authorization and privacy

### Authorization matrix

Using only the real five `MembershipRole` values — no new role.

| Operation | OWNER | MANAGER | OPERATOR | CONTENT_EDITOR | AUDITOR |
|---|---|---|---|---|---|
| List / search patients | yes | yes | yes | **no** | yes (masked) |
| View patient summary | yes | yes | yes | **no** | yes (masked) |
| View patient contact details (raw phone/email/address) | yes | yes | yes | **no** | **no** (masked only) |
| View masked identifier | yes | yes | yes | **no** | yes |
| Create patient | yes | yes | yes | **no** | **no** |
| Update identity fields (name, DOB, sex) | yes | yes | yes | **no** | **no** |
| Update contact fields (phone/email/address) | yes | yes | yes | **no** | **no** |
| Replace/add national identifier | yes | yes | **no** (see note) | **no** | **no** |
| Archive patient | yes | yes | **no** | **no** | **no** |
| Reactivate patient | yes | yes | **no** | **no** | **no** |
| Review duplicate candidates | yes | yes | yes | **no** | yes (masked candidates only) |
| Override duplicate warning | yes | yes | **no** | **no** | **no** |
| Select patient for appointment (picker) | yes | yes | yes | **no** | **no** (no calendar write role either) |
| View patient appointment history | yes | yes | yes | **no** | yes (masked) |

Note on identifier replacement being `OPERATOR`-excluded: this mirrors
`CALENDAR_CONFIG_ROLES`/`CLINIC_WRITE_ROLES`'s existing precedent of
reserving the most sensitive administrative actions to `OWNER`/`MANAGER`
only, even where `OPERATOR` otherwise has broad write access (`OPERATOR`
is in `CALENDAR_WRITE_ROLES` but not `CALENDAR_CONFIG_ROLES` today) — a
national identifier is more sensitive than a phone number, so this task
narrows its write-role set below the general "update contact fields" row
rather than reusing the same set. `CONTENT_EDITOR` gets **zero** patient
registry access anywhere, mirroring its existing zero calendar access
(`CALENDAR_*_ROLES` never include `CONTENT_EDITOR`) — a content-focused
role has no legitimate need for patient PII. `AUDITOR` is read-only,
masked everywhere (never raw phone/email/address/identifier), mirroring
`CALENDAR_CONTACT_VISIBLE_ROLES` excluding `AUDITOR` for the exact same
reason.

New role-set constants in `backend/app/core/authorization.py` (naming at
implementation discretion, but following the exact `CALENDAR_*_ROLES`
naming shape): something like `PATIENT_READ_ROLES = {OWNER, MANAGER,
OPERATOR, AUDITOR}`, `PATIENT_WRITE_ROLES = {OWNER, MANAGER, OPERATOR}`,
`PATIENT_IDENTIFIER_WRITE_ROLES = {OWNER, MANAGER}`,
`PATIENT_LIFECYCLE_ROLES = {OWNER, MANAGER}` (archive/reactivate),
`PATIENT_DUPLICATE_OVERRIDE_ROLES = {OWNER, MANAGER}`,
`PATIENT_CONTACT_VISIBLE_ROLES = {OWNER, MANAGER, OPERATOR}` (mirrors
`CALENDAR_CONTACT_VISIBLE_ROLES` exactly). Every one of these is checked
authoritatively in the service layer, never only at the API-dependency
layer, per this codebase's established authorization boundary rule.

### Field-level visibility

Centralized serialization, following MED-005's proven `_serialize()`
chokepoint pattern (`backend/app/api/appointments.py`) exactly — one
function per response shape that every route funnels through, never a
route calling `PatientDetailRead.model_validate(...)` directly.

Schemas (`backend/app/schemas/patient.py`):
* `PatientSummaryRead` — used in list/search results: `id`,
  `patient_number`, display name, `status`, masked contact (present only
  if caller has `PATIENT_CONTACT_VISIBLE_ROLES`, else the fields are
  **omitted from the response entirely** — mirroring
  `AppointmentSummaryRead`'s "omit, don't null-fill" redaction shape,
  not `null`), masked identifier suffixes (list, may be empty).
* `PatientDetailRead` — full detail for a caller with contact visibility:
  everything in `PatientSummaryRead` plus raw phone/email/address, full
  identifier list (masked suffixes only — see "Identifier masking", **no**
  schema anywhere ever exposes raw ciphertext/lookup_hash), audit metadata
  (`created_at`/`updated_at`, not raw actor names beyond what's already
  safe).
* `PatientRestrictedRead` — for a caller **without** contact visibility but
  with read access (`AUDITOR`): same shape as `PatientDetailRead` but with
  phone/email/address fields omitted entirely (not `null`), matching the
  summary redaction shape.
* `PatientIdentifierMaskedRead` — `identifier_type`, `masked_suffix`,
  `issuing_country`, `status` — used inside `PatientDetailRead`/
  `PatientRestrictedRead`'s identifier list; never includes `ciphertext`
  or `lookup_hash` as Pydantic fields at all (not merely excluded at
  serialization time — they must not exist as attributes on this schema,
  so a future accidental `.model_dump()` of the ORM object cannot leak
  them).

A restricted caller must never see: raw phone, raw email, raw address, raw
national identifier, `ciphertext`, `lookup_hash`, internal duplicate-score
component breakdowns that could imply PII about another record beyond
what "Duplicate candidate response shape" above already permits. Frontend
hiding is never relied upon as the actual boundary — every field-level
rule above is enforced by which Pydantic schema the backend chooses to
serialize into, based on `context.role`, exactly like `_serialize()`
already does for appointments.

### Search authorization

* Requires an authenticated session/dev-identity resolving to an active
  tenant membership (standard `get_tenant_context` dependency — no new
  auth mechanism).
* Role-gated via `PATIENT_READ_ROLES` (excludes `CONTENT_EDITOR`
  entirely — a 403, not an empty result set, so as not to imply the
  endpoint exists-but-is-empty for that role).
* Query length: minimum 2 characters (after normalization) for a
  free-text name/contact search term, maximum 200 characters — validated
  via `Query(..., min_length=2, max_length=200)` on the search param,
  rejecting shorter/longer input with `422` rather than silently
  truncating or ignoring it (silent truncation could make an intended
  narrow search accidentally broad).
* `limit`/`offset` follow this task's chosen convention (`default=50,
  ge=1, le=200` / `default=0, ge=0`) — same shape as every other list
  endpoint in this codebase.
* Deterministic ordering (e.g. `last_name.asc(), first_name.asc(),
  id.asc()`) — never unordered, so pagination is stable across pages.
* Exact national-identifier search (i.e. "find the patient with this
  exact ЕГН", computing the caller-supplied value's HMAC and querying by
  `lookup_hash`) is restricted to `PATIENT_IDENTIFIER_WRITE_ROLES`
  (`OWNER`/`MANAGER`) only — the general search endpoint never accepts a
  raw identifier as a search term for any other role, and never returns a
  full identifier in any search result regardless of role (masked suffix
  only, per "Field-level visibility").
* No cross-tenant results ever (standard `tenant_id` scoping on every
  query).
* Safe errors: an invalid/too-short/too-long query is a validation `422`,
  never a `500`; a search with zero matches is a normal `200` with an
  empty `items` array, never a `404`.
* No explicit rate limiting is added in this task beyond the existing
  general request-handling infrastructure — if `app.core.rate_limit`
  (used today for login throttling) is trivially reusable for this
  endpoint at implementation time, note that as an option, but do not
  treat its absence as blocking this task; document the omission in
  `SECURITY.md`'s known limitations if it ships without it.

## Audit requirements

Reuses `app.core.audit.AuditEvent`/`emit_audit_event()` exactly as-is — no
new audit infrastructure. `target_resource_type="patient"` (or
`"patient_identifier"` for identifier-specific events, `"appointment"` for
the two appointment-linking events, matching the existing singular-noun
convention).

Minimum events (dot-separated, past-tense, matching
`"appointment.metadata_updated"`'s exact shape):

* `patient.created`
* `patient.updated` (identity fields: name, DOB, sex)
* `patient.contact_updated` (phone/email/address — separate from
  `patient.updated` so a review of "who touched this patient's contact
  info" doesn't require diffing full-record audit payloads)
* `patient.identifier_added`
* `patient.identifier_replaced`
* `patient.archived`
* `patient.reactivated`
* `patient.duplicate_detected` (emitted even for a non-blocking probable
  match, at low volume risk if actually excessive — implementation may
  choose to only emit this for the blocking/warning tiers if pure
  probable-tier volume proves excessive in testing; document the choice)
* `patient.duplicate_override_used`
* `appointment.patient_linked`
* `appointment.patient_snapshot_created`

Safe metadata only, mirroring MED-005's own list exactly: patient id,
patient number (safe — contains no PII, matching this task's own
"Patient number policy" requirement that it never encode anything
sensitive), changed-field **categories** (e.g. `["contact"]`, not the
actual new values), identifier type (not its value), masked suffix (safe
by construction), actor user id, tenant id, duplicate-candidate count (an
integer, not the candidates), override-reason **category** string,
before/after `status` enum value. **Never**: full patient name, raw
phone/email/address, raw identifier, ciphertext, `lookup_hash`, full
free-text `notes`, any secret. Success audit only after `db.commit()` —
failure audit (`AuditOutcome.REJECTED`) never claims a mutation happened.

## API surface

Following `/api/v1` conventions exactly (`APIRouter(prefix="/api/v1/
patients", tags=["patients"])`, `Depends(get_tenant_context)` on every
route, `Depends(require_csrf)` on every mutating route).

### Patients

* `GET /api/v1/patients` — list/search combined (query params below),
  role-gated `PATIENT_READ_ROLES`.
* `POST /api/v1/patients` — create, `PATIENT_WRITE_ROLES`, CSRF.
* `GET /api/v1/patients/{patient_id}` — detail, `PATIENT_READ_ROLES`.
* `PATCH /api/v1/patients/{patient_id}` — update identity/contact fields
  (omitted-vs-null semantics via `model_fields_set`, exactly mirroring
  `AppointmentMetadataUpdate`'s proven design — never `exclude_none=True`,
  never a bare `if value is not None` filter), `PATIENT_WRITE_ROLES`, CSRF,
  requires `expected_version`.
* `POST /api/v1/patients/{patient_id}/archive` — `PATIENT_LIFECYCLE_ROLES`,
  CSRF, requires `expected_version`, optional `archive_reason`.
* `POST /api/v1/patients/{patient_id}/reactivate` —
  `PATIENT_LIFECYCLE_ROLES`, CSRF, requires `expected_version`.

### List/search query params (on the single `GET /api/v1/patients`)

`query: str | None = Query(default=None, min_length=2, max_length=200)`
(free-text name/contact search — see "Search design"),
`patient_number: str | None`, `phone: str | None` (exact, normalized
before querying), `email: str | None` (exact, normalized), `date_of_birth:
date | None`, `status: PatientStatus | None = Query(default=None,
alias="status")` (defaults to `ACTIVE`-only if entirely omitted — an
explicit `status=archived` or a future `include_archived` toggle is
required to see archived rows, matching "excluded by default" from
"Patient lifecycle"), `limit`/`offset` per convention.

### Duplicates

* `POST /api/v1/patients/duplicate-check` — accepts the same identity/
  contact fields a create would, returns candidates without creating
  anything (a preview call the frontend uses before submitting create);
  `PATIENT_READ_ROLES` at minimum (a caller who can create should be able
  to preview duplicates before creating).
* The `POST /api/v1/patients` create endpoint itself also performs this
  check inline (see "Duplicate response") — the standalone
  `duplicate-check` endpoint is for pre-submit UI preview, not a
  replacement for create's own enforcement.

### Patient appointments

* `GET /api/v1/patients/{patient_id}/appointments` — administrative
  appointment history for this patient (existing `AppointmentSummaryRead`/
  `AppointmentRead` redaction rules apply unchanged, gated by
  `CALENDAR_CONTACT_VISIBLE_ROLES` exactly as today — this endpoint does
  **not** introduce a new redaction rule, it reuses the calendar module's
  existing one). `PATIENT_READ_ROLES` **and** implicitly no additional
  calendar role is required beyond what viewing an appointment already
  needs — clarify the exact intersection at implementation time; the
  safe default is to require both `PATIENT_READ_ROLES` and
  `CALENDAR_READ_ROLES` (i.e. `OWNER`/`MANAGER`/`OPERATOR` only, since
  `AUDITOR` has `CALENDAR_READ_ROLES` but not `PATIENT_CONTACT_VISIBLE_
  ROLES` — decide whether `AUDITOR` sees a masked appointment history here
  too, consistent with "View patient appointment history: yes (masked)"
  in the matrix above).

### Identifier management

A dedicated action, not a field on the general `PATCH` — deliberately, so
this more sensitive mutation gets its own role gate
(`PATIENT_IDENTIFIER_WRITE_ROLES`) independent of the general contact-edit
role gate:

* `POST /api/v1/patients/{patient_id}/identifiers` — add a new identifier
  (validates format/checksum per type, encrypts, computes HMAC/mask,
  checks the tenant-scoped active-uniqueness constraint → `409
  patient_identifier_conflict` on collision), `PATIENT_IDENTIFIER_WRITE_
  ROLES`, CSRF, requires the **patient's** `expected_version` (adding an
  identifier is a patient-level mutation for concurrency purposes).
* `POST /api/v1/patients/{patient_id}/identifiers/{identifier_id}/replace`
  — marks the existing row `SUPERSEDED`, creates a new `ACTIVE` row with
  the replacement value; same role/CSRF/version requirements; response
  never echoes the plaintext (old or new).

Never a generic unrestricted `PATCH` for the identifier list.

## Mutation security

Every mutation (create, update, archive, reactivate, identifier add/
replace, duplicate-override create/update) requires: an authenticated
session/dev-identity resolving to an active tenant membership; server-side
role authorization (service-layer authoritative, per this codebase's
established boundary); `require_csrf`; Pydantic validation (`extra=
"forbid"` on every request schema); optimistic-version check where
applicable; a single DB transaction per mutation, owned by the service
(never the repository, matching "repository transaction ownership" —
repositories never call `commit()`); safe audit strictly after commit;
controlled rollback on any validation/constraint failure.

A client must never be able to set, directly or indirectly: `tenant_id`,
`patient_number`, `created_by_user_id`/`updated_by_user_id`, `version`
(only `expected_version` is client-supplied, and only as an input to the
optimistic-check, never as the new stored value directly), `ciphertext`/
`lookup_hash`/`masked_suffix` (these are always service-computed from a
submitted plaintext value, never accepted pre-computed from a client),
`archived_at` (only ever set by the archive action itself), audit actor
(always derived from `context.user_id`, never a request field).

## Error contract

New `AppError` subclasses/codes following the existing `CalendarConflictError`
shape (either a new `PatientConflictError(ConflictError)` with the same
`__init__(message, code)` signature, or documented reuse of a shared base
— implementation discretion, but the JSON shape must stay
`{"detail": ..., "code": ...}`):

| Code | HTTP | Meaning |
|---|---|---|
| `patient_not_found` | 404 | missing or cross-tenant |
| `patient_archived` | 409 | action requires an active patient (e.g. new-appointment link) |
| `patient_number_conflict` | 409 | should never actually occur (counter-driven) — a backstop constraint firing indicates a bug |
| `patient_identifier_conflict` | 409 | active identifier already exists (same tenant) |
| `patient_duplicate_warning` | 409 | strong duplicate signal without override |
| `patient_duplicate_override_required` | 409 | (equivalent to the above — pick one canonical code and document it; do not ship both meaning the same thing) |
| `invalid_national_identifier` | 422 | format/date/checksum failure |
| `invalid_phone` | 422 | normalization failure |
| `invalid_email` | 422 | normalization/Pydantic email failure |
| `invalid_date_of_birth` | 422 | e.g. a future date |
| `stale_version` | 409 | optimistic-lock conflict (reuses the exact same string as `CalendarConflictError`) |
| `encryption_unavailable` | 500 | key missing/invalid at request time |
| `identifier_decryption_failed` | 500 | corrupted/unreadable ciphertext for an existing row |
| `insufficient_patient_data` | 422 | create request has a name but no contact point and no DOB |

Never return a raw database error message. Never reveal cross-tenant
existence (a cross-tenant `patient_id` anywhere — appointment link,
identifier action, detail fetch — is always `404`, never `403`, matching
this codebase's universal cross-tenant rule).

## Search design

**No search infrastructure exists in this codebase yet — this is the
first task that needs one.** Foundation-appropriate design, not a
premature optimization:

* A dedicated, stored, normalized search column (e.g.
  `search_name_normalized: String(400)` — casefolded, whitespace-
  collapsed `f"{first_name} {last_name}"`, kept in sync via the same
  `@validates`-hook pattern `Tenant.slug`/`UserAccount.normalized_email`
  already use, so it is always derived, never independently editable) is
  sufficient for this task's scope — do not add `pg_trgm` or any other
  Postgres extension unless implementation discovers the plain approach
  is provably inadequate (if so, document that decision and its migration
  impact explicitly; this task's default expectation is that it is not
  needed).
* Name search: `ILIKE '%<normalized query>%'` against
  `search_name_normalized`, backed by
  `ix_patients_tenant_id_search_name_normalized` (a plain B-tree index on
  `(tenant_id, search_name_normalized)` — sufficient for prefix/substring
  `ILIKE` at this stage's expected data volume; a full trigram index is
  explicitly deferred).
* `patient_number` search: exact or prefix match (`LIKE 'P-0001%'`),
  backed by its own existing unique index.
* Phone/email: exact match only (already normalized at write time, so an
  equality query on the normalized column suffices — no `ILIKE` needed
  here).
* `date_of_birth`: exact-date filter.
* `status`: exact-match filter, defaults to `ACTIVE`-only (see "API
  surface").
* No automatic Cyrillic↔Latin transliteration in this task (explicitly
  deferred — a future-scope note, not a requirement here). Cyrillic input
  matches Cyrillic-stored names, Latin matches Latin; a search for a
  Cyrillic name typed in Latin script will not match, and that is an
  accepted, documented limitation of this foundation slice.
* Unbounded search is never allowed: `limit`/`offset` are always applied,
  minimum query length prevents a single-character scan, maximum result
  window (`le=200`) prevents a full-table dump via repeated pagination
  abuse beyond what rate-limiting (if added) would otherwise catch.

## Database and migration

One new Alembic revision, `down_revision = "00e7f6cca017"` (current head —
verify this is still true at implementation time; if another task has
merged a new head in the meantime, rebase the revision chain accordingly,
never by editing `00e7f6cca017` itself).

Migration scope:
* `patients` table (see "Domain model" for full column/constraint list).
* `patient_identifiers` table (same).
* `patient_number_counters` table (tenant_id PK/FK, next_value).
* `appointments.patient_id` — nullable, `ForeignKey("patients.id")`, plus
  `ix_appointments_tenant_id_patient_id`. **No** `NOT NULL`, no default
  backfill of any kind (see "Legacy appointment compatibility").
* Every `CheckConstraint`/`UniqueConstraint`/`Index`/`ExcludeConstraint`
  named per this codebase's `ck_`/`uq_`/`ix_`/`ex_` convention.
* `search_name_normalized` column + its index (see "Search design").
* Full, symmetric `downgrade()` — drops every object this migration
  creates, in FK-safe reverse order, and does **not** drop `btree_gist`
  (unchanged from MED-005's own precedent — an installed extension is
  cheap to leave in place and another feature may depend on it).

Validation (against the disposable `postgres-test` service only — see
"Migration evidence requirements"), never the normal development database.

## Repository architecture

New repositories, each tenant-scoped exactly like every existing one (no
method that queries by `id` alone, only ever `(tenant_id, id)` together):

* `PatientRepository` — `get_by_id`, `list` (filters + pagination +
  `func.count()` pairing, per convention), `create`, `update_with_version`
  (mirrors `AppointmentRepository.update_with_version` exactly — one
  atomic `UPDATE ... WHERE version = :expected_version`), duplicate-
  candidate queries (phone/email/name+dob lookups — plain SELECTs, no
  decryption involved since these signals are never encrypted), appointment-
  history query (delegates to `AppointmentRepository` with an added
  `patient_id` filter, or a small dedicated query — implementation
  discretion).
* `PatientIdentifierRepository` — `get_by_patient`, `create`,
  `mark_superseded`, `exists_by_lookup_hash` (tenant-scoped, active-only,
  used for the exact-identifier-conflict check).
* `PatientNumberCounterRepository` (or a single function, given how small
  this concern is) — the atomic `INSERT ... ON CONFLICT ... RETURNING`
  described in "Patient number policy".

Repositories never decrypt an identifier's ciphertext themselves (that's
the service layer's job, gated by the same authorization check that
governs whether a masked or unmasked response is even being built) and
never `commit()` (transaction ownership stays with the service layer, per
this codebase's established convention).

## Service architecture

* `PatientService` — create (name/contact validation, minimal-record
  check, patient-number allocation, duplicate check, transaction, audit),
  get, list (delegates filters to the repository), update (fields_set-
  aware, mirroring `AppointmentService.update_metadata`'s pattern
  precisely), archive, reactivate.
* `PatientSearchService` (or folded into `PatientService.list` if the
  implementation finds a separate class unnecessary — task discretion,
  but the filtering/normalization logic must live in one obvious place,
  not duplicated between a search path and a list path).
* `PatientDuplicateService` — the scoring function from "Duplicate
  strategy", the candidate-query orchestration, the override-authorization
  check.
* `PatientIdentifierService` — validates identifier by type
  (`validate_egn`/`validate_lnch`/format-only for `FOREIGN`/`OTHER`),
  calls the encryption abstraction, calls the HMAC abstraction, calls the
  masking function, enforces the active-uniqueness check, manages
  supersession on replace.
* Encryption/HMAC/masking live in `backend/app/core/` (pure, injectable,
  unit-testable — see "Identifier encryption"/"Deterministic lookup hash"),
  not inside `PatientIdentifierService` itself, so they can be unit-tested
  without a database.
* `AppointmentService` gains the patient-linking logic described in
  "Snapshot policy" — either inline in `create`/an equivalent private
  helper, or via a small collaborator that takes a `PatientRepository`
  dependency; it must not import `PatientService` wholesale if that would
  create a circular service-to-service dependency — a shared repository-
  level dependency is safer (mirroring how `AppointmentService` already
  depends directly on `ClinicRoomRepository`/`MembershipRepository`
  rather than on `RoomService`/a hypothetical `MembershipService`).

Every service method: authorization first (service-authoritative, per this
codebase's boundary rule), then normalization, then domain validation,
then the transaction, then audit — matching `AppointmentService`'s
existing structure exactly.

## Frontend

### Patient registry — `frontend/app/patients/page.tsx`

Table/list with: server-side search input (debounced), status filter
(active/archived toggle), pagination controls, "Create patient" action
(role-gated — the button itself should not render for `CONTENT_EDITOR`,
though the backend remains the actual enforcement boundary), row click →
patient profile, loading/empty/error states matching the existing
`/calendar`/`/settings/*` page conventions (check their exact
loading-skeleton/error-banner patterns at implementation time and reuse
them, do not invent a new visual language). Never loads the full registry
client-side — every page of results comes from a paginated
`GET /api/v1/patients` call.

### Patient profile — `frontend/app/patients/[patientId]/page.tsx`

Sections: identity (name, DOB, sex — permission-aware), contact
(permission-aware: raw for `PATIENT_CONTACT_VISIBLE_ROLES`, masked/omitted
otherwise, rendered purely from what the API response actually contains —
never a frontend-computed mask of a value it shouldn't have received in
the first place), address, identifiers (masked suffixes + type + add/
replace actions gated by role), status + archive/reactivate actions
(role-gated), created/updated metadata, duplicate-candidate banner if the
record itself was flagged as a probable duplicate of another
(`duplicate_of_patient_id` set), appointment history (reuses existing
calendar-list rendering conventions), edit form (uses `expected_version`
from the last-fetched detail response, submits only changed fields via
the same omitted-vs-null-aware PATCH contract the backend expects).

### Patient picker (update to appointment create/edit flow)

Update `frontend/app/calendar/page.tsx`'s (or wherever appointment
create/edit currently lives) patient-entry UI: a searchable picker
(debounced server-side search against `GET /api/v1/patients`, minimum
query length matching the backend's own `min_length=2`), showing
`patient_number` + display name + masked contact per result, selecting
sets `patient_id` on the create/edit request. A "create new patient"
inline shortcut may open the create form (or a lightweight subset of it)
without leaving the booking flow, respecting `PATIENT_WRITE_ROLES`. The
existing manual-snapshot-entry fields remain available and visible as a
fallback path per "Appointment create compatibility" — this task does not
remove or hide them, only adds the picker as the preferred path.

### Frontend API client — `frontend/app/lib/patients-api.ts`

Mirrors `calendar-api.ts`'s exact conventions: snake_case types matching
backend schemas 1:1, `PatientList = {items, total, limit, offset}`,
`listPatients(params)`, `getPatient(id)`, `createPatient(payload)`,
`updatePatient(id, patch)`, `archivePatient(id, {expected_version,
archive_reason?})`, `reactivatePatient(id, {expected_version})`,
`checkDuplicates(payload)`, `addPatientIdentifier(patientId, payload)`,
`replacePatientIdentifier(patientId, identifierId, payload)`,
`getPatientAppointments(patientId, params)`. Uses the shared `apiFetch<T>`
wrapper from `app/lib/api.ts` — no new fetch abstraction.

### Frontend privacy

Field-level rendering strictly follows what the API response actually
contains (backend authorization remains authoritative — the frontend
never re-derives or double-checks a permission it can't actually enforce).
No full patient record is cached beyond the currently-viewed page/profile
(no client-side full-registry cache). Sensitive form state (a national
identifier being entered on the create/replace form) is cleared from
component state immediately after a successful submit or on cancel/
navigate-away — never left sitting in a long-lived store. National
identifier input fields use `autoComplete="off"` and an appropriate
`inputMode`. No raw PII (name, phone, email, identifier, address) ever
appears in a `console.log`, a toast message beyond what the API's own
safe error `detail` string already contains, `localStorage`,
`sessionStorage`, or any URL query string (search-by-identifier, if
exposed in the frontend at all for the two roles permitted to do it
server-side, must submit as a POST body or otherwise avoid putting the raw
value in the address bar / browser history).

## Security requirements

Strict tenant isolation on every query (no exception for this module);
field-level authorization enforced server-side only; encrypted-at-rest
national identifiers via authenticated, versioned AEAD envelopes; keyed
HMAC-SHA256 deterministic lookup (never unsalted hashing of a low-entropy
value); key-rotation-ready envelope format from day one; no plaintext
identifier in the database, logs, audit payloads, error responses, or
URLs; CSRF on every mutation; existing stale-session/inactive-membership
enforcement reused unchanged; optimistic concurrency on every mutating
patient/identifier action; controlled, non-leaking duplicate responses;
search-enumeration limits (minimum query length, bounded page size, role
gating); safe, non-leaking crypto failure modes (no insecure fallback, no
silently-generated ephemeral key); no cross-tenant duplicate matching; no
automatic destructive merge; no hard delete of any patient record with
appointment or identifier history.

## Documentation

Implementation must update:

* **`ARCHITECTURE.md`** — a new "Patient registry" section (mirroring the
  structure of the existing "Appointments and calendar" section exactly:
  domain model, authorization matrix, serialization/redaction design,
  known limitations); add a `patients` row to the "Planned modules" table
  marked implemented; add the identifier-encryption/HMAC/key-rotation
  design notes described above.
* **`SECURITY.md`** — a new "Patient registry threat model" section
  (mirroring "Appointments and calendar threat model"'s structure: named
  threats, the specific mitigation, a pointer to the regression test that
  proves it) covering at minimum: identifier exposure at rest, identifier
  exposure via search/duplicate responses, cross-tenant identifier
  collision (explicitly documented as **not** prevented — see "uniqueness
  per tenant"), key compromise blast radius, duplicate-override abuse.
* **`README.md`** — a new "Patient registry (local testing)" section
  mirroring the "Appointments and calendar (local testing)" section's
  structure exactly (migration step, manual data-seeding note since this
  foundation stage still has no provisioning UI beyond what this task
  itself adds, new required `.env`/`.env.example` variables for the two
  new secret keys with a placeholder value and an explicit warning that a
  real value is required outside `development`).

Never claim GDPR legal compliance or any certification — "privacy-by-
design controls" language only, matching `SECURITY.md`'s existing careful
phrasing ("GDPR-oriented design", not "GDPR-compliant"). Never include a
real secret value in any documentation file.

## Migration evidence requirements

Same disposable-Postgres workflow MED-005 already established
(`postgres-test` Compose service, `clinic_admin_test` database, never the
normal `postgres`/`clinic_admin` service). Validate, in order:

1. parent revision is `00e7f6cca017`;
2. upgrade to the new MED-006 head succeeds;
3. `patients` table present with every documented column/constraint;
4. `patient_identifiers` table present, partial unique index on
   `(tenant_id, lookup_hash) WHERE status='active'` confirmed via `\d
   patient_identifiers`;
5. `patient_number_counters` table present;
6. `appointments.patient_id` column present, nullable, FK confirmed;
7. every named constraint (`ck_`/`uq_`/`ix_`) present with the exact
   documented name;
8. direct-SQL proof that a ciphertext-shaped value round-trips through
   the table (insert a synthetic base64 envelope, select it back
   unchanged) — this validates column type/length, not application-layer
   encryption correctness (that's a unit-test concern);
9. direct-SQL proof that no plaintext-shaped column exists at all on
   `patient_identifiers` (i.e. confirm the table's column list contains
   only `ciphertext`/`lookup_hash`/`masked_suffix`, never a raw value
   column);
10. tenant-scoped identifier uniqueness: insert two active identifiers
    with the same `lookup_hash` in the same tenant → constraint violation;
    same `lookup_hash` across two different tenants → succeeds;
11. existing MED-005 `appointments` rows (seeded before this migration)
    remain present and unchanged after upgrade, with `patient_id IS NULL`;
12. `alembic downgrade -1` removes every MED-006 object cleanly;
13. `alembic upgrade head` re-applies cleanly;
14. `alembic current` confirms the new head;
15. explicit confirmation the normal development database
    (`clinic_admin` on `127.0.0.1:5433`) was never touched by any command
    in this validation.

Generated evidence lives in `reports/` and is never committed (matching
every prior task's convention).

## Quality gates

Definition of Done requires: `ruff check` PASS, `ruff format --check`
PASS, `mypy` PASS, backend unit tests PASS, backend integration tests
PASS, concurrency tests PASS, frontend focused checks PASS, frontend lint
PASS, frontend typecheck PASS, frontend production build PASS, `docker
compose config` PASS (both the default and `--profile test` service
definitions), backend Docker image build PASS, `git diff --check` PASS,
migration validation PASS (all 15 items above), normal development
database unchanged, `.env` unchanged, no report committed.

**All 584 existing backend tests (184 unit + 400 integration) must
continue to pass unchanged** — this task adds tests, it does not modify or
delete any pre-existing test to make room for new behavior. No fixed
future total test count is mandated; the actual new count depends on
implementation.

## Codex review

Incremental review, baseline = this task's own initialization commit
(created by this task, see "Commit" below) — never the original MED-005
init baseline, never a FullBranch review. Review packet must include:
this `task.md`, every new/changed model/schema/repository/service/API
file, the migration, every new/changed test file, `ARCHITECTURE.md`,
`SECURITY.md`, `README.md`, the frontend patient-registry/profile/picker
files and API client, plus the compact quality-gate and migration-
validation evidence reports (matching the compact-evidence mechanism
already built in `.ai-workflow/scripts/run-review.ps1` — reuse it
unmodified unless a genuine new packet-size problem is discovered, in
which case follow the same tooling-repair-only discipline the MED-005
tooling-repair round already established: fix the tooling, do not touch
product code in the same commit).

Required outcomes before any push/PR: `ValidateProvenance` PASS,
`ValidateDiffCollection` PASS, `ValidateCompactEvidence` PASS, changed-file
completeness PASS, no critical omissions, a **completed** Codex verdict of
`APPROVED` with **0** findings. On `CHANGES_REQUIRED`, the implementation
session must stop and report every finding exactly (severity, file, line,
description, impact, required fix) — never silently auto-repair beyond
the two-attempt repair-loop limit `CLAUDE.md` already establishes.

## Acceptance criteria

* `Patient` is tenant-scoped; every query is single-statement
  tenant-filtered.
* `patient_number` is unique per tenant, server-generated, race-safe
  (atomic counter, proven under concurrent-create tests), immutable.
* Names/contacts are normalized per the documented rules; no forced
  title-casing; Cyrillic and Latin both work end-to-end.
* No national-identifier plaintext is ever persisted, logged, audited, or
  returned in any response.
* Identifier encryption is authenticated (AEAD) and versioned
  (version+key-id envelope bytes); tamper is detected, not silently
  accepted.
* Lookup uses a keyed HMAC, never unsalted hashing.
* Masking works per the documented suffix rule; no full-value reveal
  endpoint exists.
* Duplicate detection works per the documented tiers; exact identifier
  conflicts are always blocked; cross-tenant matching never occurs.
* Field-level role visibility matches the authorization matrix exactly;
  `AUDITOR` never sees raw contact/identifier data; `CONTENT_EDITOR` has
  zero patient access.
* Archive/reactivate work; no hard delete exists anywhere; appointment
  history and identifiers survive archiving.
* Optimistic locking prevents lost updates on every mutating patient/
  identifier action.
* Search is server-side, paginated, bounded, role-gated, and never
  enumerable via an unbounded or unauthenticated path.
* `Appointment.patient_id` links work; server-derived snapshots cannot be
  spoofed by a client-supplied conflicting value; cross-tenant/archived
  patient links are rejected; legacy `NULL` appointments remain
  permanently valid; a `Patient` update never mutates a past appointment's
  snapshot.
* CSRF is enforced on every mutation; audit events fire only after commit
  and never contain PII beyond the documented safe-metadata list.
* Frontend registry, profile, and picker work against real backend
  responses (manually verified against a running dev stack, not merely
  type-checked).
* All quality gates pass; migration evidence is complete and valid;
  Codex review is `APPROVED` with 0 findings; no report is committed;
  `.env` is untouched; the normal development database is never used for
  validation.

## Definition of Done

Domain models, encryption abstraction, identifier validators, HMAC lookup,
patient-number generation, duplicate detection, repositories, services,
APIs, authorization matrix, audit integration, appointment integration
(`patient_id`, snapshot policy), frontend registry + profile + picker,
migration (implemented and validated), unit tests, integration tests,
concurrency tests, frontend checks, documentation (`ARCHITECTURE.md`/
`SECURITY.md`/`README.md`), full quality gates passing, Codex review
`APPROVED` with 0 findings, no generated report committed, no secret
committed, `.env` unchanged, normal development database unchanged, and
the implementation session **stops before any push** unless separately,
explicitly instructed to push/open a PR/merge/deploy — matching every
prior MED task's established handoff boundary.

## Testing scope

### Unit tests

Name/phone/email normalization (reusing existing helpers — tests confirm
reuse, not reimplementation); patient-number format/allocation-logic
(pure function boundary, if any exists outside the DB-touching counter
itself); ЕГН format/date/century/checksum validation, including the
century-boundary and non-leap-year `Feb 29` cases described above; ЛНЧ
validation (to whatever precision is actually implemented); identifier
masking (suffix rule, short-identifier full-mask case); encryption
roundtrip (encrypt → decrypt → original), tamper detection (flipped byte
in ciphertext → decryption fails, never silently returns wrong plaintext),
wrong-key failure, envelope version-byte parsing/rejection of an unknown
version; HMAC determinism (same input → same digest) and tenant-scoping
(same identifier, different tenant → different digest); duplicate exact-
match logic; duplicate probable-match scoring function (each signal
contributes its documented weight, threshold boundaries tested exactly);
role-visibility schema selection (which schema a given role gets);
response-redaction field presence/absence (never a `null`-filled field
where "omitted" is the documented contract); optimistic-lock version-
mismatch rejection; archive/reactivate valid transitions and invalid ones
(e.g. reactivating an already-active patient); appointment-snapshot
derivation from a `Patient` (deterministic display-name-building rule);
search-term normalization. **No real personal data anywhere in any test
fixture — every ЕГН/name/phone/email used in tests is synthetic**, and
every synthetic ЕГН used for a "valid" test case must actually satisfy the
real checksum/date algorithm (a fabricated-but-invalid test constant would
silently test the wrong thing).

### Integration tests (real disposable Postgres)

**Patient CRUD**: create, get, list, update (omitted-vs-null semantics,
mirroring `test_metadata_update_*` in `test_appointments_api.py` closely),
archive, reactivate, tenant isolation, authorization (all five roles),
CSRF, audit, optimistic locking, pagination.

**Patient number**: server-generated, unique per tenant, concurrent-
creation race test (real separate DB connections, not sequential calls,
mirroring `test_appointment_concurrency.py`'s existing pattern), immutable
(client-supplied value on create is ignored/rejected — pick one and test
it), client cannot override via PATCH.

**Identifier**: valid ЕГН accepted; invalid checksum/date/format rejected
with the correct code; plaintext confirmed absent from the database via a
direct query in the test (not just "the API didn't return it" — actually
`SELECT` the raw column and assert it doesn't contain the plaintext
substring); ciphertext and `lookup_hash` present and non-empty; masked
suffix returned correctly; raw identifier never appears in any response
body; same identifier same tenant → conflict; same identifier different
tenant → both succeed; unauthorized role (e.g. `OPERATOR`) cannot replace
an identifier → 403; audit event contains no raw identifier substring
(assert on the captured log/audit payload); an encryption failure (e.g. a
test-only wrong-key scenario) rolls back the transaction (no partial
`Patient` row left behind without its identifier, or vice versa).

**Contact visibility**: `OWNER`/`MANAGER`/`OPERATOR` see raw contact;
`CONTENT_EDITOR` gets 403 on every patient endpoint; `AUDITOR` sees masked/
omitted contact everywhere (list, detail, duplicate candidates,
appointment-picker-equivalent search, patient appointment history); raw
phone/email/address never appear in any restricted-role response body
(assert by substring absence, not merely "field is null").

**Duplicate detection**: exact identifier conflict (hard 409, no
override); same-phone/same-email/same-name-dob candidate (warning, with
override for permitted roles, 403 for unauthorized override attempts);
probable-tier candidate (non-blocking, `duplicate_candidates` present);
no cross-tenant candidates ever surface; every duplicate-candidate
response contains only the documented safe fields (assert the full field
set, catching any future accidental over-return).

**Appointment integration**: create appointment with `patient_id` →
snapshot populated server-side from the `Patient` record; a client-
supplied conflicting snapshot value alongside `patient_id` is rejected/
overridden (test both the request that omits conflicting fields and the
one that supplies them, asserting the documented behavior for the
latter); cross-tenant `patient_id` → 404; archived `patient_id` on a new
create → 409 `patient_archived` (and the documented override path, if
implemented, tested separately); legacy appointment (created via the
existing patient-less path) remains valid and fetchable; a subsequent
`Patient` update does not mutate a previously-created appointment's
snapshot (create, update the patient, re-fetch the old appointment,
assert the snapshot is byte-for-byte unchanged); patient archive does not
affect any existing linked appointment; `GET /patients/{id}/appointments`
respects the same redaction/permission rules as the main appointments API.

**Search**: patient number exact/prefix; name search in both Cyrillic and
Latin (separately — confirming no cross-script matching is claimed);
phone exact; email exact; date-of-birth exact; status filter (default
active-only, explicit archived-inclusion); pagination correctness
(stable ordering across pages, no duplicate/skipped rows); minimum query
length rejection (`422` for a 1-character query); maximum result-window
enforcement; tenant isolation (a search in tenant A never returns a
tenant B row even with an identical name); role restriction (search
itself 403s for `CONTENT_EDITOR`; exact-identifier search 403s for every
role except `OWNER`/`MANAGER`).

**Security**: unauthenticated request → 401; stale/expired session → the
existing cookie-clearing 401 behavior, unchanged, still applies to this
new router; inactive membership → 401/403 per the existing
`get_tenant_context` behavior; CSRF-missing mutation → 403 (matching the
existing CSRF test pattern for other mutating endpoints); cross-tenant
resource access → 404 everywhere in this module (patient detail,
identifier actions, appointment link, appointment-history endpoint); no
secret/plaintext leakage anywhere audited above; rollback correctness on
constraint violations.

### Concurrency tests

Real disposable Postgres, separate connections/sessions per participant
(mirroring `test_appointment_concurrency.py` exactly — never a
sequential simulation of concurrency):

* concurrent patient-number generation for the same tenant → exactly one
  winner per allocated number, no duplicate numbers, no gap-causing
  failure;
* concurrent create with the same active identifier (same tenant) →
  exactly one create succeeds, the other gets a controlled `409`;
* concurrent duplicate-triggering creates (e.g. same phone) → both may
  succeed (duplicate is a warning, not a hard uniqueness constraint,
  unless both also share the same identifier) — confirm the two calls are
  not spuriously serialized/blocked by anything unrelated to the actual
  constraint;
* concurrent update with the same `expected_version` → exactly one
  succeeds, the other gets `409 stale_version`;
* archive racing an unrelated field update on the same patient with the
  same starting version → exactly one wins, the loser gets `409
  stale_version`, never a silently-lost update;
* concurrent link of the same patient to two different new appointments
  while a concurrent archive of that same patient is in flight → the
  archive and at least one link resolve deterministically (either the
  link sees the patient as still-active and succeeds, or sees it archived
  and gets the documented `409` — no result is acceptable that leaves the
  system in an inconsistent state, e.g. a successful link recorded against
  a patient that appears archived with no trace of when the race was
  decided) — audit confirms only the actually-committed winner's event
  fired.

### Frontend checks

Search-query construction (debounce, param encoding); pagination state;
patient-number display formatting; masked-identifier rendering (exactly
what the API returned, no client-side re-masking of something already
masked, no attempt to unmask); restricted-response rendering (omitted
fields render as "not visible for your role", never as blank/undefined
that could be mistaken for "no data"); duplicate-warning banner and
override-permission gating; create/edit validation (client-side mirrors
but never replaces backend validation); omitted-vs-null PATCH construction
(only changed fields are sent, `null` sent only for an intentional clear);
appointment patient-picker (debounce, minimum length, selection wiring);
no raw identifier ever placed in a URL; no PII in `localStorage`; no PII
in `console`; archive/reactivate action gating by role; stale-version
(`409`) handling (a clear "someone else changed this, reload" UX, not a
silent failure); frontend lint; typecheck; production build.

## Implementation sequence

1. Re-read `ARCHITECTURE.md`/`SECURITY.md`/this task in full immediately
   before starting — this task specification may be summarized/compacted
   by the time implementation begins; the actual file content is
   authoritative.
2. Finalize the authorization/privacy matrix against the real
   `MembershipRole` values (re-verify they haven't changed).
3. Finalize the `Patient`/`PatientIdentifier`/`PatientNumberCounter`
   domain design against this document.
4. Finalize identifier storage design (confirm the separate-table
   decision still holds; it should).
5. Build the crypto/HMAC abstraction (`app/core/identifier_encryption.py`
   or equivalent) with its own unit tests **before** wiring it into any
   service — it must be independently correct first.
6. Build the patient-number generation strategy and its concurrency test
   early — this is a small, self-contained, high-risk-of-subtle-bugs
   piece worth isolating.
7. Write the Alembic migration; validate against disposable Postgres.
8. Models.
9. Repositories.
10. Normalization helpers (reusing existing ones where documented above —
    do not duplicate).
11. Identifier validators (ЕГН/ЛНЧ) with their own unit tests.
12. `PatientService` (create/get/list/update/archive/reactivate).
13. `PatientDuplicateService`.
14. `PatientSearchService` (or folded into `PatientService`).
15. API schemas (`backend/app/schemas/patient.py`).
16. API routes (`backend/app/api/patients.py`).
17. Audit integration.
18. `Appointment.patient_id` integration (model column, service logic,
    schema changes to `AppointmentCreate`/related).
19. Appointment snapshot policy implementation + spoofed-snapshot
    rejection tests.
20. Backend unit tests (throughout, not only at the end — per
    `CLAUDE.md`'s general implementation discipline).
21. Backend integration tests.
22. Concurrency tests.
23. Frontend patient registry (`/patients`).
24. Frontend patient profile (`/patients/[patientId]`).
25. Frontend patient picker (calendar integration).
26. Frontend checks.
27. Documentation (`ARCHITECTURE.md`/`SECURITY.md`/`README.md`).
28. Migration validation (full 15-item list above).
29. Full quality gates.
30. Incremental Codex review (baseline = this task's init commit).
31. Small, logical local commits throughout implementation (never one
    giant commit) — mirroring MED-005's own multi-commit implementation
    history exactly.
32. Stop before push — wait for separate, explicit instruction to push/
    open a PR/merge/deploy.

## Explicit follow-up scope (not part of this task)

* Full patient-record merge (reassignment, source/target audit trail,
  undo policy) — see "Duplicate merge".
* Full plaintext identifier reveal (any endpoint) — deliberately absent.
* HMAC key rotation tooling (a background re-hash job) — design only
  documented, not built.
* Cyrillic↔Latin transliteration search.
* `pg_trgm`/fuzzy search, if plain `ILIKE` proves inadequate at real data
  volume.
* Rate limiting on the search endpoint, if not reused from existing
  infrastructure in this task.
* Retroactive linking/backfill tooling for legacy `patient_id IS NULL`
  appointments beyond a minimal per-appointment manual action.
* Any clinical data of any kind (see "Non-goals").
* External identity/registry integration (НЗИС, НЗОК).
