"""Codex repair (MEDIUM, second/final attempt, reported against MED-007
HEAD 1cf7fd9758bb4d0f2b0c2ff668270730a60a3f29): a reminder claimed by the
worker (outbox -> PROCESSING, message -> SENDING) at the exact moment a
reschedule/complete/no_show fires must be left completely untouched by
the lifecycle-triggered bulk reminder invalidation - never flipped to
CANCELLED, which would otherwise be silently overwritten by the worker's
own in-flight completion moments later, producing a contradictory,
race-dependent history.

Real, separate-connection `FOR UPDATE SKIP LOCKED` claim-safety is already
proven generically (never claimed twice, claim vs. cancellation) by
test_notification_outbox_concurrency.py / test_notification_worker_
concurrency.py / test_notification_dispatch_service.py - this file proves
the STATE-CONSISTENCY invariant the Codex finding actually flagged
(bulk invalidation must never touch an in-flight SENDING message), using
the real NotificationOutboxRepository.claim_batch / NotificationDispatch
Service code paths against the disposable database, single-connection
(the same shared db_session the API test client itself uses) - the
in-flight window this test recreates is real production state (claim
committed, SENDING set, transport call not yet returned), not a
sequential simulation of an unrelated mechanism."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.models.notification_message import MessageStatus, NotificationMessage
from app.models.notification_outbox import NotificationOutbox, OutboxStatus
from app.models.reminder_rule import AppointmentReminderRule
from app.repositories.notification_outbox import NotificationOutboxRepository
from app.services.notification_dispatch_service import NotificationDispatchService
from app.services.notification_management_service import NotificationManagementService
from app.services.notification_transport import CaptureNotificationTransport
from tests.integration.conftest import dev_headers
from tests.integration.test_appointments_api import _create
from tests.integration.test_notification_cancel_scoping import _context
from tests.integration.test_notification_lifecycle_invalidation_scope import (
    _backdate_appointment_start,
)

pytestmark = pytest.mark.integration

APPOINTMENTS_URL = "/api/v1/appointments"


def _build_in_flight_reminder(client, db_session, calendar_tenancy):
    """Appointment with a pending reminder that a worker has genuinely
    claimed (real `claim_batch`) and begun sending (message -> SENDING,
    matching NotificationDispatchService.process_claimed_row's own
    intermediate state right before its transport call returns)."""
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
    confirmed = confirm.json()

    reminder_message = db_session.execute(
        select(NotificationMessage).where(
            NotificationMessage.appointment_id == created["id"],
            NotificationMessage.event_type == "appointment.reminder_due",
        )
    ).scalar_one()
    reminder_outbox_id = reminder_message.outbox_id

    # Make the reminder immediately due, then genuinely claim it via the
    # real SKIP LOCKED claim query - status -> PROCESSING.
    db_session.execute(
        NotificationOutbox.__table__.update()
        .where(NotificationOutbox.id == reminder_outbox_id)
        .values(available_at=datetime.now(UTC) - timedelta(minutes=1))
    )
    db_session.commit()
    claimed = NotificationOutboxRepository(db_session).claim_batch(
        batch_size=10, worker_id="race-test-worker"
    )
    db_session.commit()
    claimed_ids = {row.id for row in claimed}
    assert reminder_outbox_id in claimed_ids

    # Advance the message to SENDING - the exact intermediate state
    # NotificationDispatchService.process_claimed_row itself sets
    # immediately before calling the transport, and holds for the
    # duration of that (potentially slow) call.
    db_session.execute(
        NotificationMessage.__table__.update()
        .where(NotificationMessage.id == reminder_message.id)
        .values(status=MessageStatus.SENDING)
    )
    db_session.commit()

    return created["id"], confirmed["version"], reminder_outbox_id, reminder_message.id


def _finish_the_send(db_session, outbox_id) -> NotificationMessage:
    """Simulates the worker's original claim resuming and completing -
    the outbox row is still PROCESSING (untouched by the lifecycle op),
    so the same dispatch code path can finish normally."""
    outbox = db_session.get(NotificationOutbox, outbox_id)
    db_session.refresh(outbox)
    transport = CaptureNotificationTransport()
    dispatch = NotificationDispatchService(db_session, get_settings(), transport)
    dispatch.process_claimed_row(outbox)
    return db_session.execute(
        select(NotificationMessage).where(NotificationMessage.outbox_id == outbox_id)
    ).scalar_one()


def test_reschedule_never_cancels_an_in_flight_reminder(client, db_session, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    appointment_id, version, outbox_id, message_id = _build_in_flight_reminder(
        client, db_session, calendar_tenancy
    )

    new_start = datetime.now(UTC) + timedelta(minutes=200)
    new_end = new_start + timedelta(minutes=30)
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

    message = db_session.get(NotificationMessage, message_id)
    db_session.refresh(message)
    assert message.status == MessageStatus.SENDING  # completely untouched
    assert message.cancelled_at is None
    outbox = db_session.get(NotificationOutbox, outbox_id)
    db_session.refresh(outbox)
    assert outbox.status == OutboxStatus.PROCESSING  # also untouched

    # The worker's own claim can still resume and finish normally - no
    # invalid-transition error, ends in a real terminal status.
    finished = _finish_the_send(db_session, outbox_id)
    assert finished.status == MessageStatus.SENT


def test_complete_never_cancels_an_in_flight_reminder(client, db_session, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    appointment_id, version, outbox_id, message_id = _build_in_flight_reminder(
        client, db_session, calendar_tenancy
    )
    _backdate_appointment_start(db_session, appointment_id)

    response = client.post(
        f"{APPOINTMENTS_URL}/{appointment_id}/complete",
        json={"expected_version": version},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200

    message = db_session.get(NotificationMessage, message_id)
    db_session.refresh(message)
    assert message.status == MessageStatus.SENDING
    assert message.cancelled_at is None

    # The appointment is now COMPLETED, so the worker's own eligibility
    # re-check (see NotificationDispatchService._is_still_eligible) - a
    # SEPARATE, deliberate mechanism from this bulk-invalidation fix -
    # correctly marks it SKIPPED rather than sending a reminder for an
    # appointment that already happened. This is a real, designed
    # terminal outcome, never an invalid-transition error/exception.
    finished = _finish_the_send(db_session, outbox_id)
    assert finished.status == MessageStatus.SKIPPED


def test_no_show_never_cancels_an_in_flight_reminder(client, db_session, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    appointment_id, version, outbox_id, message_id = _build_in_flight_reminder(
        client, db_session, calendar_tenancy
    )
    _backdate_appointment_start(db_session, appointment_id)

    response = client.post(
        f"{APPOINTMENTS_URL}/{appointment_id}/no-show",
        json={"expected_version": version},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200

    message = db_session.get(NotificationMessage, message_id)
    db_session.refresh(message)
    assert message.status == MessageStatus.SENDING
    assert message.cancelled_at is None

    finished = _finish_the_send(db_session, outbox_id)
    assert finished.status == MessageStatus.SKIPPED


def test_manual_cancel_still_rejects_sending_message(client, db_session, calendar_tenancy):
    """Regression: the per-message manual cancel path
    (`cancel_queued_message`) must still reject a `SENDING` message
    exactly as before this repair - unaffected by the bulk-path fix."""
    tenancy = calendar_tenancy.tenancy
    _appointment_id, _version, _outbox_id, message_id = _build_in_flight_reminder(
        client, db_session, calendar_tenancy
    )
    from app.core.errors import NotificationConflictError

    service = NotificationManagementService(db_session, get_settings())
    with pytest.raises(NotificationConflictError):
        service.cancel_queued_message(_context(tenancy), message_id)
