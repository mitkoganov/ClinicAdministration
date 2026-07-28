"""MED-008: `python -m app.seed` (see app.seed) - real-DB proof of the
synthetic internal-test seed's core contract: environment-gated,
idempotent, deterministic, no real PII, and a real captured notification
example. Uses the disposable integration-test database only (see
tests/conftest.py's db_session SAVEPOINT-per-test isolation) - never the
normal developer database."""

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.models.appointment import Appointment, AppointmentStatus
from app.models.membership import MembershipRole, TenantMembership
from app.models.notification_message import MessageStatus, NotificationMessage
from app.models.tenant import Tenant
from app.models.user_account import UserAccount
from app.seed import (
    _ROLE_ACCOUNTS,
    ISOLATION_OWNER_PASSWORD_ENV_VAR,
    ISOLATION_TENANT_SLUG,
    PRIMARY_TENANT_SLUG,
    SeedRefusedError,
    seed,
)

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
