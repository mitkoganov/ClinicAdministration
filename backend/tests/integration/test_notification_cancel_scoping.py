"""Codex repair (HIGH, reported against MED-007 HEAD
2d31d756bcf3aa910ffea518daab287f279fb652): `cancel_queued_message()`
must cancel ONLY the exact addressed message/outbox row - never every
pending notification for the same appointment. See
app.services.notification_management_service.NotificationManagementService
.cancel_queued_message and
app.repositories.notification_outbox.NotificationOutboxRepository
.cancel_by_id."""

import logging

import pytest
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.errors import NotificationConflictError
from app.core.passwords import hash_password
from app.core.tenant_context import TenantContext
from app.models.membership import MembershipRole, MembershipStatus, TenantMembership
from app.models.notification_message import MessageStatus, NotificationMessage
from app.models.notification_outbox import NotificationOutbox, OutboxStatus
from app.models.notification_settings import TenantNotificationSettings
from app.models.reminder_rule import AppointmentReminderRule
from app.models.user_account import UserAccount, UserAccountStatus
from app.repositories.notification_outbox import NotificationOutboxRepository
from app.services.notification_management_service import NotificationManagementService
from app.services.notification_settings_service import NotificationSettingsService
from tests.integration.auth_api_helpers import (
    csrf_headers,
    login,
    override_generous_rate_limiter,
    select_clinic,
)
from tests.integration.conftest import dev_headers
from tests.integration.test_appointments_api import _create

pytestmark = pytest.mark.integration


def _context(tenancy, *, role: MembershipRole = MembershipRole.OWNER) -> TenantContext:
    return TenantContext(
        user_id=tenancy.owner_a,
        tenant_id=tenancy.tenant_a.id,
        tenant_name=tenancy.tenant_a.name,
        membership_id=tenancy.tenant_a.id,  # placeholder, not read by this service
        role=role,
        membership_status=MembershipStatus.ACTIVE,
    )


def _messages_for_appointment(db_session, appointment_id) -> list[NotificationMessage]:
    return list(
        db_session.execute(
            select(NotificationMessage)
            .where(NotificationMessage.appointment_id == appointment_id)
            .order_by(NotificationMessage.created_at.asc())
        )
        .scalars()
        .all()
    )


def test_cancel_targets_only_the_addressed_message(client, db_session, calendar_tenancy):
    """Two queued messages on one appointment (created + confirmed) -
    cancelling one must leave the other's message row, outbox row, and
    (empty) delivery-attempt history completely untouched."""
    tenancy = calendar_tenancy.tenancy
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=60).json()
    confirm = client.post(
        f"/api/v1/appointments/{created['id']}/confirm",
        json={"expected_version": created["version"]},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert confirm.status_code == 200

    messages = _messages_for_appointment(db_session, created["id"])
    assert {m.event_type for m in messages} == {"appointment.created", "appointment.confirmed"}
    created_message = next(m for m in messages if m.event_type == "appointment.created")
    confirmed_message = next(m for m in messages if m.event_type == "appointment.confirmed")
    confirmed_outbox_id = confirmed_message.outbox_id

    service = NotificationManagementService(db_session, get_settings())
    cancelled = service.cancel_queued_message(_context(tenancy), created_message.id)
    assert cancelled.status == MessageStatus.CANCELLED

    db_session.refresh(confirmed_message)
    assert confirmed_message.status == MessageStatus.QUEUED
    confirmed_outbox = db_session.get(NotificationOutbox, confirmed_outbox_id)
    assert confirmed_outbox.status == OutboxStatus.PENDING

    cancelled_outbox = db_session.get(NotificationOutbox, cancelled.outbox_id)
    assert cancelled_outbox.status == OutboxStatus.CANCELLED


def test_cancel_leaves_different_channel_and_reminder_messages_untouched(
    client, db_session, calendar_tenancy
):
    tenancy = calendar_tenancy.tenancy
    # sms_enabled defaults to False at the tenant level - enable it so the
    # SMS-channel reminder below is not itself gated off.
    NotificationSettingsService(db_session).get_or_create(tenancy.tenant_a.id)
    db_session.execute(
        TenantNotificationSettings.__table__.update()
        .where(TenantNotificationSettings.tenant_id == tenancy.tenant_a.id)
        .values(sms_enabled=True)
    )
    db_session.add(
        AppointmentReminderRule(
            tenant_id=tenancy.tenant_a.id,
            channel="sms",
            offset_minutes=15,
            enabled=True,
            event_type="appointment.reminder_due",
            priority=0,
            created_by_user_id=tenancy.owner_a,
        )
    )
    db_session.commit()

    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=60).json()
    messages = _messages_for_appointment(db_session, created["id"])
    assert {m.event_type for m in messages} == {
        "appointment.created",
        "appointment.reminder_due",
    }
    created_message = next(m for m in messages if m.event_type == "appointment.created")
    reminder_message = next(m for m in messages if m.event_type == "appointment.reminder_due")
    assert reminder_message.channel.value == "sms"  # a different channel entirely

    service = NotificationManagementService(db_session, get_settings())
    service.cancel_queued_message(_context(tenancy), created_message.id)

    db_session.refresh(reminder_message)
    assert reminder_message.status == MessageStatus.QUEUED
    reminder_outbox = db_session.get(NotificationOutbox, reminder_message.outbox_id)
    assert reminder_outbox.status == OutboxStatus.PENDING


def test_cancel_sent_message_returns_controlled_conflict(client, db_session, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=60).json()
    message = _messages_for_appointment(db_session, created["id"])[0]
    db_session.execute(
        NotificationMessage.__table__.update()
        .where(NotificationMessage.id == message.id)
        .values(status=MessageStatus.SENT)
    )
    db_session.commit()

    service = NotificationManagementService(db_session, get_settings())
    with pytest.raises(NotificationConflictError) as exc_info:
        service.cancel_queued_message(_context(tenancy), message.id)
    assert exc_info.value.code == "notification_already_sent"

    # Never rewritten - still SENT, its outbox row still whatever it was.
    db_session.refresh(message)
    assert message.status == MessageStatus.SENT


def test_cancel_cross_tenant_returns_404_never_403(client, db_session, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=60).json()
    message = _messages_for_appointment(db_session, created["id"])[0]

    response = client.post(
        f"/api/v1/notifications/{message.id}/cancel",
        headers=dev_headers(tenancy.owner_b, tenancy.tenant_b.id),
    )
    assert response.status_code == 404


def test_cancel_unauthorized_role_returns_403(client, db_session, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=60).json()
    message = _messages_for_appointment(db_session, created["id"])[0]

    response = client.post(
        f"/api/v1/notifications/{message.id}/cancel",
        headers=dev_headers(tenancy.content_editor_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 403


def test_csrf_enforced_on_cancel_endpoint(client, app, db_session, calendar_tenancy):
    """Dev-identity headers never carry a cookie-based session, so
    `require_csrf` is a structural no-op for them (see app.core.csrf) -
    this test exercises the real, cookie-authenticated session path to
    prove CSRF is genuinely enforced on this specific route."""
    tenancy = calendar_tenancy.tenancy
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=60).json()
    message = _messages_for_appointment(db_session, created["id"])[0]

    override_generous_rate_limiter(app)
    password = "a genuinely long test passphrase for csrf!!"
    user = UserAccount(
        normalized_email="csrf-notify@test.local",
        display_name="Csrf Notify",
        password_hash=hash_password(password),
        status=UserAccountStatus.ACTIVE,
    )
    db_session.add(user)
    db_session.flush()
    db_session.add(
        TenantMembership(
            tenant_id=tenancy.tenant_a.id,
            user_id=user.id,
            role=MembershipRole.OWNER,
            status=MembershipStatus.ACTIVE,
        )
    )
    db_session.commit()

    assert login(client, "csrf-notify@test.local", password).status_code == 200
    select_clinic(client, tenancy.tenant_a.id)

    missing_csrf = client.post(f"/api/v1/notifications/{message.id}/cancel")
    assert missing_csrf.status_code == 403

    with_csrf = client.post(
        f"/api/v1/notifications/{message.id}/cancel", headers=csrf_headers(client)
    )
    assert with_csrf.status_code == 200


def test_cancel_emits_exactly_one_audit_event_on_success_none_on_rejection(
    client, db_session, calendar_tenancy, caplog
):
    tenancy = calendar_tenancy.tenancy
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=60).json()
    message = _messages_for_appointment(db_session, created["id"])[0]

    service = NotificationManagementService(db_session, get_settings())

    with caplog.at_level(logging.INFO, logger="audit"):
        caplog.clear()
        service.cancel_queued_message(_context(tenancy), message.id)
    audit_records = [r for r in caplog.records if r.name == "audit"]
    assert len(audit_records) == 1
    event = audit_records[0].audit_event
    assert event["event_type"] == "notification.cancelled"
    assert event["outcome"] == "success"
    # No PII: only ids/enums/timestamps, never a destination or body.
    assert set(event.keys()) == {
        "event_type",
        "tenant_id",
        "actor_user_id",
        "target_resource_type",
        "target_resource_id",
        "outcome",
        "correlation_id",
        "timestamp",
    }

    with caplog.at_level(logging.INFO, logger="audit"):
        caplog.clear()
        with pytest.raises(NotificationConflictError):
            service.cancel_queued_message(_context(tenancy), message.id)  # already cancelled
    rejection_audit_records = [r for r in caplog.records if r.name == "audit"]
    assert len(rejection_audit_records) == 1  # the REJECTED audit itself, never a second SUCCESS
    assert rejection_audit_records[0].audit_event["outcome"] == "rejected"


def test_worker_cannot_claim_cancelled_row_but_can_claim_the_preserved_one(
    client, db_session, calendar_tenancy
):
    tenancy = calendar_tenancy.tenancy
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=60).json()
    confirm = client.post(
        f"/api/v1/appointments/{created['id']}/confirm",
        json={"expected_version": created["version"]},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert confirm.status_code == 200
    messages = _messages_for_appointment(db_session, created["id"])
    created_message = next(m for m in messages if m.event_type == "appointment.created")
    confirmed_message = next(m for m in messages if m.event_type == "appointment.confirmed")

    # Both rows are immediately due (available_at = now() at enqueue).
    db_session.execute(
        NotificationOutbox.__table__.update()
        .where(NotificationOutbox.tenant_id == tenancy.tenant_a.id)
        .values(available_at=func.now())
    )
    db_session.commit()

    service = NotificationManagementService(db_session, get_settings())
    service.cancel_queued_message(_context(tenancy), created_message.id)

    outbox_repo = NotificationOutboxRepository(db_session)
    claimed = outbox_repo.claim_batch(batch_size=10, worker_id="test-worker")
    claimed_outbox_ids = {row.id for row in claimed}
    assert confirmed_message.outbox_id in claimed_outbox_ids
    assert created_message.outbox_id not in claimed_outbox_ids
