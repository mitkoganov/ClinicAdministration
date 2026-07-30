"""MED-008: `python -m app.seed` - deterministic, environment-gated
synthetic data for the internal test environment. Never a public API
endpoint (see tasks/current/task.md "API/seed safety"). Refuses outright
unless `settings.environment in ("development", "test")` AND
`settings.seed_enabled` is `True` - both checked, fail-closed, mirroring
`Settings._validate_seed_enabled`'s own construction-time policy (this is
a second, defense-in-depth check at the point of use, since a caller
could in principle construct a `Settings` instance that already passed
validation and then invoke this module directly).

Reconciliation, not a single global marker (Codex repair finding,
MED-008 repair cycle): the presence of the primary tenant alone used to
be treated as proof the entire dataset existed, so a partially-missing
environment (e.g. the isolation tenant deleted, or one role account
missing) could never be healed by rerunning this command. Every managed
entity - both tenants, all six accounts/memberships, the supporting
scheduling records, and the seeded patients/appointments - is now
checked and created independently, by a stable natural key (slug/email/
code/day-of-week), never a count-based or single-marker heuristic. A
result of `already_seeded` now means every one of those entities was
individually confirmed present, not merely that the primary tenant row
exists.

Never destructive, never touches an operator-created record: every
`_ensure_*` helper only ever looks for its OWN fixed natural key and
creates it if (and only if) missing - it never deletes, overwrites, or
resets an existing row's fields (including an existing account's
password - see `_ensure_account`).

Atomic end-to-end (Codex repair finding, MED-008 repair cycle 6): the
ENTIRE reconciliation - both tenants, every account/membership/
scheduling record, AND patient/appointment reconciliation - is flush-only
until `seed()`'s own single final `db.commit()`. `PatientService.create`
and `AppointmentService.create`/`confirm`/`cancel`/`complete`/`no_show`
each accept an internal-only `commit=False` argument (default `True`,
unchanged for every production API route) that skips their normal
per-call commit and SUCCESS-audit emission, leaving this module's own
`seed()` as the single transaction boundary for the whole run. A failure
at ANY point - mid-tenant-bootstrap, mid-patient, or mid-appointment -
rolls back the ENTIRE run via one `db.rollback()`; nothing partial is
ever left committed. A subsequent rerun after such a failure starts
clean and reconciles from scratch, same as any other partially-missing
environment (see `_ensure_*`'s natural-key checks below).

No real PII: every value uses the reserved `example.test`/synthetic-
identifier convention documented in tasks/current/task.md "Synthetic seed
data"."""

import logging
import os
import sys
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.passwords import InvalidPasswordError, hash_password, validate_password_policy
from app.core.tenant_context import TenantContext
from app.db.session import SessionLocal
from app.models.appointment import Appointment, AppointmentStatus
from app.models.appointment_service_type import AppointmentServiceType, ServiceTypeStatus
from app.models.clinic_room import ClinicRoom, ClinicRoomStatus
from app.models.membership import MembershipRole, MembershipStatus, TenantMembership
from app.models.notification_common import NotificationChannel
from app.models.notification_message import MessageStatus, NotificationMessage
from app.models.provider_schedule import ProviderSchedule, ProviderScheduleStatus
from app.models.reminder_rule import AppointmentReminderRule
from app.models.tenant import Tenant, TenantStatus
from app.models.user_account import EmailVerificationState, UserAccount, UserAccountStatus
from app.repositories.notification_outbox import NotificationOutboxRepository
from app.repositories.notification_settings import TenantNotificationSettingsRepository
from app.repositories.patient_communication_preference import (
    PatientCommunicationPreferenceRepository,
)
from app.services.appointment_service import AppointmentService
from app.services.notification_dispatch_service import NotificationDispatchService
from app.services.notification_transport import CaptureNotificationTransport
from app.services.patient_communication_preference_service import (
    PatientCommunicationPreferenceService,
)
from app.services.patient_service import PatientService

# Authoritative patient-facing supported channels (Codex repair finding,
# MED-008 repair cycle) - read from the SAME enum every other layer of
# the codebase uses, never a hand-maintained duplicate list.
# `NotificationChannel.INTERNAL` is the development/test transport's own
# channel, never a real tenant-facing channel - explicitly excluded.
SUPPORTED_PATIENT_FACING_CHANNELS: tuple[NotificationChannel, ...] = (
    NotificationChannel.EMAIL,
    NotificationChannel.SMS,
)

logger = logging.getLogger("seed")

PRIMARY_TENANT_SLUG = "internal-test-clinic"
ISOLATION_TENANT_SLUG = "internal-test-isolation"

# Collision-proof managed-appointment fixture identity (MED-008 repair
# cycle, Codex finding): the previous natural key - (patient, room,
# service type) - could be matched by an ordinary UI-created appointment
# for the same seeded patient that happened to reuse the same seeded
# room/service pair, causing the seed to mistake an operator's manual
# record for its own managed fixture (reschedule it, treat it as capture
# evidence, or skip recreating the real fixture entirely).
#
# Every managed fixture now gets an explicit, deterministic UUIDv5,
# derived from a fixed namespace + `"<tenant-slug>:<fixture-key>"` - the
# SAME tenant+key always derives the SAME UUID (stable across reruns,
# account/provider recreation, and even a deleted-and-recreated
# fixture), while a `uuid4()`-random appointment created through the
# real UI has a collision probability against any one fixed UUIDv5 that
# is the same as two random UUIDs colliding (effectively zero - not
# "unlikely", genuinely infeasible). This is internal-only: never a
# public API input (see AppointmentService.create's own `appointment_id`
# parameter, never wired to `AppointmentCreate`/any request schema), and
# never a patient-visible field - the id column already exists on every
# appointment and is never shown to patients.
#
# No migration needed: `Appointment.id` already accepts an explicit value
# at construction (see AppointmentRepository.create's own `appointment_id`
# parameter) - the column's `default=uuid.uuid4` only ever applies when no
# explicit id is supplied, exactly as every other caller (the public API)
# continues to do.
MED008_APPOINTMENT_FIXTURE_NAMESPACE = uuid.UUID("6f6e2b9a-6f0b-4b8e-9c1d-2f1a7d3e9b40")


def _deterministic_fixture_appointment_id(tenant_slug: str, fixture_key: str) -> uuid.UUID:
    """UUIDv5 derived from this repository's own fixed namespace constant
    plus `"<tenant-slug>:<fixture-key>"` - deliberately never derived from
    any mutable DB-generated UUID (patient id, provider id, tenant id),
    which could change across an account/tenant recreation and would
    silently "lose" the fixture's identity. `tenant_slug`/`fixture_key`
    are this module's own fixed, stable string constants, never anything
    read from the database."""
    return uuid.uuid5(MED008_APPOINTMENT_FIXTURE_NAMESPACE, f"{tenant_slug}:{fixture_key}")


# Role -> (email local-part, display name, required env-var name). Every
# password comes EXCLUSIVELY from the environment - see
# `_require_password` below. There is deliberately no source/committed
# fallback literal of any kind (Codex repair finding, MED-008 repair
# cycle): a committed "safe synthetic default" is still a committed
# credential, which this task's own security policy forbids.
_ROLE_ACCOUNTS: list[tuple[MembershipRole, str, str, str]] = [
    (MembershipRole.OWNER, "owner", "Internal Test Owner", "SEED_OWNER_PASSWORD"),
    (MembershipRole.MANAGER, "manager", "Internal Test Manager", "SEED_MANAGER_PASSWORD"),
    (MembershipRole.OPERATOR, "operator", "Internal Test Operator", "SEED_OPERATOR_PASSWORD"),
    (
        MembershipRole.CONTENT_EDITOR,
        "content-editor",
        "Internal Test Content Editor",
        "SEED_CONTENT_EDITOR_PASSWORD",
    ),
    (MembershipRole.AUDITOR, "auditor", "Internal Test Auditor", "SEED_AUDITOR_PASSWORD"),
]
ISOLATION_OWNER_PASSWORD_ENV_VAR = "SEED_ISOLATION_OWNER_PASSWORD"

# Obvious non-working placeholder tokens a template file might contain
# (e.g. `.env.test-environment.example`) - a value left as one of these
# must be rejected exactly like a missing variable, never silently
# accepted as "the operator's real synthetic password". Compared
# case-insensitively after stripping whitespace.
_PLACEHOLDER_MARKERS = frozenset(
    {"set_me", "set-me", "change_me", "change-me", "changeme", "todo", "replace_me", "replace-me"}
)


class SeedRefusedError(RuntimeError):
    """Raised when seeding is refused outright - never a partial DB
    mutation happens when this is raised (the caller has not yet opened
    any write)."""


def _require_seed_allowed(settings: Settings) -> None:
    if settings.environment not in ("development", "test") or not settings.seed_enabled:
        raise SeedRefusedError(
            "Synthetic seeding refused: requires environment in "
            "('development', 'test') and seed_enabled=True "
            f"(got environment={settings.environment!r}, "
            f"seed_enabled={settings.seed_enabled!r})."
        )


def _require_password(env_var: str) -> str:
    """Reads and validates a required password from the environment -
    NEVER a committed fallback. Raises `SeedRefusedError` naming the
    missing/invalid variable, but never echoing its value, for: missing;
    empty/whitespace-only; an obvious placeholder marker; or a value
    that fails the same password policy every real account password
    must satisfy (see app.core.passwords.validate_password_policy).
    Called before any DB mutation begins (see `seed()`)."""
    raw = os.environ.get(env_var)
    if raw is None or not raw.strip():
        raise SeedRefusedError(
            f"Missing required environment variable: {env_var}. Set it before running the seed "
            "- see docs/internal-testing.md."
        )
    value = raw.strip()
    if value.lower() in _PLACEHOLDER_MARKERS:
        raise SeedRefusedError(
            f"{env_var} is still set to a placeholder value - set a real synthetic password "
            "before running the seed."
        )
    try:
        validate_password_policy(value)
    except InvalidPasswordError as exc:
        raise SeedRefusedError(f"{env_var} does not satisfy the password policy: {exc}") from exc
    return value


def _load_required_passwords() -> dict[str, str]:
    """Validates and returns EVERY required password up front, before any
    DB mutation begins - a single missing/invalid variable refuses the
    entire seed run with zero partial mutation, never partway through
    account creation."""
    passwords = {env_var: _require_password(env_var) for _, _, _, env_var in _ROLE_ACCOUNTS}
    passwords[ISOLATION_OWNER_PASSWORD_ENV_VAR] = _require_password(
        ISOLATION_OWNER_PASSWORD_ENV_VAR
    )
    return passwords


def _make_account(db: Session, *, email: str, display_name: str, password: str) -> UserAccount:
    account = UserAccount(
        normalized_email=email,
        display_name=display_name,
        password_hash=hash_password(password),
        status=UserAccountStatus.ACTIVE,
        email_verification_state=EmailVerificationState.VERIFIED,
    )
    db.add(account)
    db.flush()
    return account


# --- Per-entity reconciliation helpers ---------------------------------
#
# Each `_ensure_*` below is a pure get-or-create keyed on a stable natural
# key (slug/email/code/day-of-week) - never a count, never a single
# "is the parent present" marker. Each returns `(row, created: bool)` so
# callers can accumulate per-category counts for the seed summary and
# determine the overall `seeded`/`reconciled`/`already_seeded` status.
# None of these ever mutates a field on an already-existing row (in
# particular, an existing account's password is never reset here - see
# "Password reconciliation policy" in tasks/current/task.md).


def _get_tenant_by_slug(db: Session, slug: str) -> Tenant | None:
    return db.query(Tenant).filter(Tenant.slug == slug).one_or_none()


def _ensure_tenant(db: Session, *, name: str, slug: str) -> tuple[Tenant, bool]:
    existing = _get_tenant_by_slug(db, slug)
    if existing is not None:
        return existing, False
    tenant = Tenant(name=name, slug=slug, status=TenantStatus.ACTIVE)
    db.add(tenant)
    db.flush()
    return tenant, True


def _get_account_by_email(db: Session, email: str) -> UserAccount | None:
    return db.query(UserAccount).filter(UserAccount.normalized_email == email).one_or_none()


def _ensure_account(
    db: Session, *, email: str, display_name: str, password: str | None
) -> tuple[UserAccount, bool]:
    existing = _get_account_by_email(db, email)
    if existing is not None:
        return existing, False
    if password is None:
        # Only reachable if the up-front "is any required account
        # missing" scan (see `_accounts_incomplete`) disagreed with this
        # per-account check - a defensive guard, not an expected path.
        raise SeedRefusedError(
            f"Internal seed error: account {email} is missing but no password was loaded for it."
        )
    account = _make_account(db, email=email, display_name=display_name, password=password)
    return account, True


def _get_membership(
    db: Session, tenant_id: uuid.UUID, user_id: uuid.UUID
) -> TenantMembership | None:
    return (
        db.query(TenantMembership)
        .filter(TenantMembership.tenant_id == tenant_id, TenantMembership.user_id == user_id)
        .one_or_none()
    )


def _ensure_membership(
    db: Session, tenant_id: uuid.UUID, user_id: uuid.UUID, role: MembershipRole
) -> tuple[TenantMembership, bool]:
    existing = _get_membership(db, tenant_id, user_id)
    if existing is not None:
        return existing, False
    membership = TenantMembership(
        tenant_id=tenant_id, user_id=user_id, role=role, status=MembershipStatus.ACTIVE
    )
    db.add(membership)
    db.flush()
    return membership, True


def _ensure_room(
    db: Session, tenant_id: uuid.UUID, *, name: str, code: str, description: str
) -> tuple[ClinicRoom, bool]:
    existing = (
        db.query(ClinicRoom)
        .filter(ClinicRoom.tenant_id == tenant_id, ClinicRoom.code == code)
        .one_or_none()
    )
    if existing is not None:
        return existing, False
    room = ClinicRoom(
        tenant_id=tenant_id,
        name=name,
        code=code,
        description=description,
        status=ClinicRoomStatus.ACTIVE,
    )
    db.add(room)
    db.flush()
    return room, True


def _ensure_service_type(
    db: Session,
    tenant_id: uuid.UUID,
    *,
    name: str,
    code: str,
    description: str,
    duration_minutes: int,
) -> tuple[AppointmentServiceType, bool]:
    existing = (
        db.query(AppointmentServiceType)
        .filter(AppointmentServiceType.tenant_id == tenant_id, AppointmentServiceType.code == code)
        .one_or_none()
    )
    if existing is not None:
        return existing, False
    service_type = AppointmentServiceType(
        tenant_id=tenant_id,
        name=name,
        code=code,
        description=description,
        default_duration_minutes=duration_minutes,
        buffer_before_minutes=0,
        buffer_after_minutes=0,
        status=ServiceTypeStatus.ACTIVE,
    )
    db.add(service_type)
    db.flush()
    return service_type, True


def _ensure_provider_schedules(
    db: Session, tenant_id: uuid.UUID, provider_user_id: uuid.UUID, room_id: uuid.UUID
) -> int:
    """Natural key per row is (tenant_id, provider_user_id, day_of_week) -
    each of the 7 weekday rows is reconciled independently, so a single
    deleted day is repaired without recreating the other six."""
    created = 0
    for day_of_week in range(7):
        existing = (
            db.query(ProviderSchedule)
            .filter(
                ProviderSchedule.tenant_id == tenant_id,
                ProviderSchedule.provider_user_id == provider_user_id,
                ProviderSchedule.day_of_week == day_of_week,
            )
            .one_or_none()
        )
        if existing is not None:
            continue
        db.add(
            ProviderSchedule(
                tenant_id=tenant_id,
                provider_user_id=provider_user_id,
                day_of_week=day_of_week,
                start_time=time(0, 0),
                end_time=time(23, 59),
                effective_from=date(2020, 1, 1),
                effective_until=None,
                room_id=room_id,
                status=ProviderScheduleStatus.ACTIVE,
            )
        )
        created += 1
    if created:
        db.flush()
    return created


def _ensure_reminder_rule(
    db: Session,
    tenant_id: uuid.UUID,
    *,
    channel: NotificationChannel,
    offset_minutes: int,
    event_type: str,
    created_by_user_id: uuid.UUID,
) -> tuple[AppointmentReminderRule, bool]:
    """Natural key is (tenant_id, channel, event_type) - one rule PER
    supported channel (Codex repair finding, MED-008 repair cycle: a
    single hard-coded email rule could never prove per-channel reminder
    coverage). The DB's own unique index is on
    (tenant_id, channel, offset_minutes) among enabled rules, so distinct
    channels never collide.

    Takes the `NotificationChannel` enum member itself, never its raw
    `.value` string (Codex repair finding, MED-008 repair cycle 6): the
    model's `channel` column is enum-typed, but SQLAlchemy only coerces a
    freshly-constructed row's in-memory attribute back to the enum type
    on a round trip through the database (e.g. after an expiring
    `commit()`) - assigning the bare string here left the in-memory
    object holding a plain `str` for as long as the atomic seed
    transaction stays open (no more expiring commits mid-run), which
    broke any later code in the SAME run expecting `rule.channel` to be
    a real `NotificationChannel` (e.g. `rule.channel.value`)."""
    existing = (
        db.query(AppointmentReminderRule)
        .filter(
            AppointmentReminderRule.tenant_id == tenant_id,
            AppointmentReminderRule.channel == channel,
            AppointmentReminderRule.event_type == event_type,
        )
        .one_or_none()
    )
    if existing is not None:
        return existing, False
    rule = AppointmentReminderRule(
        tenant_id=tenant_id,
        channel=channel,
        offset_minutes=offset_minutes,
        enabled=True,
        event_type=event_type,
        priority=0,
        created_by_user_id=created_by_user_id,
    )
    db.add(rule)
    db.flush()
    return rule, True


def _ensure_tenant_sms_channel_enabled(db: Session, tenant_id: uuid.UUID) -> bool:
    """Creation-only (Codex repair finding: this used to overwrite an
    operator's later change back to the seed default on every rerun).
    SMS is a supported channel (see `SUPPORTED_PATIENT_FACING_CHANNELS`)
    but `TenantNotificationSettings.sms_enabled` defaults to `False`
    (email defaults on), so a brand-new settings row has SMS turned on
    here to make the per-channel capture demo possible from a clean seed.
    If the tenant's settings row already exists - regardless of its
    current `sms_enabled` value - it is never written to: an operator
    disabling SMS after the initial seed must survive every later rerun,
    even though that means a rerun can no longer guarantee SMS capture
    evidence on its own (see the per-channel capture tests, which cover
    the CLEAN initial seed instead)."""
    repo = TenantNotificationSettingsRepository(db)
    if repo.get_by_tenant(tenant_id) is not None:
        return False
    settings = repo.get_or_create_default(tenant_id)
    settings.sms_enabled = True
    db.flush()
    return True


def _ensure_patient_notification_channel(
    db: Session,
    tenant_id: uuid.UUID,
    patient_id: uuid.UUID,
    channel: NotificationChannel,
    *,
    patient_created: bool,
) -> bool:
    """Creation-only (Codex repair finding: this used to reconcile
    `preferred_channel`/`sms_enabled`/`email_enabled` back to the seed's
    desired channel on EVERY run, silently reverting an operator's later
    change - e.g. a patient's preferred channel edited via the real
    preference service/API). The seed's own per-patient default channel is
    applied in exactly two cases: the preference row does not exist yet
    (missing-row reconciliation - recreates it with the desired channel),
    or `patient_created` is `True` (the patient itself was just created
    this run by `_ensure_patient`, which already eagerly created a plain
    EMAIL-default preference row as part of that same call - this is still
    "initial creation time" for the channel, not a later revisit). Any
    OTHER already-existing row - for a patient that already existed before
    this run - is never written to, however it got there (a prior seed run
    or an operator edit). Never touches the event-type notification
    toggles either way - those already default appropriately and are
    outside this function's concern in both paths."""
    repo = PatientCommunicationPreferenceRepository(db)
    existing = repo.get_by_patient(tenant_id, patient_id)
    if existing is not None and not patient_created:
        return False
    preference = repo.get_or_create_default(tenant_id, patient_id)
    preference.preferred_channel = channel
    if channel == NotificationChannel.SMS:
        preference.sms_enabled = True
    if channel == NotificationChannel.EMAIL:
        preference.email_enabled = True
    db.flush()
    return True


def _find_patient_by_email(
    patient_service: PatientService, context: TenantContext, email: str
) -> Any | None:
    items, _total = patient_service.search(
        context,
        query=None,
        patient_number=None,
        phone=None,
        email=email,
        date_of_birth=None,
        status=None,
        limit=1,
        offset=0,
    )
    return items[0] if items else None


def _ensure_patient(
    patient_service: PatientService,
    comm_pref_service: PatientCommunicationPreferenceService,
    context: TenantContext,
    *,
    first: str,
    last: str,
    suffix: str,
    email: str,
    date_of_birth: date,
    notes: str,
) -> tuple[Any, bool]:
    """Natural key is the fixed seeded email address - never a count.
    Never touches an existing patient's fields (a manually-edited or
    operator-created record with a DIFFERENT email is never matched by
    this lookup, so it is never at risk from reconciliation)."""
    existing = _find_patient_by_email(patient_service, context, email)
    if existing is not None:
        return existing, False
    patient = patient_service.create(
        context,
        first_name=first,
        last_name=last,
        middle_name=None,
        preferred_name=None,
        date_of_birth=date_of_birth,
        administrative_sex=None,
        primary_phone=f"+000000{suffix}",
        email=email,
        secondary_phone=None,
        address_line1=None,
        address_line2=None,
        city=None,
        postal_code=None,
        country_code=None,
        notes=notes,
        duplicate_override=False,
        override_reason=None,
        commit=False,
    )
    comm_pref_service.get_or_create(context, patient.id)
    return patient, True


# --- Temporal contract for future-managed seed appointment fixtures
# (Codex repair finding, MED-008 repair cycle 7) - only SCHEDULED/
# CONFIRMED fixtures are "future-managed": their entire purpose (a live
# demo of an upcoming appointment, plus the reminder rows due against
# it) requires a genuinely future `starts_at`, so on a long-lived
# persistent environment they must be reconciled back into a valid
# future window on every seed run, not merely matched by stable
# identity and left as-is. CANCELLED/COMPLETED/NO_SHOW fixtures are
# "historical" by design (see the transition handling in
# `_ensure_appointment` below, which explicitly backdates COMPLETED/
# NO_SHOW at creation time) and are NEVER moved forward - this matches
# `AppointmentService._RESCHEDULABLE_STATUSES` (SCHEDULED/CONFIRMED
# only) exactly, so an operator who has manually transitioned a fixture
# to any other status is never overridden: the service itself would
# reject rescheduling it anyway, but the check below avoids ever
# attempting that call in the first place.
_FUTURE_MANAGED_STATUSES = frozenset({AppointmentStatus.SCHEDULED, AppointmentStatus.CONFIRMED})
# A future-managed fixture must sit at least 24 hours and at most 30
# days ahead of "now" to still count as demo-ready: below the minimum, a
# live demo session could watch it slide into the past mid-session;
# above the maximum, it would never appear on any reasonably-scoped
# calendar view. Both bounds are timezone-aware UTC `datetime`
# comparisons (never a bare calendar-date comparison, which would wrongly
# treat 23:59 today and 00:01 tomorrow as "a day apart").
_MIN_FUTURE_WINDOW = timedelta(hours=24)
_MAX_FUTURE_WINDOW = timedelta(days=30)


def _is_future_fixture_stale(appointment: Appointment) -> bool:
    now = datetime.now(UTC)
    return not (now + _MIN_FUTURE_WINDOW <= appointment.starts_at <= now + _MAX_FUTURE_WINDOW)


def _deterministic_future_slot(
    *, minutes_ahead: int, duration: timedelta
) -> tuple[datetime, datetime]:
    """Deterministic UTC anchor - the next UTC day boundary at 09:00,
    plus the fixture's own day offset (derived from the same fixed
    `minutes_ahead` spec value used at initial creation - see
    `_PRIMARY_PATIENT_SPECS`) - never raw seconds from the current
    execution instant, so repeated seed runs on the same calendar day
    converge on the exact same target instead of drifting a few seconds
    apart every run."""
    day_offset = max(minutes_ahead // (60 * 24), 1)
    anchor = (datetime.now(UTC) + timedelta(days=1)).replace(
        hour=9, minute=0, second=0, microsecond=0
    )
    starts_at = anchor + timedelta(days=day_offset - 1)
    ends_at = starts_at + duration
    return starts_at, ends_at


def _reschedule_stale_future_fixture(
    appointment_service: AppointmentService,
    context: TenantContext,
    appointment: Appointment,
    *,
    minutes_ahead: int,
) -> Appointment:
    """Moves the EXACT seed fixture forward via the real `reschedule()`
    service call (never a raw UPDATE) - this correctly invalidates its
    stale pending reminders and materializes fresh ones against the new
    time, per the same MED-007 reminder-invalidation contract every
    other reschedule already follows (see `AppointmentService.
    reschedule`'s own docstring). Preserves the fixture's stable
    identity, its duration, and its current status - only `starts_at`/
    `ends_at` change."""
    duration = appointment.ends_at - appointment.starts_at
    starts_at, ends_at = _deterministic_future_slot(minutes_ahead=minutes_ahead, duration=duration)
    return appointment_service.reschedule(
        context,
        appointment.id,
        appointment.version,
        starts_at=starts_at,
        ends_at=ends_at,
        commit=False,
    )


def _get_appointment_by_id(
    db: Session, tenant_id: uuid.UUID, appointment_id: uuid.UUID
) -> Appointment | None:
    return (
        db.query(Appointment)
        .filter(Appointment.id == appointment_id, Appointment.tenant_id == tenant_id)
        .one_or_none()
    )


def _ensure_appointment(
    appointment_service: AppointmentService,
    db: Session,
    context: TenantContext,
    *,
    fixture_id: uuid.UUID,
    patient_id: uuid.UUID,
    provider_user_id: uuid.UUID,
    room_id: uuid.UUID,
    service_type_id: uuid.UUID,
    minutes_ahead: int,
    notes: str,
    transition: str,
) -> tuple[Any, bool, bool]:
    """Identity (MED-008 repair cycle, Codex finding: collision-proof
    fixture identity) is now the exact, deterministic `fixture_id` itself
    - an explicit primary-key lookup, never a heuristic composite of
    (patient, room, service type) a manually created appointment for the
    same seeded patient/room/service could accidentally satisfy. Every
    OTHER appointment in the tenant - regardless of how closely it
    resembles this fixture (same patient, same room, same service, even
    the same time/status) - can never match here, since it was never
    inserted under this exact id. See `_deterministic_fixture_appointment_id`
    for how `fixture_id` itself is derived.

    A pre-existing appointment that matches the OLD (patient, room,
    service type) heuristic but was never created under this deterministic
    id (i.e. seeded by an earlier version of this module, or genuinely a
    manual/legacy row) is invisible to this lookup - it is never touched,
    never reused, and never deleted; a fresh, separate deterministic
    fixture is created alongside it (see docs/internal-testing.md
    "Managed appointment fixture identity" for this documented, migration-
    free legacy-coexistence policy).

    Returns `(appointment, created, rescheduled)` - `rescheduled` is
    `True` only when an existing, otherwise-untouched fixture was moved
    forward because it had drifted stale (see the temporal contract
    above `_ensure_appointment`); `created` and `rescheduled` are never
    both `True` at once."""
    seed_fixture = _get_appointment_by_id(db, context.tenant_id, fixture_id)
    if seed_fixture is not None:
        if seed_fixture.status in _FUTURE_MANAGED_STATUSES and _is_future_fixture_stale(
            seed_fixture
        ):
            rescheduled_fixture = _reschedule_stale_future_fixture(
                appointment_service, context, seed_fixture, minutes_ahead=minutes_ahead
            )
            return rescheduled_fixture, False, True
        return seed_fixture, False, False

    now = datetime.now(UTC)
    starts_at = now + timedelta(minutes=minutes_ahead)
    ends_at = starts_at + timedelta(minutes=30)
    appointment = appointment_service.create(
        context,
        provider_user_id=provider_user_id,
        room_id=room_id,
        service_type_id=service_type_id,
        starts_at=starts_at,
        ends_at=ends_at,
        patient_display_name=None,
        patient_phone=None,
        patient_email=None,
        notes=notes,
        patient_id=patient_id,
        commit=False,
        appointment_id=fixture_id,
    )

    if transition == "confirmed":
        appointment = appointment_service.confirm(context, appointment.id, 1, commit=False)
    elif transition == "cancelled":
        appointment = appointment_service.cancel(
            context,
            appointment.id,
            1,
            reason="Synthetic internal-test cancellation.",
            commit=False,
        )
    elif transition == "completed":
        db.execute(
            update(Appointment)
            .where(Appointment.id == appointment.id)
            .values(
                starts_at=now - timedelta(hours=2), ends_at=now - timedelta(hours=1, minutes=30)
            )
        )
        appointment = appointment_service.complete(context, appointment.id, 1, commit=False)
    elif transition == "no_show":
        db.execute(
            update(Appointment)
            .where(Appointment.id == appointment.id)
            .values(
                starts_at=now - timedelta(hours=3), ends_at=now - timedelta(hours=2, minutes=30)
            )
        )
        appointment = appointment_service.no_show(context, appointment.id, 1, commit=False)
    # transition == "scheduled": no further transition - stays SCHEDULED.

    return appointment, True, False


# (first, last, suffix, email, minutes_ahead, transition, notes, channel,
# fixture_key) for each of the five primary-tenant patients - the fixed
# natural keys reconciled independently by `_ensure_patient`/
# `_ensure_appointment` above. `channel` picks which notification channel
# THIS patient's messages dispatch through (see
# `_ensure_patient_notification_channel`): exactly one patient (Ana
# Testova, the scheduled/first one) is SMS, proving SMS capture coverage
# end-to-end; the rest stay on the EMAIL default - proving EMAIL coverage
# remains intact too (Codex repair finding, MED-008 repair cycle: per-
# supported-channel capture evidence, not email-only). `fixture_key` is
# this fixture's stable half of the deterministic appointment identity
# (see `_deterministic_fixture_appointment_id`) - paired with the tenant
# slug, never with anything mutable/DB-generated.
_PRIMARY_PATIENT_SPECS: list[tuple[str, str, str, str, int, str, str, NotificationChannel, str]] = [
    (
        "Ana",
        "Testova",
        "0001",
        "ana.testova@patients.example.test",
        60 * 24 * 3,
        "scheduled",
        "Synthetic internal-test appointment.",
        NotificationChannel.SMS,
        "ana-scheduled",
    ),
    (
        "Boyan",
        "Sample",
        "0002",
        "boyan.sample@patients.example.test",
        60 * 24 * 5,
        "confirmed",
        "Synthetic internal-test appointment.",
        NotificationChannel.EMAIL,
        "boyan-confirmed",
    ),
    (
        "Vesela",
        "Fixture",
        "0003",
        "vesela.fixture@patients.example.test",
        60 * 24 * 7,
        "cancelled",
        "Synthetic internal-test appointment.",
        NotificationChannel.EMAIL,
        "vesela-cancelled",
    ),
    (
        "Georgi",
        "Synthetic",
        "0004",
        "georgi.synthetic@patients.example.test",
        60,
        "completed",
        "Synthetic internal-test appointment.",
        NotificationChannel.EMAIL,
        "georgi-completed",
    ),
    (
        "Dara",
        "Placeholder",
        "0005",
        "dara.placeholder@patients.example.test",
        90,
        "no_show",
        "Synthetic internal-test appointment.",
        NotificationChannel.EMAIL,
        "dara-no-show",
    ),
]


def _reconcile_primary_tenant(db: Session, passwords: dict[str, str] | None) -> dict[str, Any]:
    tenant, tenant_created = _ensure_tenant(
        db, name="Internal Test Clinic", slug=PRIMARY_TENANT_SLUG
    )

    accounts: dict[str, UserAccount] = {}
    accounts_created = 0
    memberships_created = 0
    for role, local_part, display_name, env_var in _ROLE_ACCOUNTS:
        email = f"{local_part}@internal-test.example.test"
        password = passwords.get(env_var) if passwords else None
        account, account_created = _ensure_account(
            db, email=email, display_name=display_name, password=password
        )
        if account_created:
            accounts_created += 1
        _member, membership_created = _ensure_membership(db, tenant.id, account.id, role)
        if membership_created:
            memberships_created += 1
        accounts[role.value] = account

    owner = accounts[MembershipRole.OWNER.value]
    owner_context = TenantContext(
        user_id=owner.id,
        tenant_id=tenant.id,
        tenant_name=tenant.name,
        membership_id=uuid.uuid4(),  # not read by the services used below
        role=MembershipRole.OWNER,
        membership_status=MembershipStatus.ACTIVE,
    )

    room, room_created = _ensure_room(
        db,
        tenant.id,
        name="Room 1",
        code="R1",
        description="Primary internal-test exam room (synthetic).",
    )
    service_type, service_type_created = _ensure_service_type(
        db,
        tenant.id,
        name="General Checkup",
        code="GEN",
        description="Synthetic internal-test service type.",
        duration_minutes=30,
    )
    schedules_created = _ensure_provider_schedules(db, tenant.id, owner.id, room.id)

    # A reminder rule must exist BEFORE the first appointment is created,
    # since reminders are materialized at create/reschedule time (see
    # tasks/current/task.md "Reminder generation strategy"). One PER
    # supported channel (Codex repair finding, MED-008 repair cycle).
    reminder_rules_created = 0
    for channel in SUPPORTED_PATIENT_FACING_CHANNELS:
        _rule, rule_created = _ensure_reminder_rule(
            db,
            tenant.id,
            channel=channel,
            offset_minutes=60,
            event_type="appointment.reminder_due",
            created_by_user_id=owner.id,
        )
        if rule_created:
            reminder_rules_created += 1

    # SMS defaults OFF at the tenant level (see
    # `_ensure_tenant_sms_channel_enabled`) - must be explicitly turned on
    # for an SMS-preferring patient's messages to actually dispatch,
    # otherwise `NotificationOutboxService` skips them at enqueue time.
    tenant_sms_enabled_created = _ensure_tenant_sms_channel_enabled(db, tenant.id)
    existing_tenant_settings_preserved = not tenant_sms_enabled_created

    patient_service = PatientService(db)
    comm_pref_service = PatientCommunicationPreferenceService(db)
    appointment_service = AppointmentService(db)

    patients_created = 0
    appointments_created = 0
    appointments_rescheduled = 0
    channel_preferences_created = 0
    existing_patient_preferences_preserved = 0
    appt_ids: dict[str, str] = {}
    for (
        first,
        last,
        suffix,
        email,
        minutes_ahead,
        transition,
        notes,
        channel,
        fixture_key,
    ) in _PRIMARY_PATIENT_SPECS:
        patient, patient_created = _ensure_patient(
            patient_service,
            comm_pref_service,
            owner_context,
            first=first,
            last=last,
            suffix=suffix,
            email=email,
            date_of_birth=date(1990, 1, 1),
            notes="Synthetic internal-test patient - not a real person.",
        )
        if patient_created:
            patients_created += 1
        if _ensure_patient_notification_channel(
            db, tenant.id, patient.id, channel, patient_created=patient_created
        ):
            channel_preferences_created += 1
        else:
            existing_patient_preferences_preserved += 1
        fixture_id = _deterministic_fixture_appointment_id(tenant.slug, fixture_key)
        appointment, appointment_created, appointment_rescheduled = _ensure_appointment(
            appointment_service,
            db,
            owner_context,
            fixture_id=fixture_id,
            patient_id=patient.id,
            provider_user_id=owner.id,
            room_id=room.id,
            service_type_id=service_type.id,
            minutes_ahead=minutes_ahead,
            notes=notes,
            transition=transition,
        )
        if appointment_created:
            appointments_created += 1
        if appointment_rescheduled:
            appointments_rescheduled += 1
        appt_ids[transition] = str(appointment.id)

    # Materialize at least one real, captured notification example per
    # supported channel (see "Capture inspection workflow") - claims and
    # dispatches whatever is pending for this tenant through the REAL
    # claim/dispatch code path, never a hand-inserted NotificationMessage
    # row. Harmless (returns zero claimed rows) when nothing new was
    # created this run.
    outbox_repo = NotificationOutboxRepository(db)
    claimed = outbox_repo.claim_batch(batch_size=50, worker_id="seed")
    db.flush()
    dispatch = NotificationDispatchService(db, get_settings(), CaptureNotificationTransport())
    captured_count = 0
    for outbox_row in claimed:
        if outbox_row.tenant_id != tenant.id:
            continue
        dispatch.process_claimed_row(outbox_row, commit=False)
        captured_count += 1

    # Real, queried per-channel capture evidence (not merely "at least
    # one captured message somewhere") - proves BOTH supported channels
    # actually reached a terminal SENT state through the capture
    # transport for this tenant.
    email_messages_captured = (
        db.query(NotificationMessage)
        .filter(
            NotificationMessage.tenant_id == tenant.id,
            NotificationMessage.channel == NotificationChannel.EMAIL,
            NotificationMessage.status == MessageStatus.SENT,
        )
        .count()
    )
    sms_messages_captured = (
        db.query(NotificationMessage)
        .filter(
            NotificationMessage.tenant_id == tenant.id,
            NotificationMessage.channel == NotificationChannel.SMS,
            NotificationMessage.status == MessageStatus.SENT,
        )
        .count()
    )

    created_any = any(
        [
            tenant_created,
            accounts_created > 0,
            memberships_created > 0,
            room_created,
            service_type_created,
            schedules_created > 0,
            reminder_rules_created > 0,
            tenant_sms_enabled_created,
            patients_created > 0,
            appointments_created > 0,
            appointments_rescheduled > 0,
            channel_preferences_created > 0,
        ]
    )

    return {
        "tenant_slug": PRIMARY_TENANT_SLUG,
        "tenant_id": str(tenant.id),
        "tenant_created": tenant_created,
        "accounts": {role: acc.normalized_email for role, acc in accounts.items()},
        "accounts_created": accounts_created,
        "memberships_created": memberships_created,
        "room_created": room_created,
        "service_type_created": service_type_created,
        "schedules_created": schedules_created,
        "reminder_rules_created": reminder_rules_created,
        "tenant_sms_enabled_created": tenant_sms_enabled_created,
        "existing_tenant_settings_preserved": existing_tenant_settings_preserved,
        "patients_created": patients_created,
        "appointments_created": appointments_created,
        "appointments_rescheduled": appointments_rescheduled,
        "channel_preferences_created": channel_preferences_created,
        "existing_patient_preferences_preserved": existing_patient_preferences_preserved,
        "appointments": {
            "scheduled": appt_ids.get("scheduled"),
            "confirmed": appt_ids.get("confirmed"),
            "cancelled": appt_ids.get("cancelled"),
            "completed": appt_ids.get("completed"),
            "no_show": appt_ids.get("no_show"),
        },
        "captured_notifications": captured_count,
        "email_messages_captured": email_messages_captured,
        "sms_messages_captured": sms_messages_captured,
        "created_any": created_any,
    }


def _reconcile_isolation_tenant(db: Session, passwords: dict[str, str] | None) -> dict[str, Any]:
    """A SECOND tenant used exclusively by the tenant-isolation E2E
    scenario - never referenced by any other scenario, so a leak would
    be unambiguous (see tasks/current/task.md "Seed tenants")."""
    tenant, tenant_created = _ensure_tenant(
        db, name="Internal Test Isolation Tenant", slug=ISOLATION_TENANT_SLUG
    )

    email = "isolation-owner@internal-test.example.test"
    password = passwords.get(ISOLATION_OWNER_PASSWORD_ENV_VAR) if passwords else None
    account, account_created = _ensure_account(
        db, email=email, display_name="Internal Test Isolation Owner", password=password
    )
    _member, membership_created = _ensure_membership(
        db, tenant.id, account.id, MembershipRole.OWNER
    )

    owner_context = TenantContext(
        user_id=account.id,
        tenant_id=tenant.id,
        tenant_name=tenant.name,
        membership_id=uuid.uuid4(),
        role=MembershipRole.OWNER,
        membership_status=MembershipStatus.ACTIVE,
    )

    room, room_created = _ensure_room(
        db,
        tenant.id,
        name="Isolation Room",
        code="ISO1",
        description="Isolation-tenant-only synthetic room.",
    )
    service_type, service_type_created = _ensure_service_type(
        db,
        tenant.id,
        name="Isolation Checkup",
        code="ISOGEN",
        description="Isolation-tenant-only synthetic service type.",
        duration_minutes=30,
    )
    schedules_created = _ensure_provider_schedules(db, tenant.id, account.id, room.id)

    patient_service = PatientService(db)
    comm_pref_service = PatientCommunicationPreferenceService(db)
    appointment_service = AppointmentService(db)

    patient, patient_created = _ensure_patient(
        patient_service,
        comm_pref_service,
        owner_context,
        first="Isolation",
        last="OnlyPatient",
        suffix="9999",
        email="isolation.only@patients.example.test",
        date_of_birth=date(1985, 5, 5),
        notes="Isolation-tenant-only synthetic patient - never referenced by any other scenario.",
    )
    appointment, appointment_created, appointment_rescheduled = _ensure_appointment(
        appointment_service,
        db,
        owner_context,
        fixture_id=_deterministic_fixture_appointment_id(tenant.slug, "owner-scheduled"),
        patient_id=patient.id,
        provider_user_id=account.id,
        room_id=room.id,
        service_type_id=service_type.id,
        minutes_ahead=60 * 24 * 4,
        notes="Isolation-tenant-only synthetic appointment.",
        transition="scheduled",
    )

    created_any = any(
        [
            tenant_created,
            account_created,
            membership_created,
            room_created,
            service_type_created,
            schedules_created > 0,
            patient_created,
            appointment_created,
            appointment_rescheduled,
        ]
    )

    return {
        "tenant_slug": ISOLATION_TENANT_SLUG,
        "tenant_id": str(tenant.id),
        "tenant_created": tenant_created,
        "owner_email": account.normalized_email,
        "account_created": account_created,
        "membership_created": membership_created,
        "room_created": room_created,
        "service_type_created": service_type_created,
        "schedules_created": schedules_created,
        "patient_created": patient_created,
        "appointment_created": appointment_created,
        "appointment_rescheduled": appointment_rescheduled,
        "patient_id": str(patient.id),
        "appointment_id": str(appointment.id),
        "created_any": created_any,
    }


def _accounts_incomplete(db: Session) -> bool:
    """True if any of the six required accounts is missing - i.e.
    password validation is actually needed before mutation starts. Lets a
    pure non-account artifact repair (e.g. a deleted reminder rule, with
    every account already present) proceed without requiring every
    password env var to be set/valid - preserving the original
    convenience that a fully-account-complete environment needs no
    password variables at all to repeat/repair its remaining artifacts."""
    for _role, local_part, _display_name, _env_var in _ROLE_ACCOUNTS:
        if _get_account_by_email(db, f"{local_part}@internal-test.example.test") is None:
            return True
    if _get_account_by_email(db, "isolation-owner@internal-test.example.test") is None:
        return True
    return False


def seed(db: Session, settings: Settings | None = None) -> dict[str, Any]:
    """Reconciles the full synthetic dataset inside ONE transaction.
    Every managed entity (both tenants, all accounts/memberships, the
    supporting scheduling records, and the seeded patients/appointments)
    is checked and created independently by a stable natural key - never
    a single "primary tenant exists" marker (Codex repair finding,
    MED-008 repair cycle). Returns:

    - `"seeded"` - neither tenant existed before this call, and this run
      created the entire dataset for the first time.
    - `"reconciled"` - at least one entity was missing and has now been
      created/repaired, but this was not a from-empty first run.
    - `"already_seeded"` - every managed entity was already present;
      nothing was created.

    Never a duplicate, never an overwrite of an existing (possibly
    manually-edited) row - see the `_ensure_*` helpers above."""
    settings = settings or get_settings()
    _require_seed_allowed(settings)

    primary_existed_before = _get_tenant_by_slug(db, PRIMARY_TENANT_SLUG) is not None
    isolation_existed_before = _get_tenant_by_slug(db, ISOLATION_TENANT_SLUG) is not None

    # Validates EVERY required password before opening any write, but
    # ONLY when at least one account actually needs creating - a missing/
    # invalid variable refuses the whole run with zero partial mutation
    # (see `_load_required_passwords`/`_require_password`), while a pure
    # artifact repair with all accounts already present needs no
    # password variables at all.
    passwords = _load_required_passwords() if _accounts_incomplete(db) else None

    try:
        primary_result = _reconcile_primary_tenant(db, passwords)
        isolation_result = _reconcile_isolation_tenant(db, passwords)
        db.commit()
    except Exception:
        db.rollback()
        raise

    created_any = primary_result["created_any"] or isolation_result["created_any"]
    fresh = not primary_existed_before and not isolation_existed_before

    if fresh and created_any:
        status = "seeded"
    elif created_any:
        status = "reconciled"
    else:
        status = "already_seeded"
        logger.info("Internal test seed data already present - skipping (idempotent no-op).")

    return {"status": status, "primary": primary_result, "isolation": isolation_result}


def main() -> int:
    settings = get_settings()
    try:
        _require_seed_allowed(settings)
    except SeedRefusedError as exc:
        print(f"seed refused: {exc}", file=sys.stderr)
        return 1

    db = SessionLocal()
    try:
        summary = seed(db, settings)
    except SeedRefusedError as exc:
        print(f"seed refused: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - top-level CLI boundary
        print(f"seed failed: {exc.__class__.__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()

    primary = summary["primary"]
    isolation = summary["isolation"]
    # Safe summary only - counts and slugs, never passwords, raw PII,
    # password hashes, or database URLs (see tasks/current/task.md "Seed
    # summary").
    tenants_created = int(primary["tenant_created"]) + int(isolation["tenant_created"])
    users_created = primary["accounts_created"] + int(isolation["account_created"])
    memberships_created = primary["memberships_created"] + int(isolation["membership_created"])
    rooms_created = int(primary["room_created"]) + int(isolation["room_created"])
    service_types_created = int(primary["service_type_created"]) + int(
        isolation["service_type_created"]
    )
    schedules_created = primary["schedules_created"] + isolation["schedules_created"]
    reminder_rules_created = primary["reminder_rules_created"]
    patients_created = primary["patients_created"] + int(isolation["patient_created"])
    appointments_created = primary["appointments_created"] + int(isolation["appointment_created"])
    appointments_rescheduled = primary["appointments_rescheduled"] + int(
        isolation["appointment_rescheduled"]
    )
    # Per-channel evidence (Codex repair finding, MED-008 repair cycle) -
    # counts and a channel-ready boolean only, never a destination/body/
    # subject/phone/email/ciphertext/password.
    channels_required = len(SUPPORTED_PATIENT_FACING_CHANNELS)
    channels_ready = sum(
        1
        for count in (primary["email_messages_captured"], primary["sms_messages_captured"])
        if count > 0
    )

    print(
        f"seed status: {summary['status']} "
        f"tenants_created={tenants_created} users_created={users_created} "
        f"memberships_created={memberships_created} rooms_created={rooms_created} "
        f"service_types_created={service_types_created} schedules_created={schedules_created} "
        f"reminder_rules_created={reminder_rules_created} patients_created={patients_created} "
        f"appointments_created={appointments_created} "
        f"appointments_rescheduled={appointments_rescheduled} "
        f"channels_required={channels_required} channels_ready={channels_ready} "
        f"email_messages_captured={primary['email_messages_captured']} "
        f"sms_messages_captured={primary['sms_messages_captured']} "
        f"channel_preferences_created={primary['channel_preferences_created']} "
        f"existing_tenant_settings_preserved={primary['existing_tenant_settings_preserved']} "
        f"existing_patient_preferences_preserved={primary['existing_patient_preferences_preserved']}"
    )
    if summary["status"] in ("seeded", "reconciled"):
        print(f"primary tenant: {primary['tenant_slug']}")
        print(f"isolation tenant: {isolation['tenant_slug']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
