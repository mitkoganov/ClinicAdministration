# Security Policy

This document describes the security posture of the **foundation** stage of
this repository. It will be revisited before any real health-data processing
begins.

## Data handling

* No real patient data may be entered into this repository, its databases, its
  seed data, its tests, or any local environment at any stage of foundation
  development.
* All local development data must be synthetic.
* `.env` is never committed. `.env.example` documents required variable names
  only, with placeholder (non-functional) values.

## Secrets

* Secrets are supplied exclusively through environment variables, loaded via
  Pydantic Settings in the backend.
* No secret is ever logged, printed, or included in error responses.
* No secret is read or displayed by AI coding agents operating in this
  repository (see `AGENTS.md`).

## Access control

* Authorization decisions are made **server-side**, never trusted from client
  input.
* Tenant isolation is enforced in the data access layer for every tenant-scoped
  query — a missing or forged tenant identifier must fail closed.
* Principle of least privilege applies to database roles, service accounts,
  and any future API keys.
* **[implemented — foundation]** The tenant/membership domain, request-level
  tenant context, and the demonstration tenant-scoped repository/service
  pattern described in `ARCHITECTURE.md` → "Multi-tenancy".
* **[implemented — MED-004]** Production login/session authentication —
  see `ARCHITECTURE.md` → "Authentication and user identity" and the
  "Authentication threat model" section below. MFA and SSO are still
  **[planned]**.
* **[implemented — MED-005]** Appointments and calendar role matrix
  (`CALENDAR_READ_ROLES`/`CALENDAR_WRITE_ROLES`/`CALENDAR_CONFIG_ROLES`/
  `CALENDAR_OVERRIDE_ROLES`/`CALENDAR_CONTACT_VISIBLE_ROLES`) — see
  `ARCHITECTURE.md` → "Appointments and calendar" and the "Appointments
  and calendar threat model" section below.

## Tenant-boundary threat model

* **Threat: cross-tenant data access (IDOR).** A caller with a valid,
  active membership in Tenant A supplies or guesses an identifier belonging
  to a resource in Tenant B. **Mitigation:** every tenant-owned repository
  method issues a single query with `tenant_id` in the `WHERE` clause (see
  `app.repositories.tenant_scoped_record`) — there is no method that looks
  a row up by `id` alone, so a foreign-tenant row and a nonexistent row are
  structurally indistinguishable to the caller, not just filtered
  after the fact.
* **Threat: tenant/resource enumeration via response differences.** An
  attacker probes whether a tenant or resource exists by comparing error
  codes, error messages, or timing between "doesn't exist" and "exists but
  belongs to someone else." **Mitigation:** every such failure returns the
  identical `404 {"detail": "Not found"}`-shaped response (`NotFoundError`,
  never `403`) — see `app.core.tenant_context.get_tenant_context` and
  `app.services.tenant_scoped_record_service`. Do not add a route or check
  that returns a different status or message for "foreign tenant" versus
  "missing" without deliberately re-reviewing this threat model.
* **Threat: client-supplied tenant/ownership override.** A caller sends a
  `tenant_id` in a request header, route, or JSON body hoping it will be
  trusted. **Mitigation:** the tenant identifier from a header is only ever
  a *claim*, re-validated against the database on every request
  (`resolve_tenant_context`); request body schemas (e.g.
  `TenantScopedRecordCreate`) have no `tenant_id` field at all, so there is
  nothing for a client to override — ownership is always derived
  server-side from the validated context.
* **Threat: insufficient-role privilege escalation.** A caller with a
  read-only or lesser role attempts a mutation. **Mitigation:** the role
  matrix (`app.core.authorization`) is enforced **inside the service
  layer**, not only at the API dependency layer — this is deliberate: a
  service must stay safe to call from any future caller (e.g. a background
  job invoked outside the FastAPI dependency graph), and every rejected
  mutation attempt (cross-tenant or insufficient-role) is captured as a
  rejected audit event.
* **Threat: a clinic left with no active owner.** A demote/deactivate/
  remove request targets a clinic's last active `OWNER` membership,
  including via two concurrent requests that each individually see "not
  the last owner" a moment before both commit. **Mitigation:**
  `StaffService` row-locks (`SELECT ... FOR UPDATE`) every active owner
  membership in the tenant before deciding (`MembershipRepository.
  lock_active_owner_ids`), and rejects with `409 Conflict` if the target
  is the only one — the second of two concurrent requests blocks on the
  lock and re-evaluates against the first request's already-committed
  result, not a stale read.
* **Threat: self-elevation and manager over-reach.** A caller mutates their
  own membership to a higher-privilege role, or a `MANAGER` grants/mutates
  an `OWNER` membership (their own or someone else's) beyond what the role
  matrix in task.md permits. **Mitigation:** `StaffService` independently
  re-derives both checks from the target's *current* role read fresh from
  the database — never from the request payload — before applying any
  change; see `app.services.staff_service._validate_update`.
* **Threat: development identity provider reaching a real environment.**
  `DEVELOPMENT_IDENTITY_ENABLED=true` in a production-like configuration
  would let any caller assert an arbitrary user/tenant via headers.
  **Mitigation:** `Settings` refuses to start at all if this flag is `true`
  while `ENVIRONMENT != "development"` — a fail-closed startup check, not
  a runtime one, and not something request-time logic can silently bypass.

## Authentication threat model

* **Threat: session token theft via database compromise or log leak.**
  **Mitigation:** only a SHA-256 hash of the session token
  (`app.core.session_tokens.hash_token`) is ever persisted; the raw token
  exists only in the `HttpOnly`/`Secure`/`SameSite=Lax` cookie and is never
  logged, printed, or included in an audit event.
* **Threat: JWT-style session forgery or client-side tampering.** Sessions
  are deliberately **opaque server-side tokens, not JWTs** — there is no
  client-decodable claim to forge; every session is looked up against
  `AuthSession` on every request and rejected if revoked or expired
  (idle or absolute).
* **Threat: CSRF on a state-changing request.** **Mitigation:**
  `app.core.csrf.require_csrf` is a session-tied double-submit check —
  the client-supplied `X-CSRF-Token` header must hash-match
  `AuthSession.csrf_token_hash` for *that specific session*
  (`hmac.compare_digest`), not merely match a cookie value, so a token
  belonging to a different valid session cannot be substituted in. Relying
  on `SameSite` alone was explicitly rejected for this reason (see
  `ARCHITECTURE.md` → "CSRF protection").
* **Threat: account-existence enumeration via login timing or response
  differences.** **Mitigation:** `AuthService.login` always calls
  `verify_password` against either the real stored hash or a precomputed
  dummy Argon2id hash, keeping timing statistically indistinguishable
  between "wrong password" and "no such account"; `password-reset/request`
  always returns the same success response regardless of whether the
  email exists.
* **Threat: credential stuffing / brute-force login.** **Mitigation:**
  `app.core.rate_limit.RateLimiter` throttles by (normalized email,
  client IP) via Redis, bounded window not permanent lockout. **Documented
  tradeoff:** it fails open on a Redis outage — availability is
  prioritized over strict throttling for this foundation stage; this must
  be revisited before handling real patient data at scale.
* **Threat: stolen/leaked password reset or invitation link reuse.**
  **Mitigation:** `OneTimeToken` rows are purpose-bound
  (`password_reset`/`invitation`), single-use (`used_at` set atomically on
  consumption), time-limited
  (`password_reset_token_lifetime_minutes`/`invitation_token_lifetime_hours`),
  and only their hash is stored — the raw token is never persisted,
  logged, or echoed back in any API response.
* **Threat: an older/leaked password-reset link surviving a completed
  reset.** A user requests more than one reset link (e.g. forgets they
  already asked, or a leaked older link is later attempted). **Mitigation:**
  `PasswordResetService` keeps at most one outstanding reset token per
  account at any time — requesting a new one revokes every older
  outstanding token first (`OneTimeTokenRepository.
  revoke_all_password_reset_for_user`), and completing a reset revokes
  every *other* outstanding token for that account in the same
  transaction as the password update and token consumption. A stale or
  leaked reset link can never be used to take the account over again
  after a reset has already completed.
* **Threat: password-change or logout leaving other stolen sessions
  active.** **Mitigation:** `AuthService.change_password` revokes every
  *other* session for that user in the same transaction as the password
  update (`SessionService.revoke_all_for_user`).
* **Threat: dev-identity header used to bypass or shadow a real session.**
  **Mitigation:** `get_tenant_context` always resolves a real session
  first; a dev header is only ever consulted when **no session cookie was
  sent at all** — a cookie that was sent but is invalid, expired, revoked,
  or belongs to a now-inactive account is never treated as absent, and
  never falls back to dev headers either (see `ARCHITECTURE.md` →
  "Dev-identity isolation"). Covered by dedicated integration tests
  asserting a dev header is ignored whenever a valid session cookie is
  present, and separately that an *invalid* session cookie still 401s
  with cookie clearing even when valid dev headers are also sent.
* **Threat: insecure session cookie reaching a production-like
  environment.** **Mitigation:** `Settings._validate_cookie_security`
  refuses to start if `session_cookie_secure=False` outside
  `environment=development` — the same fail-closed-at-startup pattern as
  the existing dev-identity validator, not a runtime-only check.

## Development identity restrictions

* The `X-Dev-User-Id` / `X-Tenant-Id` header-based identity provider
  (`app.core.identity`) exists only to unblock tenant-context development
  and testing before real authentication exists. It is disabled by default.
* It must never be enabled in any environment other than
  `ENVIRONMENT=development` — enforced at application startup, not left to
  operator discipline.
* Values it extracts are never trusted as authorization by themselves; they
  are always re-validated against the database before any access is
  granted.
* It is covered by tests, including the case where it is disabled and
  headers are supplied anyway (must still reject).
* The frontend entry point for configuring a development identity,
  `/dev/identity`, returns a real, server-enforced HTTP 404 in any
  non-development build (a Next.js Server Component calling `notFound()`
  — see `ARCHITECTURE.md` → "Dev-identity isolation") — not merely a
  page that renders a "not found" message at status 200. Neither
  `localStorage` nor a query parameter can make it reachable in a
  production build; the gate runs entirely server-side before any
  selector UI would be sent to the browser.

## Fail-closed background operations

* The background-job tenant context (`app.core.background_context`) fails
  closed: constructing one from an incomplete or malformed payload (missing
  `tenant_id` or `actor_user_id`, invalid identifiers) raises rather than
  returning a partially-valid context.
* A worker receiving a `BackgroundTenantContext` must re-resolve and
  revalidate tenant and membership state via `app.services.tenant_service`
  before performing any tenant-owned action — the context alone is never
  sufficient authorization, exactly like the request-level `TenantContext`.
* No job queue exists yet; this defines the contract a future one must
  honor.

## Mandatory cross-tenant regression testing

* Every tenant-isolation-relevant test fixture set uses **at least two
  tenants** with **overlapping role coverage**, per
  `backend/tests/factories.py` (`Tenancy`): Tenant A and Tenant B, a user
  with active membership in both, an inactive tenant, an inactive
  membership, and one `TenantScopedRecord` per tenant.
* `backend/tests/integration/test_tenant_scoped_records_api.py` asserts
  that a cross-tenant 404 and a missing-resource 404 return byte-identical
  response bodies (`test_error_responses_do_not_distinguish_missing_from_foreign_tenant`)
  — a regression here would silently reopen the enumeration threat above.
* Any new tenant-owned resource or route must add the equivalent
  isolation, role-matrix, and audit-event tests before merging — do not
  rely on manual testing for this class of bug.

## Appointments and calendar threat model (MED-005)

* **Threat: double-booking via a race between two concurrent requests.**
  Mitigated in two layers: a service-layer availability pre-check (racy by
  itself, since it reads without locking), backed by an authoritative
  PostgreSQL exclusion constraint (`ex_appointments_provider_overlap`/
  `ex_appointments_room_overlap`, `EXCLUDE USING gist` over `tstzrange`)
  that is the actual guarantee — verified with two genuinely independent
  database connections/threads in
  `backend/tests/integration/test_appointment_concurrency.py`, not a
  simulated sequential call. See `ARCHITECTURE.md` → "Appointments and
  calendar" → "Double-booking prevention: two layers, not one".
* **Threat: lost-update on appointment mutation (two staff members editing
  the same appointment concurrently).** Mitigated by optimistic locking
  (`Appointment.version`, enforced by a single atomic `UPDATE ... WHERE
  ... AND version = :expected_version`) — a stale write is rejected with
  `409 stale_version`, never silently overwritten.
* **Threat: patient contact data exposure to a role that shouldn't see
  it.** `AUDITOR` may read the calendar (appointment existence, timing,
  status, `patient_display_name`) but the patient contact snapshot
  (phone/email specifically) is redacted at serialization
  (`app.api.appointments._serialize` returns `AppointmentSummaryRead`,
  which omits `patient_phone`/`patient_email` entirely rather than a
  `null`-filled `AppointmentRead`) for any role outside
  `CALENDAR_CONTACT_VISIBLE_ROLES`. `CONTENT_EDITOR` has no calendar
  access at all. `_serialize` is the SINGLE place every appointment
  response (read, list, create, metadata update, reschedule, every
  lifecycle action) goes through — no route may call
  `AppointmentRead.model_validate(...)` directly, which would bypass
  this policy for whichever endpoint did it (fixed in a second MED-005
  repair round: an earlier version had exactly two such bypasses —
  (1) `_serialize` itself granted full contact visibility whenever the
  caller happened to be the appointment's own provider, regardless of
  role, so an `AUDITOR` acting as their own appointment's provider saw
  full phone/email; (2) the redacted schema additionally omitted
  `patient_display_name`/`notes` entirely, which over-redacted — the
  task requires only the contact snapshot to be hidden, not the
  appointment's own identifiability in a calendar view. Both are
  regression-tested in `backend/tests/integration/test_appointments_api.py`
  — e.g. `test_auditor_provider_still_does_not_see_own_appointment_contact_info`
  and `test_auditor_sees_redacted_summary_not_contact_info`).
* **Threat: an appointment's own provider editing its patient contact
  snapshot/notes without a write role.** `AppointmentService.update_metadata`
  has **no** self-scoped bypass — unlike `complete`/`no_show`, being the
  appointment's provider does not itself grant metadata-edit rights; every
  caller needs `CALENDAR_WRITE_ROLES` (fixed in the MED-005 repair round —
  an earlier version incorrectly extended the complete/no-show bypass to
  metadata edits too, which would have let e.g. an `AUDITOR` acting as
  their own appointment's provider rewrite the patient's phone/email).
  Regression-tested in
  `backend/tests/integration/test_appointments_api.py` (self-provider
  without a write role gets `403`).
* **Threat: over-restrictive availability lookup blocking legitimate
  self-service.** `GET /api/v1/availability` allows any active member to
  query availability for themselves as the provider
  (`require_calendar_read_or_self`), regardless of role — task.md's
  authorization matrix requires this self-scope carve-out; an earlier
  version incorrectly rejected every caller outside `CALENDAR_READ_ROLES`
  even for their own schedule (fixed in the MED-005 repair round). The
  self-scope comparison is always against the server-resolved
  `TenantContext.user_id`, never a client-supplied claim — a caller cannot
  spoof another provider's identity via the `provider_id` query parameter
  to gain that provider's availability view.
* **Threat: metadata PATCH unable to clear previously-set PII, or
  silently smuggling a room change past validation.** `AppointmentMetadataUpdate`
  distinguishes "field omitted" from "field explicitly `null`" via
  Pydantic's `model_fields_set` (not a plain `if value is not None`
  filter, which cannot tell the two apart) — a caller can clear
  `patient_phone`/`patient_email`/`notes`/`room_id` by sending an
  explicit `null`, while an omitted field is left untouched (fixed in a
  second MED-005 repair round: an earlier version filtered out every
  `None` value unconditionally, so a previously-set phone/email/notes
  could never be removed). `room_id` changes go through the same
  tenant/active-room/availability validation as `POST`/`reschedule`
  (never a bare column write) — an inactive room is `409
  room_unavailable`, a cross-tenant room is `404`, and a genuinely
  occupied room/time is `409 appointment_conflict`/`outside_schedule`
  via the same `AvailabilityService`/DB-exclusion-constraint pair
  documented above, not a separate, weaker check.
  `patient_display_name` cannot be cleared (rejected at the schema
  layer with `422`) since it is not nullable on the `Appointment` model.
* **Threat: booking outside a provider's authorized availability going
  unnoticed.** The `override_availability` escape hatch is restricted to
  `CALENDAR_OVERRIDE_ROLES` (owner/manager) only, requires a non-empty
  `override_reason`, and always emits a distinct `appointment.override_used`
  audit event in addition to the normal `appointment.created`/
  `appointment.rescheduled` event — an override is never silent.
* **Threat: unbounded query ranges used for denial-of-service or excessive
  data exposure.** `GET /api/v1/availability` and `GET
  /api/v1/calendar-blocks` both reject a `date_from`/`date_to` range wider
  than 31 days (`409 Conflict`) — there is no unbounded "give me everything"
  query path.
* **Threat: booking a stale/inactive resource (deactivated room, service
  type, or staff membership).** Every create/reschedule call re-validates
  the provider's membership, the service type, and the room (if any) are
  `active` at the time of the call — a resource deactivated after an
  appointment was created is not retroactively affected, but no NEW
  booking or reschedule can be made against an inactive one.
* **Tenant isolation** follows the same pattern as every other MED-003+
  module: every repository method scopes by `tenant_id` in one query (see
  "Tenant-boundary threat model" above) — cross-tenant appointment/room/
  schedule/block access returns the same 404 as a nonexistent id.

## Patient registry threat model (MED-006)

* **Threat: national-identifier exposure at rest (database compromise).**
  `patient_identifiers` stores only an authenticated AES-256-GCM ciphertext
  envelope and a keyed HMAC lookup digest — no plaintext column exists on
  this table at all, confirmed by a dedicated integration test that queries
  the raw column directly (`test_plaintext_not_persisted_in_database`).
  Tamper/corruption is detected, never silently accepted, because GCM is an
  AEAD primitive (see `app.core.identifier_encryption`).
* **Threat: identifier exposure via search, duplicate-check, or the
  appointment patient-picker.** No response schema anywhere (`
  PatientDetailRead`, `PatientRestrictedRead`, `PatientIdentifierMaskedRead`,
  `DuplicateCandidateRead`) carries `ciphertext`/`lookup_hash` as an
  attribute at all — not merely excluded at serialization time, so an
  accidental future `.model_dump()` of the ORM object cannot leak them
  either. Every identifier ever returned to a client is the pre-computed
  masked suffix only; there is no full-plaintext-reveal endpoint in this
  foundation slice.
* **Threat: cross-tenant identifier collision used to link two different
  people's records.** Not applicable by design: the keyed HMAC input
  includes the tenant id, so the same real-world identifier produces a
  different digest per tenant — uniqueness is enforced per tenant only
  (a partial unique index scoped to `tenant_id` + `lookup_hash`), and
  cross-tenant duplicate matching is explicitly out of scope (confirmed by
  `test_same_identifier_different_tenant_allowed` and
  `test_duplicate_check_no_cross_tenant_candidates`).
* **Threat: encryption/HMAC key compromise blast radius.** Two separate
  secrets (encryption vs. lookup) so compromising one does not compromise
  the other. The envelope's key-id byte means a future rotation to a new
  key never requires re-encrypting the format itself, only re-deriving
  affected rows under the new key (a follow-up background job, not built
  in this slice — see `ARCHITECTURE.md` "Known limitations").
  `resolve_patient_identifier_keys` fails closed if the still-default,
  obviously-insecure placeholder key is in use outside
  `environment=development`/`test`.
* **Threat: contact/identifier PII exposure to a role that shouldn't see
  it.** `CONTENT_EDITOR` has zero patient-registry access (403 on every
  route); `AUDITOR` reads the registry but every response omits
  phone/email/address entirely (never null-filled) via
  `PatientRestrictedRead`, and only ever sees a masked identifier suffix —
  confirmed by `test_auditor_sees_restricted_no_contact_fields`.
* **Threat: duplicate-check/duplicate-candidate responses leaking PII
  beyond what's needed to make a judgment call.** A duplicate candidate
  never includes a raw or masked national identifier at all (even the
  masked form is excluded from that specific response shape), and DOB/
  contact fields are included only for a caller with contact visibility.
* **Threat: an unauthorized caller bypassing a duplicate warning.**
  `duplicate_override` requires `PATIENT_DUPLICATE_OVERRIDE_ROLES`
  (owner/manager); an unauthorized attempt is a `403`, never silently
  downgraded to "proceed without the override" — confirmed by
  `test_duplicate_override_by_operator_rejected`.
* **Threat: editing an existing patient's contact/identity fields around
  the create-path duplicate check.** `PatientService.update` re-runs the
  same duplicate evaluation (same threshold, same override policy) on the
  final effective post-patch state whenever a duplicate-relevant field
  changes, always excluding the patient being edited from its own
  candidate set — a caller cannot create a clean record and then edit it
  into a collision that create would have blocked (repair-round fix,
  confirmed by `test_update_phone_to_match_another_patient_is_blocked`
  and related tests in `test_patient_lifecycle_and_duplicates.py`).
* **Threat: an impossible future date of birth distorting records and
  duplicate matching.** Both create and update reject `date_of_birth`
  later than the tenant's own local calendar date with `invalid_date_of_
  birth`, before any duplicate evaluation or persistence.
* **Threat: no-op archive/reactivate producing misleading audit history.**
  Archiving an already-archived patient (or reactivating an already-active
  one) is rejected with `409 invalid_status_transition` — no mutation, no
  `version` increment, no success audit event.
* **Threat: a client spoofing an appointment's linked-patient contact
  snapshot.** `AppointmentService.create` derives the snapshot server-side
  from the `Patient` record whenever `patient_id` is supplied — any
  client-sent `patient_display_name`/`patient_phone`/`patient_email`
  alongside `patient_id` is ignored, confirmed by
  `test_client_supplied_conflicting_snapshot_is_ignored`.
* **Threat: an appointment linked to a patient later archived, or from
  another tenant.** Cross-tenant `patient_id` is a `404` (never a `403`,
  the same IDOR-prevention rule every other cross-tenant lookup in this
  codebase follows); an archived patient cannot be linked to a *new*
  appointment (`409 patient_archived`).
* **Threat: archive-vs-link race leaving an inconsistent outcome.** Linking
  a patient to a new appointment takes a `SELECT ... FOR UPDATE` row lock
  on the `Patient` (mirroring `MembershipRepository
  .lock_active_owner_ids`'s existing precedent for a different race); a
  concurrent archive's `UPDATE` genuinely blocks on that lock until the
  linking transaction finishes, proven by a real two-connection
  concurrency test
  (`test_archive_serializes_against_concurrent_patient_link_read`), not a
  sequential simulation.
* **Threat: lost updates on concurrent patient edits.** `Patient.version`
  (the same optimistic-locking column/pattern already proven by
  `Appointment.version`) is required on every mutating request; a stale
  value is a `409 stale_version`, proven under real concurrent connections
  by `test_concurrent_update_same_expected_version_exactly_one_wins`.
* **Threat: search used as an enumeration/scraping vector.** The free-text
  `query` parameter has both a minimum (2) and maximum (200) length,
  `limit`/`offset` are bounded (`le=200`), and exact-identifier search is
  restricted to `OWNER`/`MANAGER` only — no route accepts a raw national
  identifier as a `GET` query-string value.
* **Known, accepted limitation:** no explicit rate limiting is layered on
  top of `GET /api/v1/patients` beyond the bounds above in this
  foundation slice — see `ARCHITECTURE.md` → "Patient registry" → "Known
  limitations".

## Notifications threat model (MED-007)

* **Threat: destination exposure at rest (database compromise).**
  `notification_messages.destination_ciphertext` is an authenticated
  AES-256-GCM envelope (the same `app.core.identifier_encryption` module
  MED-006 already proved, reused verbatim) under a **dedicated**
  `notification_destination_encryption_key`/`_key_id` pair — never the
  patient-identifier keys, so a compromise of one key set never
  compromises the other. No plaintext destination column exists anywhere
  on this table, confirmed by
  `test_create_enqueues_exactly_one_outbox_row_and_message` asserting the
  literal destination string is absent from the persisted ciphertext.
* **Threat: destination exposure in transit/at the API boundary.** Every
  API response returns only `destination_masked` (last-4-visible, via
  `app.core.identifier_masking.mask_identifier`) — no response schema
  (`NotificationMessageRestrictedRead`/`NotificationMessageDetailRead`)
  carries `destination_ciphertext` as an attribute at all, so an
  accidental future serialization change cannot leak it.
* **Threat: destination or rendered-body exposure in logs/audit.** Every
  `emit_audit_event` call site across the notification services passes
  only ids/enums/timestamps — confirmed by direct grep finding zero
  `destination`/`body_rendered`/`patient_email`/`patient_phone` references
  anywhere near an `AuditEvent` construction. The development transport
  (`CaptureNotificationTransport`) never writes to stdout/stderr and never
  records the destination or body in its in-memory capture structure.
* **Threat: duplicate send via a retried API request or a crashed
  worker's retry.** A DB unique constraint
  (`uq_notification_outbox_tenant_idempotency_key`), never an
  application-only `exists()` check, enforced via `INSERT ... ON CONFLICT
  DO NOTHING RETURNING` (never insert-then-catch, which would force a
  `rollback()` discarding the caller's own not-yet-committed business
  mutation) — proven by
  `test_duplicate_confirm_retry_creates_exactly_one_outbox_row`.
* **Threat: worker double-claim (two workers processing the same row).**
  `FOR UPDATE SKIP LOCKED` (the first use of that clause in this
  codebase) makes a row already locked by another transaction simply
  invisible to a second worker's claim query, rather than blocking on
  it — proven under two real, separately-synchronized DB connections by
  `test_two_workers_claiming_concurrently_never_overlap`, and again at
  the full worker-service level (20 rows, two independent
  `NotificationWorkerService` instances/transports/threads, zero
  duplicate/lost sends) by
  `test_two_workers_never_double_send_the_same_message`.
* **Threat: a stale lease (crashed worker) blocking a message forever.**
  A periodic reconciliation pass resets a `PROCESSING` row whose
  `locked_at` exceeds `STALE_LEASE_MINUTES` back to `PENDING` — without
  resetting `attempt_count` (a crashed attempt still counts toward the
  bound) — proven by
  `test_stale_lease_recovery_resets_status_without_touching_attempt_count`.
* **Threat: a worker sending to an appointment that was cancelled between
  claim and send.** `NotificationDispatchService` re-checks the
  appointment's current status immediately before any transport call —
  marks the message `SKIPPED` (never `CANCELLED` — no human/system
  explicitly cancelled *this* message) and makes no transport call at
  all — proven by
  `test_claimed_then_cancelled_appointment_is_skipped_not_sent`. This
  bounds the residual race window to "claimed, then changed before the
  worker's own re-check ran" — an unavoidable, explicitly-documented
  property of any asynchronous worker, not a correctness bug.
* **Threat: a stale claimed reminder surviving a reschedule and sending
  for the old appointment time.** The reschedule/complete/no-show bulk
  reminder invalidation deliberately never touches an already-claimed
  row (`PROCESSING` outbox / `SENDING` message — see the in-flight-race
  threat above), so a reminder claimed just before a reschedule commits
  is not itself cancelled by that path. `NotificationDispatchService`'s
  final eligibility re-check closes this gap: immediately before the
  transport call it compares the appointment's CURRENT `starts_at`
  against the `appointment_starts_at` snapshot recorded on the outbox
  payload when the reminder was materialized; a mismatch marks the
  message `SKIPPED` (never `SENT`, never `CANCELLED`, never retried) and
  the transport is never called — proven by
  `test_reschedule_never_cancels_an_in_flight_reminder` (the resumed
  claim resolves `SKIPPED` with zero transport calls) and
  `test_stale_retry_scheduled_reminder_becomes_skipped_after_reschedule`.
  The check compares `starts_at`, never the raw `version` alone — every
  appointment mutation (including a plain `confirm()`) bumps `version`,
  so gating on version equality would incorrectly skip an unrelated,
  still-valid reminder for an appointment that was merely confirmed, not
  rescheduled (proven by
  `test_claimed_reminder_with_unchanged_version_and_start_still_sends`).
* **Threat: a legacy or malformed reminder row bypassing the stale-
  reminder check entirely because its snapshot is missing or unparsable.**
  `_parse_reminder_start_snapshot`/`_reminder_is_stale` are FAIL-CLOSED: a
  missing, `null`, non-string, empty/malformed, or naive (no UTC offset)
  `appointment_starts_at` snapshot is treated as STALE, never as
  "nothing to compare against, so assume eligible". This closes the
  compatibility gap a reminder row enqueued before this snapshot field
  existed would otherwise exploit — such a row has no authoritative
  record of its own materialization-time appointment state, so the
  worker can never actually prove it is still valid, and it resolves to
  `SKIPPED`/`PROCESSED` (zero transport calls, no retry) rather than
  being assumed current — proven by
  `test_legacy_reminder_missing_snapshot_without_reschedule_is_skipped`,
  `test_legacy_reminder_missing_snapshot_after_reschedule_is_skipped`,
  `test_reminder_with_null_snapshot_is_skipped`, and the parametrized
  `test_malformed_snapshot_variants_are_skipped` (empty string, arbitrary
  text, invalid date components, a non-string number, a dict, a list, and
  a naive ISO datetime). No schema migration or JSONB backfill retrofits
  old rows with a snapshot — this is a runtime compatibility policy, not
  a data migration. A genuinely valid snapshot representing the same
  instant under a different UTC offset still sends normally (proven by
  `test_equivalent_timezone_offset_snapshot_still_sends`) — the
  fail-closed policy never rejects a reminder it can actually prove is
  still valid.
* **Threat: template injection / arbitrary code execution via a
  tenant-authored template.** `jinja2.sandbox.SandboxedEnvironment` blocks
  attribute/method access to unsafe objects (confirmed by
  `test_sandboxed_environment_blocks_attribute_traversal` attempting a
  `__subclasses__`-style escape), `StrictUndefined` rejects any variable
  reference outside the explicit allowlist at save time, and no
  `FileSystemLoader` exists (templates render from a string only) — so
  there is no filesystem or network access reachable from template
  content, ever.
* **Threat: arbitrary-recipient abuse (staff messaging an unrelated
  phone/email through this system).** No endpoint, schema, or service
  method anywhere accepts a caller-supplied destination — every send
  uses the snapshotted/current eligible destination per the destination-
  source policy; `NotificationManagementService`'s manual send/resend
  methods only ever resolve the destination from the appointment's own
  linked patient or contact snapshot, never from request input.
* **Threat: this system being repurposed into a marketing/bulk-send
  path.** No endpoint accepts a caller-supplied recipient list, no model
  has a marketing-consent or bulk-eligibility field, and
  `PatientCommunicationPreference` is explicitly documented and tested as
  a transactional-only concept (`test_get_or_create_returns_defaults`
  asserts no `marketing`/`newsletter` key ever appears in the API
  response).
* **Threat: cross-tenant notification-history leakage.** Every
  repository method used by `NotificationHistoryService` is tenant-scoped
  in a single query (never unscoped-then-compare); a cross-tenant
  message/appointment lookup is a `404`, never a `403`, the same
  IDOR-prevention rule every other domain in this codebase follows —
  proven by `test_notification_detail_and_cross_tenant_404`.
* **Threat: rendered-body/delivery-error exposure to a role that
  shouldn't see it.** `AUDITOR` gets masked destinations and no rendered
  body (`NotificationMessageRestrictedRead` — the field is entirely
  absent, not null-filled) via the same centralized-serializer chokepoint
  pattern `app.api.appointments`/`app.api.patients` already established —
  proven by `test_appointment_history_masks_body_for_auditor`.
  `CONTENT_EDITOR` has template read/write only — zero destination,
  history, or send access, confirmed by
  `test_content_editor_has_no_history_access`.
* **Known, accepted limitation: no guaranteed exactly-once external
  delivery.** At-least-once delivery-attempt processing, best-effort
  exactly-once *logical message creation* (guaranteed by the idempotency
  constraint) — never claimed as exactly-once *external* send, since a
  crash between "provider call succeeded" and "DB status update
  committed" is possible with any transport lacking its own
  idempotency-key support. The development transport used by this task
  is itself idempotent-safe in practice (a capture, never a real network
  call), so this is forward-looking documentation for a future real
  provider, not an active gap today.

## Internal test environment threat model (MED-008)

* **Threat: real patient data entering the internal test environment.**
  A visible `INTERNAL TEST ENVIRONMENT` banner (gated by an explicit
  `NEXT_PUBLIC_ENVIRONMENT_NAME=test` flag, never inferred from
  `NODE_ENV`) and a synthetic-data warning on the patient-creation form
  reduce this risk; the seed data itself uses only the reserved
  `example.test` domain and obviously-fake identifiers. This is a
  process/UX control, not a backend validation rule — the backend does
  not (and should not) reject a well-formed but real-looking phone
  number, since it has no way to distinguish "real" from "realistic
  synthetic" data.
* **Threat: a real browser session being silently unable to
  authenticate cross-origin.** Building this environment's end-to-end
  test suite surfaced a genuine, previously-undiscovered gap: no
  `CORSMiddleware` existed anywhere in this codebase, so a real browser
  at the frontend's origin could not exchange the session cookie with
  the backend's origin at all (different port = different origin to a
  browser, even on the same host). Fixed with an explicit, allowlist-
  only `Settings.cors_allowed_origins` (never a wildcard - required
  alongside `allow_credentials=True` for the session cookie) - empty by
  default, so no existing deployment's behavior changes unless it
  explicitly configures an origin.
* **Threat: the internal test environment's data being reachable from
  the public internet by default.** Compose port publishing binds to
  the host only by default (no `0.0.0.0` binding is configured); a
  private-LAN exposure mode is documented as explicit future scope only,
  never enabled by default.
* **Threat: destructive tooling (reset/restore) running against the
  wrong database.** `run-reset-test-environment.ps1` requires an
  explicit `-ConfirmReset` switch and targets only the exact named
  `postgres-test-env-data` Postgres volume (never a wildcard, never
  `docker volume prune`); `run-restore-test-environment.ps1` requires
  `-ConfirmRestore` and a matching compose-project-name sanity check
  before it will `DROP DATABASE`. Neither is reachable from any API
  endpoint - both are operator-invoked scripts only.
* **Threat: seed data being created outside a safe environment.**
  `python -m app.seed` refuses outright unless `settings.environment in
  ("development", "test")` AND `settings.seed_enabled` is `True` -
  checked both at `Settings` construction time
  (`Settings._validate_seed_enabled`) and again at the point of use in
  `app.seed._require_seed_allowed` (defense in depth). It is a CLI/
  one-shot Compose service invocation only, never a public HTTP
  endpoint.
* **Threat: a committed test-account credential (Codex repair finding,
  MED-008 repair cycle).** Every seeded account's password comes
  EXCLUSIVELY from an environment variable
  (`SEED_OWNER_PASSWORD`/`SEED_MANAGER_PASSWORD`/`SEED_OPERATOR_PASSWORD`/
  `SEED_CONTENT_EDITOR_PASSWORD`/`SEED_AUDITOR_PASSWORD`/
  `SEED_ISOLATION_OWNER_PASSWORD`) - there is no source-level fallback
  literal anywhere (`app.seed`, the smoke-test script, or the Playwright
  E2E helpers), and `.env.test-environment.example` ships only the
  non-functional `SET_ME` placeholder, which the seed/smoke/E2E all
  explicitly reject. `app.seed._require_password` validates every
  variable (present, non-empty, not a placeholder marker, satisfies the
  same password policy every real account uses) BEFORE any database
  write begins - a single missing/invalid variable refuses the entire
  seed run with zero partial mutation. Every failure message names only
  the offending variable, never its value.
* **Threat: credential/secret leakage via backup or log output.**
  `run-backup-test-environment.ps1` runs `pg_dump` INSIDE the postgres
  container via `docker compose exec` - no password is ever passed on
  this repository's own script command lines, and no credential appears
  in the generated backup filename. Backend/worker/migration-runner/
  seed logs never include passwords, session cookies, CSRF tokens,
  encryption keys, raw patient identifiers, raw phone/email values,
  rendered notification bodies, or full database connection URLs (see
  "Logging" below, unchanged by this task).
* **Not new scope**: role enforcement, tenant isolation, encrypted
  sensitive fields, and masked frontend views are all already
  implemented (MED-002 through MED-007) and unchanged by this task -
  MED-008 only proves them end-to-end through a real browser session
  rather than adding new authorization logic.
* **Threat: a documented setup flow that silently does not do what the
  docs say (Codex repair finding, MED-008 repair cycle).** The guide told
  operators to create `.env.test-environment`, but no Compose invocation
  in any script or doc actually passed `--env-file` to read it - Docker
  Compose only auto-loads a plain `.env`. Fixed by wiring
  `--env-file <path>` (default `.env.test-environment`, an `-EnvFile`
  parameter on every Compose-invoking script) into every documented and
  scripted invocation; each such script now refuses outright, before
  touching anything, if the resolved file does not exist. A safe,
  read-only, non-evaluating parser (`.ai-workflow/scripts/lib/EnvFile.
  ps1`'s `Import-TestEnvFile`, and `frontend/e2e/load-test-env-file.ts`'s
  `loadTestEnvFileIfPresent`) fills in the same file's values for the two
  processes that talk to the running stack directly rather than through
  Compose (the smoke test, and Playwright) - neither ever logs a value,
  neither ever overwrites a variable already exported in the calling
  shell, and both are a silent no-op when the file is absent.
* **Threat: `seed()` treating "the primary tenant exists" as proof the
  entire dataset is present (Codex repair finding, MED-008 repair
  cycle).** A partially-missing environment (e.g. the isolation tenant,
  or one role account, deleted) used to be stuck until a destructive
  reset, since a rerun of the seed no-opped on the primary tenant alone.
  `app.seed` now reconciles every managed tenant/account/membership/
  scheduling-record/patient/appointment independently by a stable
  natural key (slug/email/code/day-of-week) and reports `seeded`/
  `reconciled`/`already_seeded` accordingly - never a duplicate, never an
  overwrite of an existing row's fields (in particular, an existing
  account's password is never reset by a reconciliation run - see
  `docs/internal-testing.md` → "Rotation"), and never touches a record an
  operator created manually through the UI.
* **Threat: a failed seed run leaving a partially-seeded, inconsistent
  environment (Codex repair finding, MED-008 repair cycle 6).**
  `PatientService`/`AppointmentService` normally commit as each call
  completes (correct for a real per-request API call), so a failure
  partway through the seed's patient/appointment loop used to be able to
  leave earlier patients/appointments permanently persisted even though
  the run as a whole failed. Both services now accept an internal-only
  `commit=False` (default `True`, unchanged for every production API
  route - this never weakens or changes any existing endpoint's
  behavior) that only `app.seed` uses, making `seed()`'s own single
  commit/rollback the sole transaction boundary for the entire run - a
  failure at any point rolls back everything from that run, never a
  partial dataset.
* **Threat: appointment fixture reconciliation matching "any appointment
  for this patient", letting a manually created appointment mask a
  missing seed fixture (Codex repair finding, MED-008 repair cycle 6).**
  Superseded by a stronger fix (MED-008 repair cycle, later Codex
  finding): the interim (room, service type) heuristic could itself
  still be satisfied by a manually created appointment for the same
  seeded patient that happened to reuse the same seeded room/service
  pair. Each seeded patient's ONE designated fixture is now identified
  by an explicit, deterministic UUIDv5 (a fixed namespace constant plus
  `"<tenant-slug>:<fixture-key>"`) - internal-only, never a public API
  input, never patient-visible - so no manually/UI-created appointment,
  regardless of how closely it resembles the fixture (same patient,
  room, service, time, or even status), can ever be mistaken for it. A
  genuinely deleted seed fixture is still reliably recreated under the
  exact same id.
* **Threat: the internal test environment only ever proving EMAIL
  channel behavior, leaving SMS completely unseeded and unverified
  (Codex repair finding, MED-008 repair cycle).** `app.seed` now creates
  one reminder rule per entry in `SUPPORTED_PATIENT_FACING_CHANNELS`
  (sourced from the same `NotificationChannel` enum every other layer
  uses, never a hand-maintained duplicate list) and ensures at least one
  seeded patient prefers SMS, so a real, captured, terminally-processed
  message exists for EVERY supported channel - never just email. SMS
  destinations use the same synthetic, non-routable convention as every
  other seeded contact value; the `development_capture` transport
  remains the only transport configured in this environment (see
  `app.services.notification_transport`) - no real SMS/email provider is
  added, and no network call of any kind is made for either channel.
  Destination masking (`destination_masked`) is unchanged and applies
  identically regardless of channel.
* **Threat: persisted MED-008 evidence reports (Codex repair finding,
  MED-008 repair cycle) leaking a credential, cookie, token, or raw
  exception detail.** Every evidence writer (`run-smoke-test.ps1`,
  `run-runtime-validation.ps1`, `run-backup-restore-validation.ps1`,
  `frontend/scripts/convert-playwright-json-to-evidence.ts`) emits only
  a fixed, safe set of fields (step/phase names, a deterministic
  `safe_error_code` slug, counts, booleans, the git commit, a UTC
  timestamp) - never a password value, an env file's contents, a raw
  `Exception`/stack trace, a cookie/session token, or a full HTTP
  response body. A FAIL report (including one from an early preflight
  failure, e.g. a missing `SEED_OWNER_PASSWORD`) is written through the
  exact same code path as a PASS report and atomically replaces any
  prior report at that path - a stale PASS can never survive a
  subsequent failing run, and a failing run can never be silently
  dropped in favor of an old PASS.

## Logging

* Logging is structured (not free-text patient data).
* Logs must never contain patient-identifying information, credentials, or
  full request/response bodies once real data exists.
* Redaction is applied at the logging boundary, not left to callers to
  remember.

## Audit

* Once the `audit` module (a persistent, immutable store) exists, every
  state-changing business action must produce an audit record capturing
  actor, tenant, action, and timestamp.
* **[implemented — foundation, interim]** `app.core.audit.emit_audit_event`
  is a structured-logging adapter behind a stable call site — see
  "Audit-event flow" in `ARCHITECTURE.md`. It already captures event type,
  tenant id, actor user id, target resource type/id, outcome, timestamp,
  and correlation id for every tenant-scoped mutation (success and
  rejection), but is not yet a durable/immutable store.

## AI-specific restrictions

* LLM components are restricted to language understanding and response
  composition only — see "AI boundary" in `ARCHITECTURE.md`.
* An LLM must never be permitted to make a diagnostic or clinical decision.
* An LLM must never directly execute a database write or scheduling action;
  all actions go through deterministic, independently-authorized services.

## Dependency maintenance

* Dependencies are pinned via lock files (`requirements`/`uv.lock` or
  equivalent for backend, `package-lock.json` for frontend).
* Vulnerability warnings from `pip`, `npm audit`, or Dependabot-equivalent
  tooling are not suppressed; they are triaged.

## GDPR-oriented design

* Data minimization: only fields required for a specific, scoped feature are
  modeled — no speculative "just in case" personal fields.
* Right to erasure and data portability are architectural concerns for the
  `tenants`/`practitioners`/`conversations` modules once implemented, not an
  afterthought.
* The patient registry (MED-006) applies privacy-by-design controls
  (encryption at rest for national identifiers, field-level PII
  authorization, data minimization on the minimal-record rule) — this is a
  set of engineering controls, not a legal compliance certification; no
  formal GDPR audit or certification has been performed.

## Backups & incident response (planned)

* Production backup strategy, retention, and restore testing must be defined
  before any production deployment — out of scope for the foundation stage.
* An incident response runbook must exist before real patient data is
  processed.

## Authentication known limitations

* No email delivery exists for password-reset or invitation links — the
  backend issues and validates tokens, but nothing sends the email.
  MED-007 (see "Notifications threat model (MED-007)" above) later builds
  a real notification delivery pipeline, but strictly for appointment-
  lifecycle events through its own outbox/worker/template stack —
  password-reset and invitation links are a separate, unrelated code
  path that was never wired into it, and still have no delivery mechanism
  of any kind. Do not claim email delivery, MFA, or SSO exist anywhere in
  operator-facing material until they are actually implemented.
* No production deployment, secret-rotation, or monitoring work has been
  done for the auth subsystem specifically; this remains foundation-stage
  code pending a real threat-model review before real patient data.

## Threat modeling

* A formal threat model must be produced and reviewed before this platform
  processes any real health data. The foundation stage intentionally excludes
  authentication and data processing to keep the attack surface minimal until
  that review happens.

## Vulnerability reporting

* During local foundation development, report issues by opening a task in
  `tasks/` describing the issue, impact, and suggested remediation. A formal
  external reporting channel will be defined before any deployment.
