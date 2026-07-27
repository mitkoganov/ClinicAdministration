"""Real-DB proof of the worker's core loop body (claim -> re-check
eligibility -> decrypt -> send -> record attempt -> update state), see
tasks/current/task.md "Worker foundation" / "Due-time races" / "Retry
policy"."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.models.appointment import Appointment, AppointmentStatus
from app.models.notification_message import MessageStatus, NotificationMessage
from app.models.notification_outbox import NotificationOutbox, OutboxStatus
from app.models.reminder_rule import AppointmentReminderRule
from app.repositories.notification_outbox import NotificationOutboxRepository
from app.services.notification_dispatch_service import NotificationDispatchService
from app.services.notification_transport import CaptureNotificationTransport, TransportResult
from tests.integration.conftest import dev_headers
from tests.integration.test_appointments_api import _create

pytestmark = pytest.mark.integration

APPOINTMENTS_URL = "/api/v1/appointments"


def _claim_single_row(db_session, tenant_id) -> NotificationOutbox:
    repo = NotificationOutboxRepository(db_session)
    claimed = repo.claim_batch(batch_size=10, worker_id="test-worker")
    db_session.commit()
    matching = [row for row in claimed if row.tenant_id == tenant_id]
    assert len(matching) == 1
    return matching[0]


def _add_reminder_rule(db_session, tenancy) -> None:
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


def _claim_reminder_row(db_session, tenant_id) -> NotificationOutbox:
    """The reminder's `available_at` is the rule's due time (appointment
    `starts_at` minus the offset) - genuinely in the future for any
    `minutes_ahead` window a test uses, so it is force-made immediately
    claimable first, exactly like the existing in-flight-race test's own
    `_build_in_flight_reminder` helper does."""
    reminder = db_session.execute(
        select(NotificationOutbox).where(
            NotificationOutbox.tenant_id == tenant_id,
            NotificationOutbox.event_type == "appointment.reminder_due",
            NotificationOutbox.status == OutboxStatus.PENDING,
        )
    ).scalar_one()
    db_session.execute(
        NotificationOutbox.__table__.update()
        .where(NotificationOutbox.id == reminder.id)
        .values(available_at=datetime.now(UTC) - timedelta(minutes=1))
    )
    db_session.commit()

    repo = NotificationOutboxRepository(db_session)
    claimed = repo.claim_batch(batch_size=10, worker_id="test-worker")
    db_session.commit()
    matching = [row for row in claimed if row.id == reminder.id]
    assert len(matching) == 1
    return matching[0]


def test_successful_dispatch_marks_message_sent_and_outbox_processed(
    client, db_session, calendar_tenancy
):
    tenancy = calendar_tenancy.tenancy
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=30).json()

    outbox = _claim_single_row(db_session, tenancy.tenant_a.id)
    transport = CaptureNotificationTransport()
    dispatch = NotificationDispatchService(db_session, get_settings(), transport)
    dispatch.process_claimed_row(outbox)

    refreshed_outbox = db_session.get(NotificationOutbox, outbox.id)
    assert refreshed_outbox.status == OutboxStatus.PROCESSED
    message = (
        db_session.query(NotificationMessage)
        .filter(NotificationMessage.outbox_id == outbox.id)
        .one()
    )
    assert message.status == MessageStatus.SENT
    assert message.sent_at is not None
    # The capture transport never records the destination or body.
    assert len(transport.sent) == 1
    assert "destination" not in transport.sent[0]
    assert "body" not in transport.sent[0]
    assert transport.sent[0]["message_id"] == message.id
    assert str(created["id"]) == str(outbox.aggregate_id)


def test_retryable_failure_schedules_retry_then_exhausts_to_failed(
    client, db_session, calendar_tenancy
):
    tenancy = calendar_tenancy.tenancy
    _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=45).json()

    outbox = _claim_single_row(db_session, tenancy.tenant_a.id)
    message = (
        db_session.query(NotificationMessage)
        .filter(NotificationMessage.outbox_id == outbox.id)
        .one()
    )
    transport = CaptureNotificationTransport()
    transport.force_outcome(
        message.id,
        TransportResult(
            success=False, provider_message_id=None, retryable=True, error_code="temp_unavailable"
        ),
    )
    settings = get_settings()
    dispatch = NotificationDispatchService(db_session, settings, transport)
    dispatch.process_claimed_row(outbox)

    refreshed_outbox = db_session.get(NotificationOutbox, outbox.id)
    db_session.refresh(message)
    assert refreshed_outbox.status == OutboxStatus.PENDING  # scheduled for retry
    assert refreshed_outbox.attempt_count == 1
    assert message.status == MessageStatus.RETRY_SCHEDULED

    # Exhaust the remaining attempts (max_retry_attempts default = 5).
    for _ in range(refreshed_outbox.max_attempts - 1):
        repo = NotificationOutboxRepository(db_session)
        db_session.execute(
            NotificationOutbox.__table__.update()
            .where(NotificationOutbox.id == outbox.id)
            .values(status=OutboxStatus.PROCESSING, available_at=datetime.now(UTC))
        )
        db_session.commit()
        current = repo.get_by_id(tenancy.tenant_a.id, outbox.id)
        dispatch.process_claimed_row(current)

    final_outbox = db_session.get(NotificationOutbox, outbox.id)
    db_session.refresh(message)
    assert final_outbox.status == OutboxStatus.FAILED
    assert message.status == MessageStatus.FAILED
    assert final_outbox.attempt_count == final_outbox.max_attempts


def test_permanent_failure_is_terminal_on_first_attempt(client, db_session, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=50).json()

    outbox = _claim_single_row(db_session, tenancy.tenant_a.id)
    message = (
        db_session.query(NotificationMessage)
        .filter(NotificationMessage.outbox_id == outbox.id)
        .one()
    )
    transport = CaptureNotificationTransport()
    transport.force_outcome(
        message.id,
        TransportResult(
            success=False, provider_message_id=None, retryable=False, error_code="invalid_address"
        ),
    )
    dispatch = NotificationDispatchService(db_session, get_settings(), transport)
    dispatch.process_claimed_row(outbox)

    refreshed_outbox = db_session.get(NotificationOutbox, outbox.id)
    db_session.refresh(message)
    assert refreshed_outbox.status == OutboxStatus.FAILED
    assert refreshed_outbox.attempt_count == 1  # never retried despite attempts remaining
    assert message.status == MessageStatus.FAILED


def test_claimed_then_cancelled_appointment_is_skipped_not_sent(
    client, db_session, calendar_tenancy
):
    """The worker re-checks the appointment's CURRENT status immediately
    before any transport call - if it has been cancelled since the row
    was claimed, the message is marked SKIPPED and the transport is
    NEVER called (see "Due-time races")."""
    tenancy = calendar_tenancy.tenancy
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=55).json()

    outbox = _claim_single_row(db_session, tenancy.tenant_a.id)

    # Simulate the residual race window: the appointment is cancelled
    # directly at the DB level (representing a cancel() call whose own
    # outbox-cancellation pass ran before this particular row existed, or
    # raced with this exact claim) WITHOUT touching the already-claimed
    # outbox row - this isolates the dispatch service's own eligibility
    # re-check from the separate cancel_pending_for_aggregate() mechanism.
    db_session.execute(
        Appointment.__table__.update()
        .where(Appointment.id == created["id"])
        .values(status=AppointmentStatus.CANCELLED)
    )
    db_session.commit()

    transport = CaptureNotificationTransport()
    dispatch = NotificationDispatchService(db_session, get_settings(), transport)
    dispatch.process_claimed_row(outbox)

    message = (
        db_session.query(NotificationMessage)
        .filter(NotificationMessage.outbox_id == outbox.id)
        .one()
    )
    refreshed_outbox = db_session.get(NotificationOutbox, outbox.id)
    assert message.status == MessageStatus.SKIPPED
    assert refreshed_outbox.status == OutboxStatus.PROCESSED
    assert transport.sent == []  # never called the transport at all


def test_claimed_reminder_with_unchanged_version_and_start_still_sends(
    client, db_session, calendar_tenancy
):
    """Regression: the new stale-reminder eligibility check must not
    skip a reminder whose appointment version/starts_at are unchanged
    since materialization - it still sends exactly once (see Codex HIGH
    finding at backend/app/repositories/notification_outbox.py:188)."""
    tenancy = calendar_tenancy.tenancy
    _add_reminder_rule(db_session, tenancy)
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=90).json()
    client.post(
        f"{APPOINTMENTS_URL}/{created['id']}/confirm",
        json={"expected_version": created["version"]},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )

    reminder_outbox = _claim_reminder_row(db_session, tenancy.tenant_a.id)
    transport = CaptureNotificationTransport()
    dispatch = NotificationDispatchService(db_session, get_settings(), transport)
    dispatch.process_claimed_row(reminder_outbox)

    message = db_session.execute(
        select(NotificationMessage).where(NotificationMessage.outbox_id == reminder_outbox.id)
    ).scalar_one()
    refreshed_outbox = db_session.get(NotificationOutbox, reminder_outbox.id)
    assert message.status == MessageStatus.SENT
    assert message.sent_at is not None
    assert refreshed_outbox.status == OutboxStatus.PROCESSED
    assert len(transport.sent) == 1


def test_stale_retry_scheduled_reminder_becomes_skipped_after_reschedule(
    client, db_session, calendar_tenancy
):
    """A reminder that already failed once (RETRY_SCHEDULED, attempt 1)
    is re-claimed by the worker for its second attempt (outbox ->
    PROCESSING) at the exact moment the appointment is rescheduled - the
    lifecycle-triggered bulk invalidation deliberately leaves a
    PROCESSING row untouched (see cancel_pending_reminders_for_aggregate),
    so the second dispatch attempt's OWN final eligibility re-check must
    catch the version/starts_at mismatch and resolve to SKIPPED, never
    retried a third time and never SENT."""
    tenancy = calendar_tenancy.tenancy
    _add_reminder_rule(db_session, tenancy)
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=90).json()
    confirm = client.post(
        f"{APPOINTMENTS_URL}/{created['id']}/confirm",
        json={"expected_version": created["version"]},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    confirmed_version = confirm.json()["version"]

    reminder_outbox = _claim_reminder_row(db_session, tenancy.tenant_a.id)
    message = db_session.execute(
        select(NotificationMessage).where(NotificationMessage.outbox_id == reminder_outbox.id)
    ).scalar_one()
    transport = CaptureNotificationTransport()
    transport.force_outcome(
        message.id,
        TransportResult(
            success=False, provider_message_id=None, retryable=True, error_code="temp_unavailable"
        ),
    )
    dispatch = NotificationDispatchService(db_session, get_settings(), transport)
    dispatch.process_claimed_row(reminder_outbox)
    db_session.refresh(reminder_outbox)
    assert reminder_outbox.status == OutboxStatus.PENDING  # scheduled for retry
    assert reminder_outbox.attempt_count == 1

    # Make the retry immediately claimable, then genuinely re-claim it -
    # this is the worker's own second attempt, now PROCESSING again.
    db_session.execute(
        NotificationOutbox.__table__.update()
        .where(NotificationOutbox.id == reminder_outbox.id)
        .values(available_at=datetime.now(UTC) - timedelta(minutes=1))
    )
    db_session.commit()
    reclaimed = _claim_reminder_row(db_session, tenancy.tenant_a.id)
    assert reclaimed.id == reminder_outbox.id

    # The appointment is rescheduled while this second claim is in
    # flight - the bulk invalidation cannot touch this PROCESSING row.
    new_start = datetime.now(UTC) + timedelta(minutes=200)
    new_end = new_start + timedelta(minutes=30)
    response = client.post(
        f"{APPOINTMENTS_URL}/{created['id']}/reschedule",
        json={
            "expected_version": confirmed_version,
            "starts_at": new_start.isoformat(),
            "ends_at": new_end.isoformat(),
        },
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200
    db_session.refresh(reminder_outbox)
    assert reminder_outbox.status == OutboxStatus.PROCESSING  # untouched by the reschedule

    fresh_transport = CaptureNotificationTransport()
    dispatch2 = NotificationDispatchService(db_session, get_settings(), fresh_transport)
    dispatch2.process_claimed_row(reclaimed)

    db_session.refresh(message)
    final_outbox = db_session.get(NotificationOutbox, reminder_outbox.id)
    assert message.status == MessageStatus.SKIPPED
    assert message.sent_at is None
    assert final_outbox.status == OutboxStatus.PROCESSED
    assert fresh_transport.sent == []  # never retried into a real send
