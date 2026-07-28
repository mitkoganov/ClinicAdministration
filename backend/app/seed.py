"""MED-008: `python -m app.seed` - deterministic, idempotent, environment-
gated synthetic data for the internal test environment. Never a public
API endpoint (see tasks/current/task.md "API/seed safety"). Refuses
outright unless `settings.environment in ("development", "test")` AND
`settings.seed_enabled` is `True` - both checked, fail-closed, mirroring
`Settings._validate_seed_enabled`'s own construction-time policy (this is
a second, defense-in-depth check at the point of use, since a caller
could in principle construct a `Settings` instance that already passed
validation and then invoke this module directly).

Idempotency: identified by a fixed, deterministic `Tenant.slug` for the
primary/isolation tenants. If a tenant with that slug already exists,
this entire seed run is a no-op for that tenant - synthetic data is
never duplicated, and no already-existing (possibly manually-edited) test
record is overwritten. Everything happens inside ONE transaction, so a
failure partway through leaves no partial synthetic data behind.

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
from app.models.appointment import Appointment
from app.models.appointment_service_type import AppointmentServiceType, ServiceTypeStatus
from app.models.clinic_room import ClinicRoom, ClinicRoomStatus
from app.models.membership import MembershipRole, MembershipStatus, TenantMembership
from app.models.provider_schedule import ProviderSchedule, ProviderScheduleStatus
from app.models.reminder_rule import AppointmentReminderRule
from app.models.tenant import Tenant, TenantStatus
from app.models.user_account import EmailVerificationState, UserAccount, UserAccountStatus
from app.repositories.notification_outbox import NotificationOutboxRepository
from app.services.appointment_service import AppointmentService
from app.services.notification_dispatch_service import NotificationDispatchService
from app.services.notification_transport import CaptureNotificationTransport
from app.services.patient_communication_preference_service import (
    PatientCommunicationPreferenceService,
)
from app.services.patient_service import PatientService

logger = logging.getLogger("seed")

PRIMARY_TENANT_SLUG = "internal-test-clinic"
ISOLATION_TENANT_SLUG = "internal-test-isolation"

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


def _membership(
    db: Session, tenant: Tenant, user_id: uuid.UUID, role: MembershipRole
) -> TenantMembership:
    membership = TenantMembership(
        tenant_id=tenant.id, user_id=user_id, role=role, status=MembershipStatus.ACTIVE
    )
    db.add(membership)
    db.flush()
    return membership


def _seed_primary_tenant(db: Session, passwords: dict[str, str]) -> dict[str, Any]:
    tenant = Tenant(
        name="Internal Test Clinic",
        slug=PRIMARY_TENANT_SLUG,
        status=TenantStatus.ACTIVE,
    )
    db.add(tenant)
    db.flush()

    accounts: dict[str, UserAccount] = {}
    for role, local_part, display_name, env_var in _ROLE_ACCOUNTS:
        password = passwords[env_var]
        account = _make_account(
            db,
            email=f"{local_part}@internal-test.example.test",
            display_name=display_name,
            password=password,
        )
        _membership(db, tenant, account.id, role)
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

    room = ClinicRoom(
        tenant_id=tenant.id,
        name="Room 1",
        code="R1",
        description="Primary internal-test exam room (synthetic).",
        status=ClinicRoomStatus.ACTIVE,
    )
    db.add(room)
    service_type = AppointmentServiceType(
        tenant_id=tenant.id,
        name="General Checkup",
        code="GEN",
        description="Synthetic internal-test service type.",
        default_duration_minutes=30,
        buffer_before_minutes=0,
        buffer_after_minutes=0,
        status=ServiceTypeStatus.ACTIVE,
    )
    db.add(service_type)
    db.flush()

    for day_of_week in range(7):
        db.add(
            ProviderSchedule(
                tenant_id=tenant.id,
                provider_user_id=owner.id,
                day_of_week=day_of_week,
                start_time=time(0, 0),
                end_time=time(23, 59),
                effective_from=date(2020, 1, 1),
                effective_until=None,
                room_id=room.id,
                status=ProviderScheduleStatus.ACTIVE,
            )
        )
    db.flush()

    # A reminder rule must exist BEFORE the first appointment is created,
    # since reminders are materialized at create/reschedule time (see
    # tasks/current/task.md "Reminder generation strategy").
    db.add(
        AppointmentReminderRule(
            tenant_id=tenant.id,
            channel="email",
            offset_minutes=60,
            enabled=True,
            event_type="appointment.reminder_due",
            priority=0,
            created_by_user_id=owner.id,
        )
    )
    db.flush()

    patient_service = PatientService(db)
    appointment_service = AppointmentService(db)

    def _make_patient(first: str, last: str, suffix: str) -> uuid.UUID:
        patient = patient_service.create(
            owner_context,
            first_name=first,
            last_name=last,
            middle_name=None,
            preferred_name=None,
            date_of_birth=date(1990, 1, 1),
            administrative_sex=None,
            primary_phone=f"+000000{suffix}",
            email=f"{first.lower()}.{last.lower()}@patients.example.test",
            secondary_phone=None,
            address_line1=None,
            address_line2=None,
            city=None,
            postal_code=None,
            country_code=None,
            notes="Synthetic internal-test patient - not a real person.",
            duplicate_override=False,
            override_reason=None,
        )
        PatientCommunicationPreferenceService(db).get_or_create(owner_context, patient.id)
        return patient.id

    patient_scheduled_id = _make_patient("Ana", "Testova", "0001")
    patient_confirmed_id = _make_patient("Boyan", "Sample", "0002")
    patient_cancelled_id = _make_patient("Vesela", "Fixture", "0003")
    patient_completed_id = _make_patient("Georgi", "Synthetic", "0004")
    patient_noshow_id = _make_patient("Dara", "Placeholder", "0005")

    now = datetime.now(UTC)

    def _create_appointment(patient_id: uuid.UUID, minutes_ahead: int) -> Appointment:
        starts_at = now + timedelta(minutes=minutes_ahead)
        ends_at = starts_at + timedelta(minutes=30)
        return appointment_service.create(
            owner_context,
            provider_user_id=owner.id,
            room_id=room.id,
            service_type_id=service_type.id,
            starts_at=starts_at,
            ends_at=ends_at,
            patient_display_name=None,
            patient_phone=None,
            patient_email=None,
            notes="Synthetic internal-test appointment.",
            patient_id=patient_id,
        )

    scheduled_appt = _create_appointment(patient_scheduled_id, 60 * 24 * 3)  # 3 days ahead

    confirmed_appt = _create_appointment(patient_confirmed_id, 60 * 24 * 5)
    confirmed_appt = appointment_service.confirm(owner_context, confirmed_appt.id, 1)

    cancelled_appt = _create_appointment(patient_cancelled_id, 60 * 24 * 7)
    cancelled_appt = appointment_service.cancel(
        owner_context, cancelled_appt.id, 1, reason="Synthetic internal-test cancellation."
    )

    # complete()/no_show() both require a NOT-in-the-future starts_at, but
    # create() itself refuses a past starts_at (see "Cannot create an
    # appointment in the past.") - so these are created in the near
    # future, then their starts_at is backdated directly at the DB level
    # BEFORE the transition, mirroring the exact precedent
    # `tests/integration/test_notification_lifecycle_invalidation_scope.py
    # ::_backdate_appointment_start` already establishes.
    completed_appt = _create_appointment(patient_completed_id, 60)
    db.execute(
        update(Appointment)
        .where(Appointment.id == completed_appt.id)
        .values(starts_at=now - timedelta(hours=2), ends_at=now - timedelta(hours=1, minutes=30))
    )
    completed_appt = appointment_service.complete(owner_context, completed_appt.id, 1)

    noshow_appt = _create_appointment(patient_noshow_id, 90)
    db.execute(
        update(Appointment)
        .where(Appointment.id == noshow_appt.id)
        .values(starts_at=now - timedelta(hours=3), ends_at=now - timedelta(hours=2, minutes=30))
    )
    noshow_appt = appointment_service.no_show(owner_context, noshow_appt.id, 1)

    # Materialize at least one real, captured notification example (see
    # "Capture inspection workflow") - claims and dispatches the
    # `appointment.created` row for the still-SCHEDULED appointment
    # through the REAL claim/dispatch code path, never a hand-inserted
    # NotificationMessage row.
    outbox_repo = NotificationOutboxRepository(db)
    claimed = outbox_repo.claim_batch(batch_size=50, worker_id="seed")
    db.flush()
    dispatch = NotificationDispatchService(db, get_settings(), CaptureNotificationTransport())
    captured_count = 0
    for outbox_row in claimed:
        if outbox_row.tenant_id != tenant.id:
            continue
        dispatch.process_claimed_row(outbox_row)
        captured_count += 1

    return {
        "tenant_slug": PRIMARY_TENANT_SLUG,
        "tenant_id": str(tenant.id),
        "accounts": {role: acc.normalized_email for role, acc in accounts.items()},
        "patients": 5,
        "appointments": {
            "scheduled": str(scheduled_appt.id),
            "confirmed": str(confirmed_appt.id),
            "cancelled": str(cancelled_appt.id),
            "completed": str(completed_appt.id),
            "no_show": str(noshow_appt.id),
        },
        "captured_notifications": captured_count,
    }


def _seed_isolation_tenant(db: Session, passwords: dict[str, str]) -> dict[str, Any]:
    """A SECOND tenant used exclusively by the tenant-isolation E2E
    scenario - never referenced by any other scenario, so a leak would
    be unambiguous (see tasks/current/task.md "Seed tenants")."""
    tenant = Tenant(
        name="Internal Test Isolation Tenant",
        slug=ISOLATION_TENANT_SLUG,
        status=TenantStatus.ACTIVE,
    )
    db.add(tenant)
    db.flush()

    password = passwords[ISOLATION_OWNER_PASSWORD_ENV_VAR]
    account = _make_account(
        db,
        email="isolation-owner@internal-test.example.test",
        display_name="Internal Test Isolation Owner",
        password=password,
    )
    _membership(db, tenant, account.id, MembershipRole.OWNER)

    owner_context = TenantContext(
        user_id=account.id,
        tenant_id=tenant.id,
        tenant_name=tenant.name,
        membership_id=uuid.uuid4(),
        role=MembershipRole.OWNER,
        membership_status=MembershipStatus.ACTIVE,
    )

    room = ClinicRoom(
        tenant_id=tenant.id,
        name="Isolation Room",
        code="ISO1",
        description="Isolation-tenant-only synthetic room.",
        status=ClinicRoomStatus.ACTIVE,
    )
    db.add(room)
    service_type = AppointmentServiceType(
        tenant_id=tenant.id,
        name="Isolation Checkup",
        code="ISOGEN",
        description="Isolation-tenant-only synthetic service type.",
        default_duration_minutes=30,
        buffer_before_minutes=0,
        buffer_after_minutes=0,
        status=ServiceTypeStatus.ACTIVE,
    )
    db.add(service_type)
    db.flush()
    for day_of_week in range(7):
        db.add(
            ProviderSchedule(
                tenant_id=tenant.id,
                provider_user_id=account.id,
                day_of_week=day_of_week,
                start_time=time(0, 0),
                end_time=time(23, 59),
                effective_from=date(2020, 1, 1),
                effective_until=None,
                room_id=room.id,
                status=ProviderScheduleStatus.ACTIVE,
            )
        )
    db.flush()

    patient = PatientService(db).create(
        owner_context,
        first_name="Isolation",
        last_name="OnlyPatient",
        middle_name=None,
        preferred_name=None,
        date_of_birth=date(1985, 5, 5),
        administrative_sex=None,
        primary_phone="+0000009999",
        email="isolation.only@patients.example.test",
        secondary_phone=None,
        address_line1=None,
        address_line2=None,
        city=None,
        postal_code=None,
        country_code=None,
        notes="Isolation-tenant-only synthetic patient - never referenced by any other scenario.",
        duplicate_override=False,
        override_reason=None,
    )

    starts_at = datetime.now(UTC) + timedelta(days=4)
    appointment = AppointmentService(db).create(
        owner_context,
        provider_user_id=account.id,
        room_id=room.id,
        service_type_id=service_type.id,
        starts_at=starts_at,
        ends_at=starts_at + timedelta(minutes=30),
        patient_display_name=None,
        patient_phone=None,
        patient_email=None,
        notes="Isolation-tenant-only synthetic appointment.",
        patient_id=patient.id,
    )

    return {
        "tenant_slug": ISOLATION_TENANT_SLUG,
        "tenant_id": str(tenant.id),
        "owner_email": account.normalized_email,
        "patient_id": str(patient.id),
        "appointment_id": str(appointment.id),
    }


def seed(db: Session, settings: Settings | None = None) -> dict[str, Any]:
    """Runs the full synthetic seed inside ONE transaction. Idempotent at
    the tenant level: if a tenant with `PRIMARY_TENANT_SLUG` already
    exists, this is a safe no-op (never a duplicate, never an overwrite
    of existing data)."""
    settings = settings or get_settings()
    _require_seed_allowed(settings)

    existing_primary = db.query(Tenant).filter(Tenant.slug == PRIMARY_TENANT_SLUG).one_or_none()
    if existing_primary is not None:
        logger.info("Internal test seed data already present - skipping (idempotent no-op).")
        return {"status": "already_seeded", "tenant_slug": PRIMARY_TENANT_SLUG}

    # Validates EVERY required password before opening any write - a
    # missing/invalid variable refuses the whole run with zero partial
    # mutation (see `_load_required_passwords`/`_require_password`).
    passwords = _load_required_passwords()

    try:
        primary_summary = _seed_primary_tenant(db, passwords)
        isolation_summary = _seed_isolation_tenant(db, passwords)
        db.commit()
    except Exception:
        db.rollback()
        raise

    return {"status": "seeded", "primary": primary_summary, "isolation": isolation_summary}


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

    print(f"seed status: {summary['status']}")
    if summary["status"] == "seeded":
        print(f"primary tenant: {summary['primary']['tenant_slug']}")
        print(f"isolation tenant: {summary['isolation']['tenant_slug']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
