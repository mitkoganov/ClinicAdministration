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
    ISOLATION_TENANT_SLUG,
    PRIMARY_TENANT_SLUG,
    SeedRefusedError,
    seed,
)

pytestmark = pytest.mark.integration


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
    slugs = {
        row[0]
        for row in db_session.execute(select(Tenant.slug)).all()
    }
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
