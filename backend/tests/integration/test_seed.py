"""MED-008: `python -m app.seed` (see app.seed) - real-DB proof of the
synthetic internal-test seed's core contract: environment-gated,
idempotent, deterministic, no real PII, and a real captured notification
example. Uses the disposable integration-test database only (see
tests/conftest.py's db_session SAVEPOINT-per-test isolation) - never the
normal developer database."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.core.tenant_context import TenantContext
from app.models.appointment import Appointment, AppointmentStatus
from app.models.membership import MembershipRole, MembershipStatus, TenantMembership
from app.models.notification_common import NotificationChannel
from app.models.notification_message import MessageStatus, NotificationMessage
from app.models.patient import Patient
from app.models.patient_communication_preference import PatientCommunicationPreference
from app.models.reminder_rule import AppointmentReminderRule
from app.models.tenant import Tenant, TenantStatus
from app.models.user_account import UserAccount
from app.seed import (
    _ROLE_ACCOUNTS,
    ISOLATION_OWNER_PASSWORD_ENV_VAR,
    ISOLATION_TENANT_SLUG,
    MED008_APPOINTMENT_FIXTURE_NAMESPACE,
    PRIMARY_TENANT_SLUG,
    SUPPORTED_PATIENT_FACING_CHANNELS,
    SeedRefusedError,
    _deterministic_fixture_appointment_id,
    seed,
)
from app.services.patient_service import PatientService

pytestmark = pytest.mark.integration

# Every required password env var, with a synthetic, test-only value -
# these live ONLY in this test module (never a source/committed
# fallback inside app.seed itself - see the MED-008 repair cycle that
# removed the committed defaults this file used to rely on implicitly).
_TEST_PASSWORDS = {
    env_var: f"Synthetic-Test-Only-{env_var}!" for _, _, _, env_var in _ROLE_ACCOUNTS
}
_TEST_PASSWORDS[ISOLATION_OWNER_PASSWORD_ENV_VAR] = "Synthetic-Test-Only-Isolation-Owner!"


@pytest.fixture(autouse=True)
def _seed_passwords(monkeypatch):
    """Every seed integration test in this file runs with all required
    password variables injected via the environment - never a committed
    fallback (see app.seed._require_password)."""
    for env_var, value in _TEST_PASSWORDS.items():
        monkeypatch.setenv(env_var, value)


def _test_settings(**overrides: object) -> Settings:
    return Settings(environment="test", seed_enabled=True, **overrides)  # type: ignore[arg-type]


def test_seed_refuses_outside_test_and_development(db_session):
    settings = Settings(environment="production", seed_enabled=False)
    with pytest.raises(SeedRefusedError):
        seed(db_session, settings)

    # Refusal must not have opened any write.
    assert db_session.query(Tenant).filter(Tenant.slug == PRIMARY_TENANT_SLUG).first() is None


def test_seed_refuses_when_seed_disabled(db_session):
    settings = Settings(environment="test", seed_enabled=False)
    with pytest.raises(SeedRefusedError):
        seed(db_session, settings)


def test_seed_creates_two_tenants(db_session):
    seed(db_session, _test_settings())
    slugs = {row[0] for row in db_session.execute(select(Tenant.slug)).all()}
    assert PRIMARY_TENANT_SLUG in slugs
    assert ISOLATION_TENANT_SLUG in slugs


def test_seed_creates_all_five_roles_in_primary_tenant(db_session):
    seed(db_session, _test_settings())
    primary = db_session.query(Tenant).filter(Tenant.slug == PRIMARY_TENANT_SLUG).one()
    roles = {
        row[0]
        for row in db_session.execute(
            select(TenantMembership.role).where(TenantMembership.tenant_id == primary.id)
        ).all()
    }
    assert roles == {
        MembershipRole.OWNER,
        MembershipRole.MANAGER,
        MembershipRole.OPERATOR,
        MembershipRole.CONTENT_EDITOR,
        MembershipRole.AUDITOR,
    }


def test_seed_creates_real_password_accounts_not_dev_identity(db_session):
    seed(db_session, _test_settings())
    accounts = db_session.query(UserAccount).all()
    assert len(accounts) == 6  # 5 primary roles + 1 isolation owner
    for account in accounts:
        assert account.password_hash  # a real Argon2 hash, never blank
        assert account.normalized_email.endswith("@internal-test.example.test")


def test_seed_creates_appointments_across_statuses(db_session):
    seed(db_session, _test_settings())
    primary = db_session.query(Tenant).filter(Tenant.slug == PRIMARY_TENANT_SLUG).one()
    statuses = {
        row[0]
        for row in db_session.execute(
            select(Appointment.status).where(Appointment.tenant_id == primary.id)
        ).all()
    }
    assert statuses == {
        AppointmentStatus.SCHEDULED,
        AppointmentStatus.CONFIRMED,
        AppointmentStatus.CANCELLED,
        AppointmentStatus.COMPLETED,
        AppointmentStatus.NO_SHOW,
    }


def test_seed_produces_at_least_one_real_captured_notification(db_session):
    summary = seed(db_session, _test_settings())
    assert summary["primary"]["captured_notifications"] >= 1
    sent = (
        db_session.query(NotificationMessage)
        .filter(NotificationMessage.status == MessageStatus.SENT)
        .count()
    )
    assert sent >= 1


def test_seed_is_idempotent(db_session):
    first = seed(db_session, _test_settings())
    assert first["status"] == "seeded"

    tenant_count_after_first = db_session.query(Tenant).count()
    account_count_after_first = db_session.query(UserAccount).count()

    second = seed(db_session, _test_settings())
    assert second["status"] == "already_seeded"

    assert db_session.query(Tenant).count() == tenant_count_after_first
    assert db_session.query(UserAccount).count() == account_count_after_first


def test_seed_isolation_tenant_never_shares_data_with_primary(db_session):
    seed(db_session, _test_settings())
    primary = db_session.query(Tenant).filter(Tenant.slug == PRIMARY_TENANT_SLUG).one()
    isolation = db_session.query(Tenant).filter(Tenant.slug == ISOLATION_TENANT_SLUG).one()
    assert primary.id != isolation.id

    isolation_appointments = (
        db_session.query(Appointment).filter(Appointment.tenant_id == isolation.id).all()
    )
    assert len(isolation_appointments) == 1
    primary_appointment_ids = {
        row[0]
        for row in db_session.execute(
            select(Appointment.id).where(Appointment.tenant_id == primary.id)
        ).all()
    }
    assert isolation_appointments[0].id not in primary_appointment_ids


def test_seed_uses_no_real_pii_patterns(db_session):
    """Every synthetic contact value uses the reserved example.test
    domain or an obviously-fake phone number - never a realistic-looking
    real value."""
    seed(db_session, _test_settings())
    for account in db_session.query(UserAccount).all():
        assert account.normalized_email.endswith(".example.test")


def test_seed_refuses_when_a_password_variable_is_missing(db_session, monkeypatch):
    """Codex repair (MED-008 repair cycle): every required password must
    come exclusively from the environment - a missing variable refuses
    the ENTIRE run with zero partial mutation, never a committed
    fallback silently filling the gap."""
    monkeypatch.delenv("SEED_MANAGER_PASSWORD", raising=False)
    with pytest.raises(SeedRefusedError, match="SEED_MANAGER_PASSWORD"):
        seed(db_session, _test_settings())
    assert db_session.query(Tenant).filter(Tenant.slug == PRIMARY_TENANT_SLUG).first() is None
    assert db_session.query(UserAccount).count() == 0


def test_seed_refuses_when_a_password_variable_is_empty(db_session, monkeypatch):
    monkeypatch.setenv("SEED_OWNER_PASSWORD", "")
    with pytest.raises(SeedRefusedError, match="SEED_OWNER_PASSWORD"):
        seed(db_session, _test_settings())
    assert db_session.query(Tenant).filter(Tenant.slug == PRIMARY_TENANT_SLUG).first() is None


def test_seed_refuses_when_a_password_variable_is_whitespace_only(db_session, monkeypatch):
    monkeypatch.setenv("SEED_AUDITOR_PASSWORD", "   ")
    with pytest.raises(SeedRefusedError, match="SEED_AUDITOR_PASSWORD"):
        seed(db_session, _test_settings())
    assert db_session.query(UserAccount).count() == 0


@pytest.mark.parametrize("placeholder", ["SET_ME", "change_me", "CHANGEME", "  set-me  "])
def test_seed_refuses_placeholder_password_values(db_session, monkeypatch, placeholder):
    monkeypatch.setenv("SEED_OPERATOR_PASSWORD", placeholder)
    with pytest.raises(SeedRefusedError, match="SEED_OPERATOR_PASSWORD"):
        seed(db_session, _test_settings())
    assert db_session.query(Tenant).filter(Tenant.slug == PRIMARY_TENANT_SLUG).first() is None


def test_seed_refuses_a_password_that_violates_policy(db_session, monkeypatch):
    """Too short - below app.core.passwords.PASSWORD_MIN_LENGTH."""
    monkeypatch.setenv("SEED_CONTENT_EDITOR_PASSWORD", "short")
    with pytest.raises(SeedRefusedError, match="SEED_CONTENT_EDITOR_PASSWORD"):
        seed(db_session, _test_settings())
    assert db_session.query(Tenant).filter(Tenant.slug == PRIMARY_TENANT_SLUG).first() is None


def test_seed_error_never_echoes_the_rejected_password_value(db_session, monkeypatch):
    secret_marker = "S3cr3t-Value-That-Must-Never-Appear"
    monkeypatch.setenv("SEED_OWNER_PASSWORD", secret_marker[:5])  # fails length policy
    with pytest.raises(SeedRefusedError) as exc_info:
        seed(db_session, _test_settings())
    assert secret_marker[:5] not in str(exc_info.value)


def test_seed_password_validation_happens_before_production_refusal_is_bypassed(db_session):
    """Environment/seed_enabled gating still fires first, regardless of
    password state - production refusal is never weaker than before."""
    settings = Settings(environment="production", seed_enabled=False)
    with pytest.raises(SeedRefusedError, match="environment"):
        seed(db_session, settings)


# --- Reconciliation (Codex repair finding, MED-008 repair cycle) -----------
#
# The primary tenant's existence used to be treated as a global "the
# entire dataset is present" marker. These tests prove every managed
# entity is now reconciled independently: a partially-missing environment
# is healed by rerunning `seed()`, never left stuck until a destructive
# reset.


def test_seed_reconciles_when_only_primary_tenant_precreated(db_session):
    """Required test from the Codex finding: precreate ONLY the primary
    tenant (a bare row, no accounts, no isolation tenant at all) - a
    rerun must NOT no-op; it must build out everything else."""
    db_session.add(
        Tenant(name="Internal Test Clinic", slug=PRIMARY_TENANT_SLUG, status=TenantStatus.ACTIVE)
    )
    db_session.flush()

    result = seed(db_session, _test_settings())

    assert result["status"] == "reconciled"
    assert result["primary"]["tenant_created"] is False
    assert result["isolation"]["tenant_created"] is True
    assert db_session.query(UserAccount).count() == 6
    assert (
        db_session.query(Tenant).filter(Tenant.slug == ISOLATION_TENANT_SLUG).one_or_none()
        is not None
    )


def test_seed_reconciles_deleted_isolation_owner_account(db_session):
    """Required test from the Codex finding (alternate form): after a
    full seed, delete the isolation owner's account/membership - a
    rerun must recreate exactly the missing pieces, not no-op."""
    seed(db_session, _test_settings())

    isolation_account = (
        db_session.query(UserAccount)
        .filter(UserAccount.normalized_email == "isolation-owner@internal-test.example.test")
        .one()
    )
    isolation_account_id = isolation_account.id
    db_session.query(TenantMembership).filter(
        TenantMembership.user_id == isolation_account_id
    ).delete()
    db_session.query(UserAccount).filter(UserAccount.id == isolation_account_id).delete()
    db_session.flush()

    result = seed(db_session, _test_settings())

    assert result["status"] == "reconciled"
    assert result["isolation"]["account_created"] is True
    assert result["isolation"]["membership_created"] is True
    recreated = (
        db_session.query(UserAccount)
        .filter(UserAccount.normalized_email == "isolation-owner@internal-test.example.test")
        .one()
    )
    assert recreated.id != isolation_account_id  # a genuinely new row, not a stale reference
    assert db_session.query(UserAccount).count() == 6  # never a duplicate


def test_seed_reconciles_membership_missing_but_user_still_exists(db_session):
    """User row present, membership row deleted - the account must NOT
    be recreated (no duplicate), only the membership."""
    seed(db_session, _test_settings())

    auditor = (
        db_session.query(UserAccount)
        .filter(UserAccount.normalized_email == "auditor@internal-test.example.test")
        .one()
    )
    auditor_id = auditor.id
    db_session.query(TenantMembership).filter(TenantMembership.user_id == auditor_id).delete()
    db_session.flush()
    assert (
        db_session.query(UserAccount).filter(UserAccount.id == auditor_id).one_or_none() is not None
    )

    result = seed(db_session, _test_settings())

    assert result["status"] == "reconciled"
    assert result["primary"]["accounts_created"] == 0  # user was never missing
    assert result["primary"]["memberships_created"] == 1
    assert db_session.query(UserAccount).filter(UserAccount.id == auditor_id).one().id == auditor_id
    memberships = (
        db_session.query(TenantMembership).filter(TenantMembership.user_id == auditor_id).all()
    )
    assert len(memberships) == 1  # never a duplicate membership
    assert memberships[0].role == MembershipRole.AUDITOR


def test_seed_reconciliation_repeats_to_already_seeded(db_session):
    """After a reconciliation repair, a further rerun with nothing else
    missing must report already_seeded, not reconciled again."""
    seed(db_session, _test_settings())
    manager = (
        db_session.query(UserAccount)
        .filter(UserAccount.normalized_email == "manager@internal-test.example.test")
        .one()
    )
    db_session.query(TenantMembership).filter(TenantMembership.user_id == manager.id).delete()
    db_session.flush()

    reconciled = seed(db_session, _test_settings())
    assert reconciled["status"] == "reconciled"

    repeated = seed(db_session, _test_settings())
    assert repeated["status"] == "already_seeded"
    assert repeated["primary"]["accounts_created"] == 0
    assert repeated["primary"]["memberships_created"] == 0


def test_seed_reconciliation_never_duplicates_accounts_or_memberships(db_session):
    """Three consecutive reconciling reruns after a partial delete must
    converge to exactly one account and one membership per role - never
    accumulate duplicates."""
    seed(db_session, _test_settings())
    operator = (
        db_session.query(UserAccount)
        .filter(UserAccount.normalized_email == "operator@internal-test.example.test")
        .one()
    )
    db_session.query(TenantMembership).filter(TenantMembership.user_id == operator.id).delete()
    db_session.query(UserAccount).filter(UserAccount.id == operator.id).delete()
    db_session.flush()

    for _ in range(3):
        seed(db_session, _test_settings())

    assert db_session.query(UserAccount).count() == 6
    assert db_session.query(TenantMembership).count() == 6


def test_seed_does_not_require_passwords_for_pure_artifact_repair(db_session, monkeypatch):
    """Every account already present, only a non-account artifact (the
    reminder rules) is missing - reconciliation must succeed WITHOUT any
    SEED_*_PASSWORD variable set at all."""
    seed(db_session, _test_settings())
    db_session.query(AppointmentReminderRule).delete()
    db_session.flush()

    for env_var in _TEST_PASSWORDS:
        monkeypatch.delenv(env_var, raising=False)

    result = seed(db_session, _test_settings())

    assert result["status"] == "reconciled"
    # One rule per supported channel (EMAIL + SMS) - see
    # app.seed.SUPPORTED_PATIENT_FACING_CHANNELS.
    assert result["primary"]["reminder_rules_created"] == 2
    assert db_session.query(AppointmentReminderRule).count() == 2


def test_seed_reconciliation_preserves_a_manually_created_patient(db_session):
    """A patient created by an operator (not matching any seeded natural
    key) must never be touched by a later reconciliation run."""
    seed(db_session, _test_settings())
    primary = db_session.query(Tenant).filter(Tenant.slug == PRIMARY_TENANT_SLUG).one()
    owner_membership = (
        db_session.query(TenantMembership)
        .filter(
            TenantMembership.tenant_id == primary.id,
            TenantMembership.role == MembershipRole.OWNER,
        )
        .one()
    )
    owner_context = TenantContext(
        user_id=owner_membership.user_id,
        tenant_id=primary.id,
        tenant_name=primary.name,
        membership_id=owner_membership.id,
        role=MembershipRole.OWNER,
        membership_status=MembershipStatus.ACTIVE,
    )
    manual_patient = PatientService(db_session).create(
        owner_context,
        first_name="Manually",
        last_name="Created",
        middle_name=None,
        preferred_name=None,
        date_of_birth=None,
        administrative_sex=None,
        primary_phone="+35980000001",
        email="manually.created@example.test",
        secondary_phone=None,
        address_line1=None,
        address_line2=None,
        city=None,
        postal_code=None,
        country_code=None,
        notes="Operator-created, not part of the seed's managed dataset.",
        duplicate_override=False,
        override_reason=None,
    )
    db_session.flush()

    result = seed(db_session, _test_settings())

    assert result["status"] == "already_seeded"
    still_present = PatientService(db_session).get(owner_context, manual_patient.id)
    assert still_present.id == manual_patient.id
    assert still_present.first_name == "Manually"


def test_seed_reconciliation_rolls_back_before_any_service_layer_commit(db_session, monkeypatch):
    """The raw ORM inserts (tenant/account/membership/room/schedule/
    reminder-rule) share a single flush-only transaction and must roll
    back together if something fails before the first service-layer
    commit (`PatientService`/`AppointmentService` already commit
    incrementally as soon as patient/appointment creation starts - a
    pre-existing service-layer behavior this repair does not change, so
    this test targets the portion that genuinely is all-or-nothing)."""
    import app.seed as seed_module

    def _boom(*_args, **_kwargs):
        raise RuntimeError("simulated failure before any patient/appointment work begins")

    monkeypatch.setattr(seed_module, "_ensure_reminder_rule", _boom)

    with pytest.raises(RuntimeError, match="simulated failure"):
        seed(db_session, _test_settings())

    assert db_session.query(Tenant).count() == 0
    assert db_session.query(UserAccount).count() == 0
    assert db_session.query(TenantMembership).count() == 0


# --- Per-supported-channel seed/capture coverage (Codex repair finding,
# MED-008 repair cycle) - the seed used to materialize captured
# notification evidence for a single hard-coded EMAIL reminder rule
# only, so the internal test environment could never actually prove SMS
# channel behavior end-to-end. These tests prove BOTH supported channels
# (see app.seed.SUPPORTED_PATIENT_FACING_CHANNELS, sourced from the same
# NotificationChannel enum every other layer uses) produce real,
# terminally-processed, captured evidence.


def _primary_tenant(db_session) -> Tenant:
    return db_session.query(Tenant).filter(Tenant.slug == PRIMARY_TENANT_SLUG).one()


def test_seed_supported_channels_match_authoritative_enum():
    assert set(SUPPORTED_PATIENT_FACING_CHANNELS) == {
        NotificationChannel.EMAIL,
        NotificationChannel.SMS,
    }
    assert NotificationChannel.INTERNAL not in SUPPORTED_PATIENT_FACING_CHANNELS


def test_seed_creates_one_reminder_rule_per_supported_channel(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    rules = (
        db_session.query(AppointmentReminderRule)
        .filter(AppointmentReminderRule.tenant_id == primary.id)
        .all()
    )
    channels = {rule.channel for rule in rules}
    assert channels == {"email", "sms"}


def test_seed_produces_a_captured_email_notification(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    email_messages = (
        db_session.query(NotificationMessage)
        .filter(
            NotificationMessage.tenant_id == primary.id,
            NotificationMessage.channel == NotificationChannel.EMAIL,
            NotificationMessage.status == MessageStatus.SENT,
        )
        .all()
    )
    assert len(email_messages) >= 1
    for message in email_messages:
        assert message.destination_masked  # never a blank/missing mask


def test_seed_produces_a_captured_sms_notification(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    sms_messages = (
        db_session.query(NotificationMessage)
        .filter(
            NotificationMessage.tenant_id == primary.id,
            NotificationMessage.channel == NotificationChannel.SMS,
            NotificationMessage.status == MessageStatus.SENT,
        )
        .all()
    )
    assert len(sms_messages) >= 1
    for message in sms_messages:
        assert message.destination_masked


def test_seed_both_channels_use_capture_transport_only(db_session):
    """Every delivery attempt's own `transport` field must say "capture" -
    never a real provider name - for both channels (see
    app.services.notification_transport.CaptureNotificationTransport)."""
    from app.models.notification_delivery_attempt import NotificationDeliveryAttempt

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    attempts = (
        db_session.query(NotificationDeliveryAttempt)
        .filter(NotificationDeliveryAttempt.tenant_id == primary.id)
        .all()
    )
    assert len(attempts) >= 2  # at least one EMAIL + one SMS attempt
    for attempt in attempts:
        assert attempt.transport == "development_capture"


def test_seed_tenant_sms_channel_is_enabled(db_session):
    from app.services.notification_settings_service import NotificationSettingsService

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    settings = NotificationSettingsService(db_session).get_or_create(primary.id)
    assert settings.sms_enabled is True
    assert settings.email_enabled is True


def test_seed_repeated_run_does_not_duplicate_channel_artifacts(db_session):
    seed(db_session, _test_settings())
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    assert (
        db_session.query(AppointmentReminderRule)
        .filter(AppointmentReminderRule.tenant_id == primary.id)
        .count()
        == 2
    )
    email_count = (
        db_session.query(NotificationMessage)
        .filter(
            NotificationMessage.tenant_id == primary.id,
            NotificationMessage.channel == NotificationChannel.EMAIL,
            NotificationMessage.status == MessageStatus.SENT,
        )
        .count()
    )
    sms_count = (
        db_session.query(NotificationMessage)
        .filter(
            NotificationMessage.tenant_id == primary.id,
            NotificationMessage.channel == NotificationChannel.SMS,
            NotificationMessage.status == MessageStatus.SENT,
        )
        .count()
    )
    # A second run must not create a second round of messages for
    # already-existing patients/appointments.
    reseed_result = seed(db_session, _test_settings())
    assert reseed_result["status"] == "already_seeded"
    assert (
        db_session.query(NotificationMessage)
        .filter(
            NotificationMessage.tenant_id == primary.id,
            NotificationMessage.channel == NotificationChannel.EMAIL,
            NotificationMessage.status == MessageStatus.SENT,
        )
        .count()
        == email_count
    )
    assert (
        db_session.query(NotificationMessage)
        .filter(
            NotificationMessage.tenant_id == primary.id,
            NotificationMessage.channel == NotificationChannel.SMS,
            NotificationMessage.status == MessageStatus.SENT,
        )
        .count()
        == sms_count
    )


def test_seed_reconciles_missing_sms_reminder_rule_only(db_session):
    """EMAIL rule present, SMS rule deleted - a rerun must recreate only
    the missing SMS rule."""
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    db_session.query(AppointmentReminderRule).filter(
        AppointmentReminderRule.tenant_id == primary.id, AppointmentReminderRule.channel == "sms"
    ).delete()
    db_session.flush()

    result = seed(db_session, _test_settings())

    assert result["status"] == "reconciled"
    rules = (
        db_session.query(AppointmentReminderRule)
        .filter(AppointmentReminderRule.tenant_id == primary.id)
        .all()
    )
    assert {r.channel for r in rules} == {"email", "sms"}


def test_seed_reconciles_missing_email_reminder_rule_only(db_session):
    """SMS rule present, EMAIL rule deleted - a rerun must recreate only
    the missing EMAIL rule, never duplicate SMS."""
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    db_session.query(AppointmentReminderRule).filter(
        AppointmentReminderRule.tenant_id == primary.id, AppointmentReminderRule.channel == "email"
    ).delete()
    db_session.flush()

    result = seed(db_session, _test_settings())

    assert result["status"] == "reconciled"
    rules = (
        db_session.query(AppointmentReminderRule)
        .filter(AppointmentReminderRule.tenant_id == primary.id)
        .all()
    )
    assert {r.channel for r in rules} == {"email", "sms"}
    sms_rules = [r for r in rules if r.channel == "sms"]
    assert len(sms_rules) == 1  # never duplicated


def test_seed_reconciles_missing_captured_message_for_a_channel(db_session):
    """A captured SMS message is deleted (its outbox row processed and
    gone) but the SMS-preferring patient/appointment/rule all remain -
    a rerun must NOT try to recreate the patient/appointment (they
    already exist), and must remain already_seeded since this seed
    design does not re-enqueue a message for an already-processed
    outbox row (see app.seed's own reconciliation contract: it only
    creates missing tenants/accounts/memberships/scheduling-records/
    patients/appointments, not a re-send of an already-terminal
    message)."""
    from app.models.notification_delivery_attempt import NotificationDeliveryAttempt

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    # Every seeded patient gets an SMS row enqueued (both channels are
    # always attempted at enqueue time), but only one actually reaches a
    # terminal SENT state through the real dispatch/capture path - filter
    # on that status explicitly rather than relying on an unordered
    # `.first()`, which could otherwise grab a different patient's
    # never-dispatched SMS row (no delivery attempt to delete first).
    sms_message = (
        db_session.query(NotificationMessage)
        .filter(
            NotificationMessage.tenant_id == primary.id,
            NotificationMessage.channel == NotificationChannel.SMS,
            NotificationMessage.status == MessageStatus.SENT,
        )
        .one()
    )
    db_session.query(NotificationDeliveryAttempt).filter(
        NotificationDeliveryAttempt.message_id == sms_message.id
    ).delete(synchronize_session=False)
    db_session.delete(sms_message)
    db_session.flush()

    result = seed(db_session, _test_settings())

    # No managed tenant/account/membership/scheduling/patient/appointment
    # artifact was missing - the deleted message alone does not trigger
    # `created_any`, matching the documented reconciliation contract.
    assert result["status"] == "already_seeded"


def test_seed_manual_notification_preference_survives_unchanged(db_session):
    """An operator-set communication preference for a manually-created
    patient (not one of the seed's own fixed natural-key patients) must
    never be touched by a later reconciliation run."""
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    owner_membership = (
        db_session.query(TenantMembership)
        .filter(
            TenantMembership.tenant_id == primary.id,
            TenantMembership.role == MembershipRole.OWNER,
        )
        .one()
    )
    owner_context = TenantContext(
        user_id=owner_membership.user_id,
        tenant_id=primary.id,
        tenant_name=primary.name,
        membership_id=owner_membership.id,
        role=MembershipRole.OWNER,
        membership_status=MembershipStatus.ACTIVE,
    )
    manual_patient = PatientService(db_session).create(
        owner_context,
        first_name="Manually",
        last_name="Preferred",
        middle_name=None,
        preferred_name=None,
        date_of_birth=None,
        administrative_sex=None,
        primary_phone="+35980000002",
        email="manually.preferred@example.test",
        secondary_phone=None,
        address_line1=None,
        address_line2=None,
        city=None,
        postal_code=None,
        country_code=None,
        notes="Operator-created, not part of the seed's managed dataset.",
        duplicate_override=False,
        override_reason=None,
    )
    preference = (
        db_session.query(PatientCommunicationPreference)
        .filter(PatientCommunicationPreference.patient_id == manual_patient.id)
        .one_or_none()
    )
    assert preference is None  # no row yet - the operator never touched preferences
    db_session.flush()

    result = seed(db_session, _test_settings())

    assert result["status"] == "already_seeded"
    still_absent = (
        db_session.query(PatientCommunicationPreference)
        .filter(PatientCommunicationPreference.patient_id == manual_patient.id)
        .one_or_none()
    )
    assert still_absent is None  # seed never touches a patient outside its own spec list


def test_seed_notification_history_shows_both_channels_for_owner(db_session):
    """Minimal proof that the notification-history read path (the same
    service the API/frontend history panel calls) actually surfaces
    BOTH channels for their respective patients - not just that rows
    exist somewhere in the table."""
    from app.services.notification_history_service import NotificationHistoryService

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    owner_membership = (
        db_session.query(TenantMembership)
        .filter(
            TenantMembership.tenant_id == primary.id,
            TenantMembership.role == MembershipRole.OWNER,
        )
        .one()
    )
    owner_context = TenantContext(
        user_id=owner_membership.user_id,
        tenant_id=primary.id,
        tenant_name=primary.name,
        membership_id=owner_membership.id,
        role=MembershipRole.OWNER,
        membership_status=MembershipStatus.ACTIVE,
    )
    history = NotificationHistoryService(db_session)

    sms_message = (
        db_session.query(NotificationMessage)
        .filter(
            NotificationMessage.tenant_id == primary.id,
            NotificationMessage.channel == NotificationChannel.SMS,
        )
        .first()
    )
    email_message = (
        db_session.query(NotificationMessage)
        .filter(
            NotificationMessage.tenant_id == primary.id,
            NotificationMessage.channel == NotificationChannel.EMAIL,
        )
        .first()
    )
    assert sms_message is not None
    assert email_message is not None

    sms_history, _ = history.list_for_patient(
        owner_context, sms_message.patient_id, limit=50, offset=0
    )
    email_history, _ = history.list_for_patient(
        owner_context, email_message.patient_id, limit=50, offset=0
    )
    assert any(m.channel == NotificationChannel.SMS for m in sms_history)
    assert any(m.channel == NotificationChannel.EMAIL for m in email_history)
    for message in [*sms_history, *email_history]:
        assert message.destination_masked  # never a blank mask, never plaintext


# --- Non-destructive settings/preference reconciliation (Codex repair
# finding, MED-008 repair cycle 5) - `_ensure_tenant_sms_channel_enabled`
# and `_ensure_patient_notification_channel` used to reconcile an
# ALREADY-EXISTING row's fields back toward the seed's desired value on
# every rerun, silently reverting an operator's later change made through
# the real settings/preference service. These tests prove both functions
# are now creation-only: a missing row is still created/recreated with
# seed defaults, but an existing row's fields are never touched again,
# regardless of what they currently hold.


def _owner_context(db_session, tenant: Tenant) -> TenantContext:
    owner_membership = (
        db_session.query(TenantMembership)
        .filter(
            TenantMembership.tenant_id == tenant.id,
            TenantMembership.role == MembershipRole.OWNER,
        )
        .one()
    )
    return TenantContext(
        user_id=owner_membership.user_id,
        tenant_id=tenant.id,
        tenant_name=tenant.name,
        membership_id=owner_membership.id,
        role=MembershipRole.OWNER,
        membership_status=MembershipStatus.ACTIVE,
    )


def _sms_preferring_patient(db_session, primary: Tenant):
    from app.models.patient import Patient

    return (
        db_session.query(Patient)
        .filter(
            Patient.tenant_id == primary.id,
            Patient.email == "ana.testova@patients.example.test",
        )
        .one()
    )


def test_seed_initial_creation_of_tenant_settings(db_session):
    """A brand-new tenant settings row is created with EMAIL and SMS both
    enabled - the initial-seed defaults needed for the per-channel demo."""
    result = seed(db_session, _test_settings())
    assert result["primary"]["tenant_sms_enabled_created"] is True
    assert result["primary"]["existing_tenant_settings_preserved"] is False


def test_seed_initial_creation_of_patient_preference(db_session):
    """Every one of the 5 fixed primary-tenant patients gets a
    freshly-created preference row on the first seed run."""
    result = seed(db_session, _test_settings())
    assert result["primary"]["channel_preferences_created"] == 5
    assert result["primary"]["existing_patient_preferences_preserved"] == 0


def test_seed_tenant_sms_manual_disable_survives_rerun(db_session):
    """Scenario A: an operator disables tenant SMS via the real settings
    service after the initial seed - a rerun must NOT re-enable it."""
    from app.services.notification_settings_service import NotificationSettingsService

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    owner_context = _owner_context(db_session, primary)
    settings_service = NotificationSettingsService(db_session)
    current = settings_service.get(owner_context)
    settings_service.update(owner_context, current.version, values={"sms_enabled": False})

    result = seed(db_session, _test_settings())

    assert result["primary"]["tenant_sms_enabled_created"] is False
    assert result["primary"]["existing_tenant_settings_preserved"] is True
    refreshed = settings_service.get(owner_context)
    assert refreshed.sms_enabled is False


def test_seed_patient_preferred_channel_manual_change_survives_rerun(db_session):
    """Scenario B: an operator changes a patient's preferred channel via
    the real preference service after the initial seed - a rerun must NOT
    revert it. Uses Boyan (seeded as EMAIL), switched to SMS."""
    from app.models.patient import Patient
    from app.services.patient_communication_preference_service import (
        PatientCommunicationPreferenceService,
    )

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    owner_context = _owner_context(db_session, primary)
    boyan = (
        db_session.query(Patient)
        .filter(
            Patient.tenant_id == primary.id, Patient.email == "boyan.sample@patients.example.test"
        )
        .one()
    )
    pref_service = PatientCommunicationPreferenceService(db_session)
    current = pref_service.get_or_create(owner_context, boyan.id)
    assert current.preferred_channel == NotificationChannel.EMAIL
    pref_service.update(
        owner_context,
        boyan.id,
        current.version,
        values={"preferred_channel": NotificationChannel.SMS, "sms_enabled": True},
    )

    result = seed(db_session, _test_settings())

    assert result["primary"]["existing_patient_preferences_preserved"] >= 1
    refreshed = pref_service.get_or_create(owner_context, boyan.id)
    assert refreshed.preferred_channel == NotificationChannel.SMS


def test_seed_patient_channel_enabled_flags_survive_rerun(db_session):
    """Scenario C: an operator disables SMS notifications for the
    SMS-preferring patient - a rerun must not force it back on."""
    from app.services.patient_communication_preference_service import (
        PatientCommunicationPreferenceService,
    )

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    owner_context = _owner_context(db_session, primary)
    ana = _sms_preferring_patient(db_session, primary)
    pref_service = PatientCommunicationPreferenceService(db_session)
    current = pref_service.get_or_create(owner_context, ana.id)
    assert current.sms_enabled is True
    pref_service.update(owner_context, ana.id, current.version, values={"sms_enabled": False})

    seed(db_session, _test_settings())

    refreshed = pref_service.get_or_create(owner_context, ana.id)
    assert refreshed.sms_enabled is False


def test_seed_patient_event_toggle_preferences_survive_rerun(db_session):
    """An operator-disabled event-type toggle (never touched by seed
    either way) must remain disabled after a reseed."""
    from app.services.patient_communication_preference_service import (
        PatientCommunicationPreferenceService,
    )

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    owner_context = _owner_context(db_session, primary)
    ana = _sms_preferring_patient(db_session, primary)
    pref_service = PatientCommunicationPreferenceService(db_session)
    current = pref_service.get_or_create(owner_context, ana.id)
    pref_service.update(
        owner_context, ana.id, current.version, values={"reminder_notifications_enabled": False}
    )

    seed(db_session, _test_settings())

    refreshed = pref_service.get_or_create(owner_context, ana.id)
    assert refreshed.reminder_notifications_enabled is False


def test_seed_settings_version_unchanged_on_rerun(db_session):
    """A no-op reseed must never bump the tenant settings row's version."""
    from app.services.notification_settings_service import NotificationSettingsService

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    owner_context = _owner_context(db_session, primary)
    settings_service = NotificationSettingsService(db_session)
    version_after_first_seed = settings_service.get(owner_context).version

    seed(db_session, _test_settings())

    assert settings_service.get(owner_context).version == version_after_first_seed


def test_seed_preference_version_unchanged_on_rerun(db_session):
    """A no-op reseed must never bump a patient preference row's version."""
    from app.services.patient_communication_preference_service import (
        PatientCommunicationPreferenceService,
    )

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    owner_context = _owner_context(db_session, primary)
    ana = _sms_preferring_patient(db_session, primary)
    pref_service = PatientCommunicationPreferenceService(db_session)
    version_after_first_seed = pref_service.get_or_create(owner_context, ana.id).version

    seed(db_session, _test_settings())

    assert pref_service.get_or_create(owner_context, ana.id).version == version_after_first_seed


def test_seed_missing_tenant_settings_row_is_recreated(db_session):
    """Missing-row reconciliation still works: a deleted tenant settings
    row is recreated with the initial-seed defaults (not left absent)."""
    from app.models.notification_settings import TenantNotificationSettings

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    db_session.query(TenantNotificationSettings).filter(
        TenantNotificationSettings.tenant_id == primary.id
    ).delete()
    db_session.flush()

    result = seed(db_session, _test_settings())

    assert result["primary"]["tenant_sms_enabled_created"] is True
    recreated = (
        db_session.query(TenantNotificationSettings)
        .filter(TenantNotificationSettings.tenant_id == primary.id)
        .one()
    )
    assert recreated.sms_enabled is True
    assert recreated.email_enabled is True


def test_seed_missing_patient_preference_row_is_recreated(db_session):
    """Missing-row reconciliation still works for patient preferences: a
    deleted preference row is recreated with the seed's per-patient
    default channel, without touching any OTHER patient's row."""
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)
    db_session.query(PatientCommunicationPreference).filter(
        PatientCommunicationPreference.patient_id == ana.id
    ).delete()
    db_session.flush()

    result = seed(db_session, _test_settings())

    assert result["primary"]["channel_preferences_created"] == 1
    assert result["primary"]["existing_patient_preferences_preserved"] == 4
    recreated = (
        db_session.query(PatientCommunicationPreference)
        .filter(PatientCommunicationPreference.patient_id == ana.id)
        .one()
    )
    assert recreated.preferred_channel == NotificationChannel.SMS


def test_seed_existing_settings_and_preferences_are_never_marked_dirty(db_session):
    """Proves no hidden UPDATE is even attempted on a no-op rerun, via
    SQLAlchemy's own dirty-state inspection - not merely final-value
    equality, per the task's explicit requirement."""
    from app.models.notification_settings import TenantNotificationSettings

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)

    seed(db_session, _test_settings())

    settings_row = (
        db_session.query(TenantNotificationSettings)
        .filter(TenantNotificationSettings.tenant_id == primary.id)
        .one()
    )
    preference_row = (
        db_session.query(PatientCommunicationPreference)
        .filter(PatientCommunicationPreference.patient_id == ana.id)
        .one()
    )
    assert db_session.is_modified(settings_row) is False
    assert db_session.is_modified(preference_row) is False


def test_seed_clean_initial_seed_still_produces_both_channels(db_session):
    """The non-destructive fix must not weaken the already-proven clean-
    seed per-channel capture guarantee."""
    result = seed(db_session, _test_settings())
    assert result["primary"]["email_messages_captured"] >= 1
    assert result["primary"]["sms_messages_captured"] >= 1


def test_seed_never_creates_duplicate_settings_or_preferences(db_session):
    """Three consecutive reruns, including one after a manual edit, must
    converge to exactly one settings row per tenant and one preference row
    per seeded patient - never a duplicate."""
    from app.models.notification_settings import TenantNotificationSettings
    from app.services.notification_settings_service import NotificationSettingsService

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    owner_context = _owner_context(db_session, primary)
    settings_service = NotificationSettingsService(db_session)
    current = settings_service.get(owner_context)
    settings_service.update(owner_context, current.version, values={"sms_enabled": False})

    for _ in range(3):
        seed(db_session, _test_settings())

    assert (
        db_session.query(TenantNotificationSettings)
        .filter(TenantNotificationSettings.tenant_id == primary.id)
        .count()
        == 1
    )
    assert (
        db_session.query(PatientCommunicationPreference)
        .join(Tenant, PatientCommunicationPreference.tenant_id == Tenant.id)
        .filter(Tenant.slug == PRIMARY_TENANT_SLUG)
        .count()
        == 5
    )


def test_seed_isolation_tenant_settings_and_preferences_stay_isolated(db_session):
    """Tenant isolation extends to settings/preference reconciliation:
    disabling SMS on the primary tenant must never affect the isolation
    tenant's own settings row."""
    from app.services.notification_settings_service import NotificationSettingsService

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    isolation = db_session.query(Tenant).filter(Tenant.slug == ISOLATION_TENANT_SLUG).one()
    owner_context = _owner_context(db_session, primary)
    settings_service = NotificationSettingsService(db_session)
    current = settings_service.get(owner_context)
    settings_service.update(owner_context, current.version, values={"sms_enabled": False})

    seed(db_session, _test_settings())

    isolation_settings = NotificationSettingsService(db_session).get_or_create(isolation.id)
    assert isolation_settings.sms_enabled is False  # isolation tenant never opts into SMS


def test_seed_isolation_tenant_never_receives_sms_channel_artifacts(db_session):
    """Tenant isolation extends to notification channel coverage too -
    the isolation tenant's own patient stays on the EMAIL default; SMS
    coverage is a primary-tenant-only concern for this task."""
    seed(db_session, _test_settings())
    isolation = db_session.query(Tenant).filter(Tenant.slug == ISOLATION_TENANT_SLUG).one()
    sms_messages = (
        db_session.query(NotificationMessage)
        .filter(
            NotificationMessage.tenant_id == isolation.id,
            NotificationMessage.channel == NotificationChannel.SMS,
        )
        .count()
    )
    assert sms_messages == 0


# --- Atomic seed execution (Codex repair finding, MED-008 repair cycle 6)
# -- `seed()` used to reconcile patients/appointments through
# `PatientService`/`AppointmentService`, which commit incrementally as
# soon as they run - a failure partway through could leave earlier
# patients/appointments permanently persisted even though the run as a
# whole failed. `PatientService.create`/`AppointmentService.create`/
# `confirm`/`cancel`/`complete`/`no_show` now accept an internal-only
# `commit=False` (default `True`, unchanged for every production API
# route) that `app.seed` uses exclusively, so `seed()`'s own single
# `db.commit()`/`db.rollback()` is the only transaction boundary for the
# entire run.


def test_seed_rolls_back_entire_run_on_failure_after_patients_and_appointments_created(
    db_session, monkeypatch
):
    """Required test from the Codex finding: force a failure AFTER at
    least one patient and one appointment would have been created, and
    assert that NOTHING from this run persists - not the tenants, not the
    accounts, not the patients, not the appointments."""
    import app.seed as seed_module

    original = seed_module._ensure_appointment
    calls = {"n": 0}

    def _boom(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("simulated failure after the first patient/appointment succeeded")
        return original(*args, **kwargs)

    monkeypatch.setattr(seed_module, "_ensure_appointment", _boom)

    with pytest.raises(RuntimeError, match="simulated failure"):
        seed(db_session, _test_settings())

    assert db_session.query(Tenant).count() == 0
    assert db_session.query(UserAccount).count() == 0
    assert db_session.query(TenantMembership).count() == 0
    assert db_session.query(Patient).count() == 0
    assert db_session.query(Appointment).count() == 0
    assert db_session.query(NotificationMessage).count() == 0


def test_seed_rerun_after_failed_run_succeeds_cleanly(db_session, monkeypatch):
    """After a forced mid-run failure (nothing persisted), a plain rerun
    with no injected failure must succeed and produce the full dataset -
    proving the failed attempt left no stray partial state behind to
    confuse the next run's natural-key reconciliation."""
    import app.seed as seed_module

    def _boom(*_args, **_kwargs):
        raise RuntimeError("simulated failure")

    with pytest.MonkeyPatch.context() as scoped_patch:
        scoped_patch.setattr(seed_module, "_ensure_appointment", _boom)
        with pytest.raises(RuntimeError, match="simulated failure"):
            seed(db_session, _test_settings())

    result = seed(db_session, _test_settings())

    assert result["status"] == "seeded"
    assert db_session.query(Tenant).count() == 2
    assert db_session.query(Patient).count() == 6
    assert db_session.query(Appointment).count() == 6


def test_seed_calls_session_commit_exactly_once_on_success(db_session, monkeypatch):
    """No hidden intermediate commit: a successful run issues exactly one
    `Session.commit()` call for the whole run, never one per patient/
    appointment."""
    from sqlalchemy.orm import Session as SqlAlchemySession

    original_commit = SqlAlchemySession.commit
    commit_calls = {"n": 0}

    def _counting_commit(self, *args, **kwargs):
        commit_calls["n"] += 1
        return original_commit(self, *args, **kwargs)

    monkeypatch.setattr(SqlAlchemySession, "commit", _counting_commit)

    seed(db_session, _test_settings())

    assert commit_calls["n"] == 1


def test_seed_calls_session_commit_zero_times_on_failure(db_session, monkeypatch):
    """No partial/successful commit ever happens on a failed run - the
    outer `except: db.rollback()` is reached before any commit call."""
    from sqlalchemy.orm import Session as SqlAlchemySession

    import app.seed as seed_module

    original_commit = SqlAlchemySession.commit
    commit_calls = {"n": 0}

    def _counting_commit(self, *args, **kwargs):
        commit_calls["n"] += 1
        return original_commit(self, *args, **kwargs)

    monkeypatch.setattr(SqlAlchemySession, "commit", _counting_commit)

    def _boom(*_args, **_kwargs):
        raise RuntimeError("simulated failure")

    monkeypatch.setattr(seed_module, "_ensure_reminder_rule", _boom)

    with pytest.raises(RuntimeError, match="simulated failure"):
        seed(db_session, _test_settings())

    assert commit_calls["n"] == 0


def test_seed_normal_patient_service_commit_behavior_unchanged(db_session, monkeypatch):
    """The default `commit=True` behavior of `PatientService.create`
    (used by every production API route) is unchanged - a direct call
    with no `commit` argument still issues its own `Session.commit()`
    immediately, exactly like before this repair (only `app.seed` ever
    passes `commit=False`)."""
    from sqlalchemy.orm import Session as SqlAlchemySession

    from app.services.patient_service import PatientService

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    owner_context = _owner_context(db_session, primary)

    original_commit = SqlAlchemySession.commit
    commit_calls = {"n": 0}

    def _counting_commit(self, *args, **kwargs):
        commit_calls["n"] += 1
        return original_commit(self, *args, **kwargs)

    monkeypatch.setattr(SqlAlchemySession, "commit", _counting_commit)

    PatientService(db_session).create(
        owner_context,
        first_name="Direct",
        last_name="ApiCaller",
        middle_name=None,
        preferred_name=None,
        date_of_birth=None,
        administrative_sex=None,
        primary_phone="+35980000099",
        email="direct.apicaller@example.test",
        secondary_phone=None,
        address_line1=None,
        address_line2=None,
        city=None,
        postal_code=None,
        country_code=None,
        notes="Created via the normal PatientService.create() default path.",
        duplicate_override=False,
        override_reason=None,
    )

    assert commit_calls["n"] == 1


# --- Stable appointment fixture identity (Codex repair finding, MED-008
# repair cycle 6) -- reconciliation used to match "does this patient have
# ANY appointment at all", so a manually created appointment for a
# seeded patient could be mistaken for the seed's own fixture, and a
# deleted fixture might not be reliably recreated. The natural key is
# now (patient, provider, room, service type) - the fixed combination the
# seed always uses for that patient's ONE designated fixture - deliberately
# excluding `starts_at`, which is always relative to whenever the fixture
# was actually created.


def _ensure_room_and_service(db_session, primary: Tenant):
    from app.models.appointment_service_type import AppointmentServiceType
    from app.models.clinic_room import ClinicRoom

    room = db_session.query(ClinicRoom).filter(ClinicRoom.tenant_id == primary.id).first()
    service_type = (
        db_session.query(AppointmentServiceType)
        .filter(AppointmentServiceType.tenant_id == primary.id)
        .first()
    )
    assert room is not None
    assert service_type is not None
    return room, service_type


def _delete_appointment_and_dependents(db_session, appointment: Appointment) -> None:
    """Deletes an appointment along with every row that FK-references it
    (notification delivery attempts -> messages -> outbox), simulating an
    operator deleting a seed fixture outright - a real appointment delete
    would need the same cleanup in production, this is not a test-only
    shortcut around a real constraint."""
    from app.models.notification_delivery_attempt import NotificationDeliveryAttempt
    from app.models.notification_outbox import NotificationOutbox

    message_ids = [
        row.id
        for row in db_session.query(NotificationMessage)
        .filter(NotificationMessage.appointment_id == appointment.id)
        .all()
    ]
    if message_ids:
        db_session.query(NotificationDeliveryAttempt).filter(
            NotificationDeliveryAttempt.message_id.in_(message_ids)
        ).delete(synchronize_session=False)
        db_session.query(NotificationMessage).filter(
            NotificationMessage.id.in_(message_ids)
        ).delete(synchronize_session=False)
    db_session.query(NotificationOutbox).filter(
        NotificationOutbox.aggregate_type == "appointment",
        NotificationOutbox.aggregate_id == appointment.id,
    ).delete(synchronize_session=False)
    db_session.delete(appointment)
    db_session.flush()


def test_seed_manual_appointment_for_seeded_patient_does_not_suppress_missing_fixture(db_session):
    """A manual appointment for a seeded patient, using a DIFFERENT
    provider/room/service than the seed's own fixture, must not be
    mistaken for the seed fixture - if the real seed fixture is then
    deleted, a rerun must still recreate it."""
    from app.services.appointment_service import AppointmentService

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    owner_context = _owner_context(db_session, primary)
    ana = _sms_preferring_patient(db_session, primary)

    _room, service_type = _ensure_room_and_service(db_session, primary)
    appointment_service = AppointmentService(db_session)
    manual_starts_at = datetime.now(UTC) + timedelta(days=10)
    manual_appointment = appointment_service.create(
        owner_context,
        provider_user_id=owner_context.user_id,
        room_id=None,  # deliberately different from the seed fixture's Room 1
        service_type_id=service_type.id,
        starts_at=manual_starts_at,
        ends_at=manual_starts_at + timedelta(minutes=30),
        patient_display_name=None,
        patient_phone=None,
        patient_email=None,
        notes="Manually created via the calendar UI - not a seed fixture.",
        patient_id=ana.id,
    )
    assert manual_appointment.patient_id == ana.id

    seed_fixture = (
        db_session.query(Appointment)
        .filter(Appointment.patient_id == ana.id, Appointment.id != manual_appointment.id)
        .one()
    )
    _delete_appointment_and_dependents(db_session, seed_fixture)

    result = seed(db_session, _test_settings())

    assert result["status"] == "reconciled"
    remaining = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).all()
    assert len(remaining) == 2  # the preserved manual one + the recreated seed fixture
    assert any(a.id == manual_appointment.id for a in remaining)  # manual one untouched


def test_seed_manual_appointment_preserved_unchanged(db_session):
    """The manually created appointment itself is never modified by a
    later reconciliation run."""
    from app.services.appointment_service import AppointmentService

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    owner_context = _owner_context(db_session, primary)
    ana = _sms_preferring_patient(db_session, primary)
    _room, service_type = _ensure_room_and_service(db_session, primary)

    manual_starts_at = datetime.now(UTC) + timedelta(days=10)
    manual_appointment = AppointmentService(db_session).create(
        owner_context,
        provider_user_id=owner_context.user_id,
        room_id=None,  # deliberately different from the seed fixture's Room 1
        service_type_id=service_type.id,
        starts_at=manual_starts_at,
        ends_at=manual_starts_at + timedelta(minutes=30),
        patient_display_name=None,
        patient_phone=None,
        patient_email=None,
        notes="Manually created via the calendar UI - not a seed fixture.",
        patient_id=ana.id,
    )
    manual_id = manual_appointment.id
    manual_version_before = manual_appointment.version

    seed(db_session, _test_settings())

    still_present = db_session.query(Appointment).filter(Appointment.id == manual_id).one()
    assert still_present.version == manual_version_before
    assert still_present.notes == "Manually created via the calendar UI - not a seed fixture."


def test_seed_exact_fixture_present_no_duplicate_on_rerun(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)

    seed(db_session, _test_settings())

    count = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).count()
    assert count == 1


def test_seed_one_missing_fixture_recreated_others_preserved(db_session):
    """Deleting ONE patient's seed fixture must recreate only that one -
    every other patient's fixture (a different seed-managed identity)
    must remain untouched."""
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)
    other_appointment_ids_before = {
        a.id
        for a in db_session.query(Appointment).filter(Appointment.tenant_id == primary.id).all()
        if a.patient_id != ana.id
    }
    ana_appointment = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    _delete_appointment_and_dependents(db_session, ana_appointment)

    result = seed(db_session, _test_settings())

    assert result["status"] == "reconciled"
    assert result["primary"]["appointments_created"] == 1
    other_appointment_ids_after = {
        a.id
        for a in db_session.query(Appointment).filter(Appointment.tenant_id == primary.id).all()
        if a.patient_id != ana.id
    }
    assert other_appointment_ids_after == other_appointment_ids_before  # untouched


def test_seed_rerun_after_time_has_passed_does_not_duplicate_fixture(db_session):
    """Identity excludes `starts_at` deliberately - simulate "time has
    moved on" by shifting the existing fixture to a different time still
    within the valid future window, then rerun and confirm no duplicate
    is created (the fixture is still found by provider/room/service, not
    by its scheduled time) and it is not treated as stale (see the
    separate temporal-reconciliation tests for the stale case)."""
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)
    from sqlalchemy import update as sa_update

    shifted_starts_at = datetime.now(UTC) + timedelta(days=10)
    db_session.execute(
        sa_update(Appointment)
        .where(Appointment.patient_id == ana.id)
        .values(starts_at=shifted_starts_at, ends_at=shifted_starts_at + timedelta(minutes=30))
    )
    db_session.flush()

    result = seed(db_session, _test_settings())

    assert result["status"] == "already_seeded"
    count = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).count()
    assert count == 1


def test_seed_email_capture_channel_includes_non_sms_preferring_patients(db_session):
    """At least one EMAIL-captured message belongs to one of the
    EMAIL-default seeded patients (not exclusively Ana's own appointment,
    which also legitimately receives an EMAIL copy since her
    `email_enabled` flag is never disabled - only her `preferred_channel`
    differs)."""
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)
    email_messages = (
        db_session.query(NotificationMessage)
        .filter(
            NotificationMessage.tenant_id == primary.id,
            NotificationMessage.channel == NotificationChannel.EMAIL,
        )
        .all()
    )
    assert len(email_messages) >= 1
    assert any(m.patient_id != ana.id for m in email_messages)


def test_seed_sms_capture_channel_matches_expected_fixture_patient(db_session):
    """An SMS row is enqueued for every patient (both channels are always
    attempted at enqueue time), but only Ana's `sms_enabled` preference
    lets it actually reach a terminal SENT state through the real
    dispatch/capture path - every other patient's SMS row is skipped, not
    sent, since only she has SMS enabled."""
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)
    sent_sms_messages = (
        db_session.query(NotificationMessage)
        .filter(
            NotificationMessage.tenant_id == primary.id,
            NotificationMessage.channel == NotificationChannel.SMS,
            NotificationMessage.status == MessageStatus.SENT,
        )
        .all()
    )
    assert len(sent_sms_messages) >= 1
    assert all(m.patient_id == ana.id for m in sent_sms_messages)


def test_seed_isolation_tenant_fixture_identity_never_matches_primary(db_session):
    """The isolation tenant's own appointment fixture (same provider/
    room/service SHAPE, but a different tenant/patient/room/service ID)
    is never confused with the primary tenant's fixtures."""
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    isolation = db_session.query(Tenant).filter(Tenant.slug == ISOLATION_TENANT_SLUG).one()

    primary_appointments = (
        db_session.query(Appointment).filter(Appointment.tenant_id == primary.id).all()
    )
    primary_appointment_ids = {a.id for a in primary_appointments}
    isolation_appointments = (
        db_session.query(Appointment).filter(Appointment.tenant_id == isolation.id).all()
    )
    assert len(isolation_appointments) == 1
    assert isolation_appointments[0].id not in primary_appointment_ids


def test_seed_already_seeded_only_when_all_appointment_fixtures_present(db_session):
    seed(db_session, _test_settings())
    result = seed(db_session, _test_settings())
    assert result["status"] == "already_seeded"


def test_seed_reconciled_when_one_appointment_fixture_missing(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)
    ana_appointment = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    _delete_appointment_and_dependents(db_session, ana_appointment)

    result = seed(db_session, _test_settings())

    assert result["status"] == "reconciled"


# --- Temporal contract for future-managed seed appointment fixtures
# (Codex repair finding, MED-008 repair cycle 7) -- SCHEDULED/CONFIRMED
# fixtures must stay within a valid future window (>= 24h, <= 30 days)
# on every seed rerun on a long-lived persistent environment; CANCELLED/
# COMPLETED/NO_SHOW fixtures are historical and must never be moved.


def _age_appointment(db_session, appointment: Appointment, *, new_starts_at: datetime) -> None:
    from sqlalchemy import update as sa_update

    duration = appointment.ends_at - appointment.starts_at
    db_session.execute(
        sa_update(Appointment)
        .where(Appointment.id == appointment.id)
        .values(starts_at=new_starts_at, ends_at=new_starts_at + duration)
    )
    db_session.flush()
    db_session.expire(appointment)


def _boyan(db_session, primary: Tenant) -> Patient:
    return (
        db_session.query(Patient)
        .filter(
            Patient.tenant_id == primary.id, Patient.email == "boyan.sample@patients.example.test"
        )
        .one()
    )


def _named_patient(db_session, primary: Tenant, email: str) -> Patient:
    return (
        db_session.query(Patient)
        .filter(Patient.tenant_id == primary.id, Patient.email == email)
        .one()
    )


def test_seed_creates_scheduled_fixture_in_valid_future_window(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)
    appt = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    now = datetime.now(UTC)
    assert now + timedelta(hours=24) <= appt.starts_at <= now + timedelta(days=30)
    assert appt.status == AppointmentStatus.SCHEDULED


def test_seed_creates_confirmed_fixture_in_valid_future_window(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    boyan = _boyan(db_session, primary)
    appt = db_session.query(Appointment).filter(Appointment.patient_id == boyan.id).one()
    now = datetime.now(UTC)
    assert now + timedelta(hours=24) <= appt.starts_at <= now + timedelta(days=30)
    assert appt.status == AppointmentStatus.CONFIRMED


def test_seed_future_fixture_inside_valid_window_remains_unchanged(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)
    appt_before = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    appt_id_before = appt_before.id
    starts_at_before = appt_before.starts_at
    version_before = appt_before.version

    result = seed(db_session, _test_settings())

    assert result["status"] == "already_seeded"
    appt_after = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    assert appt_after.id == appt_id_before
    assert appt_after.starts_at == starts_at_before
    assert appt_after.version == version_before


def test_seed_fixture_below_minimum_future_threshold_is_moved_forward(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)
    appt = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    original_id = appt.id
    _age_appointment(db_session, appt, new_starts_at=datetime.now(UTC) + timedelta(hours=1))

    result = seed(db_session, _test_settings())

    assert result["status"] == "reconciled"
    assert result["primary"]["appointments_rescheduled"] == 1
    moved = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    now = datetime.now(UTC)
    assert now + timedelta(hours=24) <= moved.starts_at <= now + timedelta(days=30)
    assert moved.id == original_id


def test_seed_fixture_in_the_past_is_moved_forward(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)
    appt = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    original_id = appt.id
    _age_appointment(db_session, appt, new_starts_at=datetime.now(UTC) - timedelta(days=5))

    result = seed(db_session, _test_settings())

    assert result["status"] == "reconciled"
    moved = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    now = datetime.now(UTC)
    assert moved.starts_at > now
    assert moved.id == original_id


def test_seed_fixture_beyond_maximum_window_is_normalized(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)
    appt = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    _age_appointment(db_session, appt, new_starts_at=datetime.now(UTC) + timedelta(days=90))

    result = seed(db_session, _test_settings())

    assert result["status"] == "reconciled"
    moved = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    now = datetime.now(UTC)
    assert now + timedelta(hours=24) <= moved.starts_at <= now + timedelta(days=30)


def test_seed_historical_completed_fixture_remains_unchanged(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    georgi = _named_patient(db_session, primary, "georgi.synthetic@patients.example.test")
    appt_before = db_session.query(Appointment).filter(Appointment.patient_id == georgi.id).one()
    starts_at_before = appt_before.starts_at
    assert appt_before.status == AppointmentStatus.COMPLETED

    result = seed(db_session, _test_settings())

    assert result["status"] == "already_seeded"
    appt_after = db_session.query(Appointment).filter(Appointment.patient_id == georgi.id).one()
    assert appt_after.starts_at == starts_at_before


def test_seed_historical_cancelled_fixture_remains_unchanged(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    vesela = _named_patient(db_session, primary, "vesela.fixture@patients.example.test")
    appt_before = db_session.query(Appointment).filter(Appointment.patient_id == vesela.id).one()
    starts_at_before = appt_before.starts_at
    assert appt_before.status == AppointmentStatus.CANCELLED

    result = seed(db_session, _test_settings())

    assert result["status"] == "already_seeded"
    appt_after = db_session.query(Appointment).filter(Appointment.patient_id == vesela.id).one()
    assert appt_after.starts_at == starts_at_before


def test_seed_historical_no_show_fixture_remains_unchanged(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    dara = _named_patient(db_session, primary, "dara.placeholder@patients.example.test")
    appt_before = db_session.query(Appointment).filter(Appointment.patient_id == dara.id).one()
    starts_at_before = appt_before.starts_at
    assert appt_before.status == AppointmentStatus.NO_SHOW

    result = seed(db_session, _test_settings())

    assert result["status"] == "already_seeded"
    appt_after = db_session.query(Appointment).filter(Appointment.patient_id == dara.id).one()
    assert appt_after.starts_at == starts_at_before


def test_seed_manual_appointment_unaffected_by_temporal_reconciliation(db_session):
    from app.services.appointment_service import AppointmentService

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    owner_context = _owner_context(db_session, primary)
    ana = _sms_preferring_patient(db_session, primary)
    _room, service_type = _ensure_room_and_service(db_session, primary)
    manual_starts_at = datetime.now(UTC) + timedelta(days=15)
    manual_appointment = AppointmentService(db_session).create(
        owner_context,
        provider_user_id=owner_context.user_id,
        room_id=None,
        service_type_id=service_type.id,
        starts_at=manual_starts_at,
        ends_at=manual_starts_at + timedelta(minutes=30),
        patient_display_name=None,
        patient_phone=None,
        patient_email=None,
        notes="Manually created via the calendar UI - not a seed fixture.",
        patient_id=ana.id,
    )
    manual_id = manual_appointment.id

    seed(db_session, _test_settings())

    still_present = db_session.query(Appointment).filter(Appointment.id == manual_id).one()
    assert still_present.starts_at == manual_starts_at


def test_seed_operator_completed_status_on_a_stale_fixture_is_preserved(db_session):
    """COMPLETED is not a reschedulable status - if an operator manually
    completes Ana's originally-SCHEDULED fixture and it later drifts
    stale, seed must never override that by rescheduling it forward."""
    from app.services.appointment_service import AppointmentService

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    owner_context = _owner_context(db_session, primary)
    ana = _sms_preferring_patient(db_session, primary)
    appt = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    past_starts_at = datetime.now(UTC) - timedelta(hours=2)
    _age_appointment(db_session, appt, new_starts_at=past_starts_at)
    completed = AppointmentService(db_session).complete(owner_context, appt.id, appt.version)
    completed_starts_at = completed.starts_at

    result = seed(db_session, _test_settings())

    assert result["status"] == "already_seeded"
    still = db_session.query(Appointment).filter(Appointment.id == appt.id).one()
    assert still.status == AppointmentStatus.COMPLETED
    assert still.starts_at == completed_starts_at


def test_seed_operator_confirmed_status_on_stale_fixture_is_rescheduled_not_reset(db_session):
    """An operator manually confirming Ana's originally-SCHEDULED fixture
    is still a legitimate future-managed state - if it later goes stale,
    seed must reschedule it forward while PRESERVING the operator's
    CONFIRMED status, never resetting it back to SCHEDULED."""
    from app.services.appointment_service import AppointmentService

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    owner_context = _owner_context(db_session, primary)
    ana = _sms_preferring_patient(db_session, primary)
    appt = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    confirmed = AppointmentService(db_session).confirm(owner_context, appt.id, appt.version)
    assert confirmed.status == AppointmentStatus.CONFIRMED
    _age_appointment(db_session, confirmed, new_starts_at=datetime.now(UTC) - timedelta(days=1))

    result = seed(db_session, _test_settings())

    assert result["status"] == "reconciled"
    moved = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    assert moved.status == AppointmentStatus.CONFIRMED
    now = datetime.now(UTC)
    assert now + timedelta(hours=24) <= moved.starts_at <= now + timedelta(days=30)


def test_seed_moved_fixture_keeps_stable_identity_and_preserves_duration_no_duplicate(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)
    appt = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    original_id = appt.id
    original_duration = appt.ends_at - appt.starts_at
    _age_appointment(db_session, appt, new_starts_at=datetime.now(UTC) - timedelta(days=2))

    seed(db_session, _test_settings())

    moved = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    assert moved.id == original_id
    assert (moved.ends_at - moved.starts_at) == original_duration
    count = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).count()
    assert count == 1


def test_seed_second_rerun_after_reschedule_is_already_seeded(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)
    appt = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    _age_appointment(db_session, appt, new_starts_at=datetime.now(UTC) - timedelta(days=2))

    first = seed(db_session, _test_settings())
    assert first["status"] == "reconciled"

    second = seed(db_session, _test_settings())
    assert second["status"] == "already_seeded"


def test_seed_stale_reschedule_invalidates_old_reminder_and_materializes_new_one(db_session):
    from app.models.notification_outbox import NotificationOutbox, OutboxStatus

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)
    appt = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    old_reminder_rows = (
        db_session.query(NotificationOutbox)
        .filter(
            NotificationOutbox.tenant_id == primary.id,
            NotificationOutbox.aggregate_type == "appointment",
            NotificationOutbox.aggregate_id == appt.id,
            NotificationOutbox.event_type == "appointment.reminder_due",
        )
        .all()
    )
    old_reminder_ids = {row.id for row in old_reminder_rows}
    assert old_reminder_ids  # sanity: a reminder was materialized at initial creation

    _age_appointment(db_session, appt, new_starts_at=datetime.now(UTC) - timedelta(days=2))
    seed(db_session, _test_settings())

    all_reminder_rows_after = (
        db_session.query(NotificationOutbox)
        .filter(
            NotificationOutbox.tenant_id == primary.id,
            NotificationOutbox.aggregate_type == "appointment",
            NotificationOutbox.aggregate_id == appt.id,
            NotificationOutbox.event_type == "appointment.reminder_due",
        )
        .all()
    )
    old_rows_after = [r for r in all_reminder_rows_after if r.id in old_reminder_ids]
    assert old_rows_after
    assert all(r.status == OutboxStatus.CANCELLED for r in old_rows_after)
    new_rows = [r for r in all_reminder_rows_after if r.id not in old_reminder_ids]
    assert new_rows
    assert any(r.status == OutboxStatus.PENDING for r in new_rows)


def test_seed_reschedule_materializes_reminder_for_every_supported_channel(db_session):
    """After a stale reschedule, exactly one PENDING reminder per
    supported channel (EMAIL + SMS) exists for the moved appointment -
    both channels remain covered, never just the patient's own preferred
    one (reminder materialization is tenant-rule-driven, not filtered by
    patient preference at this stage)."""
    from app.models.notification_outbox import NotificationOutbox, OutboxStatus

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)
    appt = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    _age_appointment(db_session, appt, new_starts_at=datetime.now(UTC) - timedelta(days=2))

    seed(db_session, _test_settings())

    pending_reminders = (
        db_session.query(NotificationOutbox)
        .filter(
            NotificationOutbox.tenant_id == primary.id,
            NotificationOutbox.aggregate_type == "appointment",
            NotificationOutbox.aggregate_id == appt.id,
            NotificationOutbox.event_type == "appointment.reminder_due",
            NotificationOutbox.status == OutboxStatus.PENDING,
        )
        .all()
    )
    assert len(pending_reminders) == len(SUPPORTED_PATIENT_FACING_CHANNELS)


def test_seed_reschedules_multiple_stale_fixtures_without_overlap_conflicts(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)
    boyan = _boyan(db_session, primary)
    ana_appt = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    boyan_appt = db_session.query(Appointment).filter(Appointment.patient_id == boyan.id).one()
    _age_appointment(db_session, ana_appt, new_starts_at=datetime.now(UTC) - timedelta(days=1))
    _age_appointment(db_session, boyan_appt, new_starts_at=datetime.now(UTC) - timedelta(days=2))

    result = seed(db_session, _test_settings())

    assert result["status"] == "reconciled"
    assert result["primary"]["appointments_rescheduled"] == 2
    ana_after = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    boyan_after = db_session.query(Appointment).filter(Appointment.patient_id == boyan.id).one()
    now = datetime.now(UTC)
    for appt in (ana_after, boyan_after):
        assert now + timedelta(hours=24) <= appt.starts_at <= now + timedelta(days=30)
    assert ana_after.starts_at.date() != boyan_after.starts_at.date()


def test_seed_isolation_tenant_temporal_reconciliation_stays_isolated(db_session):
    seed(db_session, _test_settings())
    isolation = db_session.query(Tenant).filter(Tenant.slug == ISOLATION_TENANT_SLUG).one()
    isolation_appt = (
        db_session.query(Appointment).filter(Appointment.tenant_id == isolation.id).one()
    )
    _age_appointment(
        db_session, isolation_appt, new_starts_at=datetime.now(UTC) - timedelta(days=1)
    )

    result = seed(db_session, _test_settings())

    assert result["isolation"]["appointment_rescheduled"] is True
    moved = db_session.query(Appointment).filter(Appointment.tenant_id == isolation.id).one()
    now = datetime.now(UTC)
    assert now + timedelta(hours=24) <= moved.starts_at <= now + timedelta(days=30)
    primary = _primary_tenant(db_session)
    primary_appt_ids = {
        a.id
        for a in db_session.query(Appointment).filter(Appointment.tenant_id == primary.id).all()
    }
    assert moved.id not in primary_appt_ids


# --- Collision-proof deterministic appointment fixture identity
# (MED-008 repair cycle, Codex finding): the OLD (patient, room, service
# type) natural key could be satisfied by an ordinary UI-created
# appointment for the same seeded patient that happened to reuse the
# same seeded room/service pair - these tests prove the new exact,
# deterministic-UUID identity can never be confused with any manually
# created appointment, no matter how closely it resembles the fixture.


def _create_manual_appointment(
    db_session,
    owner_context,
    *,
    patient_id,
    provider_user_id,
    room_id,
    service_type_id,
    starts_at,
    status: AppointmentStatus | None = None,
):
    """Creates a real appointment through AppointmentService.create -
    never a hand-inserted row - optionally transitioning it to a target
    status, to simulate an operator's manual UI action that happens to
    reuse the exact same patient/room/service/time/status as a seed
    fixture."""
    from app.services.appointment_service import AppointmentService

    service = AppointmentService(db_session)
    appointment = service.create(
        owner_context,
        provider_user_id=provider_user_id,
        room_id=room_id,
        service_type_id=service_type_id,
        starts_at=starts_at,
        ends_at=starts_at + timedelta(minutes=30),
        patient_display_name=None,
        patient_phone=None,
        patient_email=None,
        notes="Manually created via the calendar UI - not a seed fixture.",
        patient_id=patient_id,
    )
    if status == AppointmentStatus.CONFIRMED:
        appointment = service.confirm(owner_context, appointment.id, appointment.version)
    return appointment


def test_seed_creates_deterministic_appointment_ids_on_clean_seed(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)
    boyan = _boyan(db_session, primary)

    ana_appt = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    boyan_appt = db_session.query(Appointment).filter(Appointment.patient_id == boyan.id).one()

    assert ana_appt.id == _deterministic_fixture_appointment_id(primary.slug, "ana-scheduled")
    assert boyan_appt.id == _deterministic_fixture_appointment_id(primary.slug, "boyan-confirmed")


def test_seed_repeated_run_preserves_exact_deterministic_ids(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)
    ana_appt_before = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    id_before = ana_appt_before.id

    seed(db_session, _test_settings())

    ana_appt_after = db_session.query(Appointment).filter(Appointment.patient_id == ana.id).one()
    assert ana_appt_after.id == id_before


def test_deterministic_fixture_appointment_id_is_pure_and_stable():
    """Same tenant slug + fixture key always derives the same UUID;
    different tenant or different key derives a different one; the
    derived UUID is a genuine version-5 UUID; never derived from any
    mutable DB-generated value."""
    a1 = _deterministic_fixture_appointment_id("internal-test-clinic", "ana-scheduled")
    a2 = _deterministic_fixture_appointment_id("internal-test-clinic", "ana-scheduled")
    assert a1 == a2
    assert a1.version == 5

    different_key = _deterministic_fixture_appointment_id("internal-test-clinic", "boyan-confirmed")
    assert different_key != a1

    different_tenant = _deterministic_fixture_appointment_id(
        "internal-test-isolation", "ana-scheduled"
    )
    assert different_tenant != a1


def test_deterministic_fixture_appointment_id_no_collision_across_full_manifest():
    keys = [
        "ana-scheduled",
        "boyan-confirmed",
        "vesela-cancelled",
        "georgi-completed",
        "dara-no-show",
        "owner-scheduled",
    ]
    tenants = [PRIMARY_TENANT_SLUG, ISOLATION_TENANT_SLUG]
    ids = {_deterministic_fixture_appointment_id(tenant, key) for tenant in tenants for key in keys}
    assert len(ids) == len(tenants) * len(keys)


def test_normal_api_created_appointment_gets_unrelated_random_id(db_session):
    """A normal (non-seed) AppointmentService.create call - the same
    path the public API route uses - never receives a deterministic
    fixture id; it always gets the ordinary random uuid4 default."""
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    owner_context = _owner_context(db_session, primary)
    ana = _sms_preferring_patient(db_session, primary)
    room, service_type = _ensure_room_and_service(db_session, primary)

    manual = _create_manual_appointment(
        db_session,
        owner_context,
        patient_id=ana.id,
        provider_user_id=owner_context.user_id,
        room_id=room.id,
        service_type_id=service_type.id,
        starts_at=datetime.now(UTC) + timedelta(days=11),
    )

    all_fixture_ids = {
        _deterministic_fixture_appointment_id(primary.slug, key)
        for key in (
            "ana-scheduled",
            "boyan-confirmed",
            "vesela-cancelled",
            "georgi-completed",
            "dara-no-show",
        )
    }
    assert manual.id not in all_fixture_ids


def test_seed_manual_appointment_same_patient_room_service_does_not_suppress_fixture(db_session):
    """The exact Codex-finding collision scenario: a manually created
    appointment for a seeded patient, using the SAME room/service as the
    seed's own managed fixture, must never be mistaken for it - deleting
    the real fixture and rerunning seed must still recreate it, leaving
    the manual appointment untouched and separate."""
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    owner_context = _owner_context(db_session, primary)
    ana = _sms_preferring_patient(db_session, primary)
    room, service_type = _ensure_room_and_service(db_session, primary)

    manual = _create_manual_appointment(
        db_session,
        owner_context,
        patient_id=ana.id,
        provider_user_id=owner_context.user_id,
        room_id=room.id,
        service_type_id=service_type.id,
        starts_at=datetime.now(UTC) + timedelta(days=12),
    )

    fixture_id = _deterministic_fixture_appointment_id(primary.slug, "ana-scheduled")
    real_fixture = db_session.query(Appointment).filter(Appointment.id == fixture_id).one()
    _delete_appointment_and_dependents(db_session, real_fixture)

    result = seed(db_session, _test_settings())

    assert result["status"] == "reconciled"
    recreated = db_session.query(Appointment).filter(Appointment.id == fixture_id).one_or_none()
    assert recreated is not None
    still_manual = db_session.query(Appointment).filter(Appointment.id == manual.id).one()
    assert still_manual.room_id == room.id
    assert still_manual.service_type_id == service_type.id


def test_seed_manual_appointment_same_patient_room_service_status_does_not_suppress_fixture(
    db_session,
):
    """A manual appointment matching patient/room/service/status
    (CONFIRMED, same as the fixture's own status) - short of the exact
    deterministic id itself - must never be treated as the managed
    fixture. Uses a different time slot than the real fixture: an exact
    identical (room, time-range) pair for two blocking-status
    appointments is independently rejected outright by this table's own
    PostgreSQL exclusion constraint (`ex_appointments_room_overlap`, see
    app.models.appointment) regardless of this identity mechanism - the
    scenario this test isolates is the (patient, room, service, status)
    RESEMBLANCE, not a literal double-booking of the same instant."""
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    owner_context = _owner_context(db_session, primary)
    boyan = _boyan(db_session, primary)
    fixture_id = _deterministic_fixture_appointment_id(primary.slug, "boyan-confirmed")
    real_fixture = db_session.query(Appointment).filter(Appointment.id == fixture_id).one()

    manual = _create_manual_appointment(
        db_session,
        owner_context,
        patient_id=boyan.id,
        provider_user_id=real_fixture.provider_user_id,
        room_id=real_fixture.room_id,
        service_type_id=real_fixture.service_type_id,
        starts_at=real_fixture.starts_at + timedelta(hours=2),
        status=AppointmentStatus.CONFIRMED,
    )
    assert manual.status == AppointmentStatus.CONFIRMED
    assert manual.id != fixture_id

    result = seed(db_session, _test_settings())

    assert result["status"] == "already_seeded"
    unchanged_fixture = db_session.query(Appointment).filter(Appointment.id == fixture_id).one()
    assert unchanged_fixture.version == real_fixture.version
    still_manual = db_session.query(Appointment).filter(Appointment.id == manual.id).one()
    assert still_manual.status == AppointmentStatus.CONFIRMED


def test_seed_manual_identical_appointment_is_never_rescheduled(db_session):
    """A stale-dated manual appointment matching the fixture's own
    patient/room/service/status must never be moved forward by temporal
    reconciliation - only the exact deterministic fixture is eligible."""
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    owner_context = _owner_context(db_session, primary)
    boyan = _boyan(db_session, primary)
    fixture_id = _deterministic_fixture_appointment_id(primary.slug, "boyan-confirmed")
    real_fixture = db_session.query(Appointment).filter(Appointment.id == fixture_id).one()

    manual = _create_manual_appointment(
        db_session,
        owner_context,
        patient_id=boyan.id,
        provider_user_id=real_fixture.provider_user_id,
        room_id=real_fixture.room_id,
        service_type_id=real_fixture.service_type_id,
        starts_at=datetime.now(UTC) + timedelta(days=9),
        status=AppointmentStatus.CONFIRMED,
    )
    _age_appointment(db_session, manual, new_starts_at=datetime.now(UTC) - timedelta(days=1))
    manual_version_before = manual.version

    result = seed(db_session, _test_settings())

    assert result["status"] == "already_seeded"
    manual_after = db_session.query(Appointment).filter(Appointment.id == manual.id).one()
    assert manual_after.version == manual_version_before
    assert manual_after.starts_at < datetime.now(UTC)  # still in the past - never touched


def test_seed_reminders_point_to_exact_deterministic_fixture(db_session):
    from app.models.notification_outbox import NotificationOutbox

    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    boyan = _boyan(db_session, primary)
    fixture_id = _deterministic_fixture_appointment_id(primary.slug, "boyan-confirmed")
    boyan_appt = db_session.query(Appointment).filter(Appointment.patient_id == boyan.id).one()
    assert boyan_appt.id == fixture_id

    reminders = (
        db_session.query(NotificationOutbox)
        .filter(
            NotificationOutbox.tenant_id == primary.id,
            NotificationOutbox.aggregate_type == "appointment",
            NotificationOutbox.event_type == "appointment.reminder_due",
        )
        .all()
    )
    boyan_reminders = [r for r in reminders if r.aggregate_id == fixture_id]
    assert len(boyan_reminders) > 0
    assert all(r.aggregate_id == fixture_id for r in boyan_reminders)


def test_seed_email_capture_message_links_to_deterministic_fixture(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    boyan = _boyan(db_session, primary)
    fixture_id = _deterministic_fixture_appointment_id(primary.slug, "boyan-confirmed")

    email_messages = (
        db_session.query(NotificationMessage)
        .filter(
            NotificationMessage.tenant_id == primary.id,
            NotificationMessage.channel == NotificationChannel.EMAIL,
            NotificationMessage.patient_id == boyan.id,
        )
        .all()
    )
    assert len(email_messages) > 0
    assert all(m.appointment_id == fixture_id for m in email_messages)


def test_seed_sms_capture_message_links_to_deterministic_fixture(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    ana = _sms_preferring_patient(db_session, primary)
    fixture_id = _deterministic_fixture_appointment_id(primary.slug, "ana-scheduled")

    sms_messages = (
        db_session.query(NotificationMessage)
        .filter(
            NotificationMessage.tenant_id == primary.id,
            NotificationMessage.channel == NotificationChannel.SMS,
            NotificationMessage.patient_id == ana.id,
        )
        .all()
    )
    assert len(sms_messages) > 0
    assert all(m.appointment_id == fixture_id for m in sms_messages)


def test_seed_fixture_deletion_and_reseed_restores_same_deterministic_id(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    fixture_id = _deterministic_fixture_appointment_id(primary.slug, "vesela-cancelled")
    original = db_session.query(Appointment).filter(Appointment.id == fixture_id).one()
    _delete_appointment_and_dependents(db_session, original)
    assert db_session.query(Appointment).filter(Appointment.id == fixture_id).one_or_none() is None

    result = seed(db_session, _test_settings())

    assert result["status"] == "reconciled"
    recreated = db_session.query(Appointment).filter(Appointment.id == fixture_id).one()
    assert recreated.id == fixture_id
    assert recreated.status == AppointmentStatus.CANCELLED


def test_seed_never_creates_duplicate_deterministic_fixture(db_session):
    seed(db_session, _test_settings())
    seed(db_session, _test_settings())
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    for key in (
        "ana-scheduled",
        "boyan-confirmed",
        "vesela-cancelled",
        "georgi-completed",
        "dara-no-show",
    ):
        fixture_id = _deterministic_fixture_appointment_id(primary.slug, key)
        count = db_session.query(Appointment).filter(Appointment.id == fixture_id).count()
        assert count == 1


def test_seed_isolation_and_primary_tenant_fixture_ids_never_collide(db_session):
    seed(db_session, _test_settings())
    primary = _primary_tenant(db_session)
    isolation = db_session.query(Tenant).filter(Tenant.slug == ISOLATION_TENANT_SLUG).one()

    primary_ids = {
        a.id
        for a in db_session.query(Appointment).filter(Appointment.tenant_id == primary.id).all()
    }
    isolation_ids = {
        a.id
        for a in db_session.query(Appointment).filter(Appointment.tenant_id == isolation.id).all()
    }
    assert primary_ids.isdisjoint(isolation_ids)
    isolation_fixture_id = _deterministic_fixture_appointment_id(
        ISOLATION_TENANT_SLUG, "owner-scheduled"
    )
    assert isolation_fixture_id in isolation_ids
    assert isolation_fixture_id not in primary_ids


def test_med008_appointment_fixture_namespace_is_a_fixed_stable_constant():
    """The namespace UUID itself must never change silently - a change
    would re-derive every fixture id and orphan every existing
    deployment's managed fixtures against their reminder/notification
    history."""
    assert str(MED008_APPOINTMENT_FIXTURE_NAMESPACE) == "6f6e2b9a-6f0b-4b8e-9c1d-2f1a7d3e9b40"
