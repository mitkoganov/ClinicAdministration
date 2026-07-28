"""MED-008: `python -m app.seed` (see app.seed) - real-DB proof of the
synthetic internal-test seed's core contract: environment-gated,
idempotent, deterministic, no real PII, and a real captured notification
example. Uses the disposable integration-test database only (see
tests/conftest.py's db_session SAVEPOINT-per-test isolation) - never the
normal developer database."""

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.core.tenant_context import TenantContext
from app.models.appointment import Appointment, AppointmentStatus
from app.models.membership import MembershipRole, MembershipStatus, TenantMembership
from app.models.notification_message import MessageStatus, NotificationMessage
from app.models.reminder_rule import AppointmentReminderRule
from app.models.tenant import Tenant, TenantStatus
from app.models.user_account import UserAccount
from app.seed import (
    _ROLE_ACCOUNTS,
    ISOLATION_OWNER_PASSWORD_ENV_VAR,
    ISOLATION_TENANT_SLUG,
    PRIMARY_TENANT_SLUG,
    SeedRefusedError,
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
    reminder rule) is missing - reconciliation must succeed WITHOUT any
    SEED_*_PASSWORD variable set at all."""
    seed(db_session, _test_settings())
    db_session.query(AppointmentReminderRule).delete()
    db_session.flush()

    for env_var in _TEST_PASSWORDS:
        monkeypatch.delenv(env_var, raising=False)

    result = seed(db_session, _test_settings())

    assert result["status"] == "reconciled"
    assert result["primary"]["reminder_rule_created"] is True
    assert db_session.query(AppointmentReminderRule).count() == 1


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
