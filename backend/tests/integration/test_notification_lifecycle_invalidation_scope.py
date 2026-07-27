"""Codex repair (MEDIUM, reported against MED-007 HEAD
2d31d756bcf3aa910ffea518daab287f279fb652): `AppointmentService
.reschedule()`/`complete()`/`no_show()` must cancel ONLY pending
REMINDER-derived notifications, never every pending notification for the
appointment (that broader behaviour stays exclusive to `cancel()`). See
app.services.appointment_service.AppointmentService._cancel_pending_reminders
and app.repositories.notification_outbox.NotificationOutboxRepository
.cancel_pending_reminders_for_aggregate."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.models.appointment import Appointment
from app.models.notification_message import MessageStatus, NotificationMessage
from app.models.notification_outbox import NotificationOutbox, OutboxStatus
from app.models.reminder_rule import AppointmentReminderRule
from app.services.notification_management_service import NotificationManagementService
from tests.integration.conftest import dev_headers
from tests.integration.test_appointments_api import _create
from tests.integration.test_notification_cancel_scoping import _context

pytestmark = pytest.mark.integration

APPOINTMENTS_URL = "/api/v1/appointments"


def _messages_by_event_type(db_session, appointment_id) -> dict[str, NotificationMessage]:
    rows = list(
        db_session.execute(
            select(NotificationMessage).where(NotificationMessage.appointment_id == appointment_id)
        )
        .scalars()
        .all()
    )
    # Manual-send rows use "notification.manual_resend" for every purpose,
    # so key those separately by their template's original event to keep
    # this helper's returned mapping unambiguous for the test scenarios
    # below (each scenario enqueues at most one manual-send row).
    by_type: dict[str, NotificationMessage] = {}
    for row in rows:
        key = row.event_type
        if key == "notification.manual_resend":
            key = "notification.manual_resend"
        by_type[key] = row
    return by_type


def _build_four_pending_notifications_scenario(client, db_session, calendar_tenancy):
    """Appointment with a pending reminder + a pending `appointment.
    created` + a pending `appointment.confirmed` + a pending manual-send
    notification, all still QUEUED/PENDING (no worker ever runs in this
    test)."""
    tenancy = calendar_tenancy.tenancy
    db_session.add(
        AppointmentReminderRule(
            tenant_id=tenancy.tenant_a.id,
            channel="email",
            offset_minutes=15,
            enabled=True,
            event_type="appointment.reminder_due",
            priority=0,
            created_by_user_id=tenancy.owner_a,
        )
    )
    db_session.commit()

    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=90).json()
    confirm = client.post(
        f"{APPOINTMENTS_URL}/{created['id']}/confirm",
        json={"expected_version": created["version"]},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert confirm.status_code == 200
    confirmed_appointment = confirm.json()

    service = NotificationManagementService(db_session, get_settings())
    manual_row = service.send_confirmation_now(_context(tenancy), created["id"])
    assert manual_row is not None

    messages = _messages_by_event_type(db_session, created["id"])
    assert set(messages) == {
        "appointment.created",
        "appointment.confirmed",
        "appointment.reminder_due",
        "notification.manual_resend",
    }
    for message in messages.values():
        assert message.status == MessageStatus.QUEUED
    return created["id"], confirmed_appointment["version"], messages


def _assert_only_reminder_cancelled(db_session, messages: dict[str, NotificationMessage]) -> None:
    for message in messages.values():
        db_session.refresh(message)
    assert messages["appointment.reminder_due"].status == MessageStatus.CANCELLED
    reminder_outbox = db_session.get(
        NotificationOutbox, messages["appointment.reminder_due"].outbox_id
    )
    assert reminder_outbox.status == OutboxStatus.CANCELLED

    for key in ("appointment.created", "appointment.confirmed", "notification.manual_resend"):
        assert messages[key].status == MessageStatus.QUEUED
        outbox = db_session.get(NotificationOutbox, messages[key].outbox_id)
        assert outbox.status == OutboxStatus.PENDING


def test_reschedule_cancels_only_the_reminder(client, db_session, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    appointment_id, version, messages = _build_four_pending_notifications_scenario(
        client, db_session, calendar_tenancy
    )

    new_start, new_end = _near_future_window(minutes_ahead=200)
    response = client.post(
        f"{APPOINTMENTS_URL}/{appointment_id}/reschedule",
        json={
            "expected_version": version,
            "starts_at": new_start.isoformat(),
            "ends_at": new_end.isoformat(),
        },
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200

    _assert_only_reminder_cancelled(db_session, messages)

    # A new reminder was re-materialized against the new starts_at/
    # version, and exactly one active (PENDING) reminder exists - no
    # duplicate.
    all_reminders = list(
        db_session.execute(
            select(NotificationMessage).where(
                NotificationMessage.appointment_id == appointment_id,
                NotificationMessage.event_type == "appointment.reminder_due",
            )
        )
        .scalars()
        .all()
    )
    pending_reminders = [m for m in all_reminders if m.status == MessageStatus.QUEUED]
    assert len(pending_reminders) == 1
    assert len(all_reminders) == 2  # the old (cancelled) one + the new one


def test_complete_cancels_only_the_reminder(client, db_session, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    appointment_id, version, messages = _build_four_pending_notifications_scenario(
        client, db_session, calendar_tenancy
    )
    _backdate_appointment_start(db_session, appointment_id)

    response = client.post(
        f"{APPOINTMENTS_URL}/{appointment_id}/complete",
        json={"expected_version": version},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200

    _assert_only_reminder_cancelled(db_session, messages)
    # No new patient-facing notification is enqueued for complete by default.
    all_messages = list(
        db_session.execute(
            select(NotificationMessage).where(NotificationMessage.appointment_id == appointment_id)
        )
        .scalars()
        .all()
    )
    assert len(all_messages) == 4


def test_no_show_cancels_only_the_reminder(client, db_session, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    appointment_id, version, messages = _build_four_pending_notifications_scenario(
        client, db_session, calendar_tenancy
    )
    _backdate_appointment_start(db_session, appointment_id)

    response = client.post(
        f"{APPOINTMENTS_URL}/{appointment_id}/no-show",
        json={"expected_version": version},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200

    _assert_only_reminder_cancelled(db_session, messages)


def test_stale_version_reschedule_cancels_nothing(client, db_session, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    appointment_id, version, messages = _build_four_pending_notifications_scenario(
        client, db_session, calendar_tenancy
    )
    new_start, new_end = _near_future_window(minutes_ahead=200)
    response = client.post(
        f"{APPOINTMENTS_URL}/{appointment_id}/reschedule",
        json={
            "expected_version": version - 1,  # deliberately stale
            "starts_at": new_start.isoformat(),
            "ends_at": new_end.isoformat(),
        },
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 409

    for message in messages.values():
        db_session.refresh(message)
        assert message.status == MessageStatus.QUEUED


def test_cross_appointment_reminders_untouched_by_reschedule(client, db_session, calendar_tenancy):
    """A second, unrelated appointment's pending reminder must survive
    rescheduling the FIRST appointment untouched."""
    tenancy = calendar_tenancy.tenancy
    appointment_id, version, messages = _build_four_pending_notifications_scenario(
        client, db_session, calendar_tenancy
    )
    other_created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=250).json()
    other_messages = _messages_by_event_type(db_session, other_created["id"])
    other_reminder = other_messages["appointment.reminder_due"]

    new_start, new_end = _near_future_window(minutes_ahead=200)
    response = client.post(
        f"{APPOINTMENTS_URL}/{appointment_id}/reschedule",
        json={
            "expected_version": version,
            "starts_at": new_start.isoformat(),
            "ends_at": new_end.isoformat(),
        },
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200

    db_session.refresh(other_reminder)
    assert other_reminder.status == MessageStatus.QUEUED
    other_outbox = db_session.get(NotificationOutbox, other_reminder.outbox_id)
    assert other_outbox.status == OutboxStatus.PENDING


def test_already_sent_history_stays_sent_through_reschedule(client, db_session, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    appointment_id, version, messages = _build_four_pending_notifications_scenario(
        client, db_session, calendar_tenancy
    )
    created_message = messages["appointment.created"]
    db_session.execute(
        NotificationMessage.__table__.update()
        .where(NotificationMessage.id == created_message.id)
        .values(status=MessageStatus.SENT)
    )
    db_session.execute(
        NotificationOutbox.__table__.update()
        .where(NotificationOutbox.id == created_message.outbox_id)
        .values(status=OutboxStatus.PROCESSED)
    )
    db_session.commit()

    new_start, new_end = _near_future_window(minutes_ahead=200)
    response = client.post(
        f"{APPOINTMENTS_URL}/{appointment_id}/reschedule",
        json={
            "expected_version": version,
            "starts_at": new_start.isoformat(),
            "ends_at": new_end.isoformat(),
        },
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200

    db_session.refresh(created_message)
    assert created_message.status == MessageStatus.SENT  # history never rewritten


def _near_future_window(minutes_ahead: int, duration_minutes: int = 30):
    starts_at = datetime.now(UTC) + timedelta(minutes=minutes_ahead)
    ends_at = starts_at + timedelta(minutes=duration_minutes)
    return starts_at, ends_at


def _backdate_appointment_start(db_session, appointment_id: str) -> None:
    """Directly moves an already-created (and already-validated)
    appointment's `starts_at` into the past so `complete()`/`no_show()`'s
    `require_not_before_start` check passes deterministically - never a
    real-wall-clock-dependent `minutes_ahead` window (see CLAUDE.md's
    documented pre-existing flakiness for that pattern)."""
    db_session.execute(
        Appointment.__table__.update()
        .where(Appointment.id == appointment_id)
        .values(starts_at=datetime.now(UTC) - timedelta(hours=1))
    )
    db_session.commit()
