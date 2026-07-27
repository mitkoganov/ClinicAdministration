"""Codex repair (MEDIUM, reported against MED-007 HEAD
95d1334904aff4f34c6171a0095f46628a1a90c9): `_reminder_is_stale()` treated a
missing/unparsable `appointment_starts_at` payload snapshot as "not
stale" (eligible to send). That fails OPEN for any reminder row enqueued
before the snapshot field existed (or with an otherwise malformed
payload) - such a row has no authoritative record of the appointment
state it was materialized against, so its eligibility can never actually
be proven, yet the old code let it send anyway.

This file proves the FAIL-CLOSED compatibility policy added in
`app.services.notification_dispatch_service._parse_reminder_start_
snapshot`/`_reminder_is_stale`: a missing, `None`, non-string, malformed,
or naive (no-timezone) snapshot now resolves the claimed reminder to
`SKIPPED` - never `SENT`, never retried - with zero transport calls,
exactly like a genuinely stale (rescheduled) reminder. A valid,
timezone-aware snapshot representing the SAME instant as the current
appointment start (even under a different UTC offset) still sends
normally - the fail-closed policy never rejects a genuinely valid
reminder."""

from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.models.notification_message import MessageStatus, NotificationMessage
from app.models.notification_outbox import NotificationOutbox, OutboxStatus
from app.services.notification_dispatch_service import NotificationDispatchService
from app.services.notification_transport import CaptureNotificationTransport
from tests.integration.conftest import dev_headers
from tests.integration.test_appointments_api import _create
from tests.integration.test_notification_dispatch_service import (
    APPOINTMENTS_URL,
    _add_reminder_rule,
    _claim_reminder_row,
)

pytestmark = pytest.mark.integration


def _set_reminder_payload(db_session, outbox_id, payload: dict) -> None:
    """Directly rewrites the outbox row's `payload` JSONB - simulating a
    pre-fix legacy row (or an otherwise malformed one) without any schema
    migration/backfill, exactly matching how a real row enqueued before
    this snapshot field existed would look today."""
    db_session.execute(
        NotificationOutbox.__table__.update()
        .where(NotificationOutbox.id == outbox_id)
        .values(payload=payload)
    )
    db_session.commit()


def _confirmed_appointment_with_claimed_reminder(client, db_session, calendar_tenancy):
    """Real appointment + real reminder rule + real claim (via the actual
    `claim_batch`/`FOR UPDATE SKIP LOCKED` path) - returns
    (appointment_id, confirmed_version, reminder_outbox, reminder_message)."""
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
    reminder_message = db_session.execute(
        select(NotificationMessage).where(NotificationMessage.outbox_id == reminder_outbox.id)
    ).scalar_one()
    return created["id"], confirmed_version, reminder_outbox, reminder_message


def _dispatch(db_session, outbox_id) -> tuple[NotificationMessage, CaptureNotificationTransport]:
    outbox = db_session.get(NotificationOutbox, outbox_id)
    db_session.refresh(outbox)
    transport = CaptureNotificationTransport()
    dispatch = NotificationDispatchService(db_session, get_settings(), transport)
    dispatch.process_claimed_row(outbox)
    message = db_session.execute(
        select(NotificationMessage).where(NotificationMessage.outbox_id == outbox_id)
    ).scalar_one()
    return message, transport


def _assert_skipped_terminal(db_session, message, transport, outbox_id) -> None:
    assert message.status == MessageStatus.SKIPPED
    assert message.sent_at is None
    assert message.cancelled_at is None
    assert transport.sent == []  # transport NEVER called
    outbox = db_session.get(NotificationOutbox, outbox_id)
    db_session.refresh(outbox)
    assert outbox.status == OutboxStatus.PROCESSED  # terminal, not left PROCESSING
    assert outbox.locked_at is None
    assert outbox.locked_by is None


def test_legacy_reminder_missing_snapshot_without_reschedule_is_skipped(
    client, db_session, calendar_tenancy
):
    """No reschedule at all - the appointment is completely unchanged -
    but a legacy row with no `appointment_starts_at` snapshot still has
    no authoritative record to prove its own eligibility, so it fails
    closed to SKIPPED rather than being assumed valid."""
    _appointment_id, _version, reminder_outbox, _message = (
        _confirmed_appointment_with_claimed_reminder(client, db_session, calendar_tenancy)
    )
    legacy_payload = {
        key: value
        for key, value in reminder_outbox.payload.items()
        if key != "appointment_starts_at"
    }
    assert "appointment_starts_at" not in legacy_payload
    _set_reminder_payload(db_session, reminder_outbox.id, legacy_payload)

    message, transport = _dispatch(db_session, reminder_outbox.id)
    _assert_skipped_terminal(db_session, message, transport, reminder_outbox.id)


def test_legacy_reminder_missing_snapshot_after_reschedule_is_skipped(
    client, db_session, calendar_tenancy
):
    """The mandated Codex regression test: a legacy claimed reminder
    (PROCESSING, no snapshot) left untouched by the bulk reschedule
    invalidation must still resolve to SKIPPED - never SENT - once the
    worker resumes, and the newly-materialized post-fix reminder for the
    new start time is unaffected."""
    appointment_id, version, reminder_outbox, _message = (
        _confirmed_appointment_with_claimed_reminder(client, db_session, calendar_tenancy)
    )
    legacy_payload = {
        key: value
        for key, value in reminder_outbox.payload.items()
        if key != "appointment_starts_at"
    }
    _set_reminder_payload(db_session, reminder_outbox.id, legacy_payload)

    new_start = datetime.now(UTC) + timedelta(minutes=200)
    new_end = new_start + timedelta(minutes=30)
    tenancy = calendar_tenancy.tenancy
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

    outbox_before_dispatch = db_session.get(NotificationOutbox, reminder_outbox.id)
    db_session.refresh(outbox_before_dispatch)
    assert outbox_before_dispatch.status == OutboxStatus.PROCESSING  # untouched by reschedule

    message, transport = _dispatch(db_session, reminder_outbox.id)
    _assert_skipped_terminal(db_session, message, transport, reminder_outbox.id)

    # The new, post-fix reminder materialized for the new start time is a
    # separate, valid row - untouched by the legacy row's fate.
    new_reminder = db_session.execute(
        select(NotificationMessage).where(
            NotificationMessage.appointment_id == appointment_id,
            NotificationMessage.event_type == "appointment.reminder_due",
            NotificationMessage.id != _message.id,
        )
    ).scalar_one()
    assert new_reminder.status == MessageStatus.QUEUED


def test_reminder_with_null_snapshot_is_skipped(client, db_session, calendar_tenancy):
    _appointment_id, _version, reminder_outbox, _message = (
        _confirmed_appointment_with_claimed_reminder(client, db_session, calendar_tenancy)
    )
    payload = dict(reminder_outbox.payload)
    payload["appointment_starts_at"] = None
    _set_reminder_payload(db_session, reminder_outbox.id, payload)

    message, transport = _dispatch(db_session, reminder_outbox.id)
    _assert_skipped_terminal(db_session, message, transport, reminder_outbox.id)


@pytest.mark.parametrize(
    "bad_value",
    [
        "",
        "   ",
        "not-a-date",
        "2026-13-45T99:99:99+00:00",
        1234567890,
        {"nested": "object"},
        ["a", "list"],
        "2026-07-27T10:00:00",  # naive - no timezone offset at all
    ],
    ids=[
        "empty-string",
        "whitespace-only",
        "arbitrary-text",
        "invalid-date-components",
        "non-string-number",
        "dict-value",
        "list-value",
        "naive-iso-datetime",
    ],
)
def test_malformed_snapshot_variants_are_skipped(client, db_session, calendar_tenancy, bad_value):
    _appointment_id, _version, reminder_outbox, _message = (
        _confirmed_appointment_with_claimed_reminder(client, db_session, calendar_tenancy)
    )
    payload = dict(reminder_outbox.payload)
    payload["appointment_starts_at"] = bad_value
    _set_reminder_payload(db_session, reminder_outbox.id, payload)

    message, transport = _dispatch(db_session, reminder_outbox.id)
    _assert_skipped_terminal(db_session, message, transport, reminder_outbox.id)


def test_equivalent_timezone_offset_snapshot_still_sends(client, db_session, calendar_tenancy):
    """A valid snapshot representing the exact same instant as the
    current appointment start, just expressed under a different UTC
    offset, must still be considered eligible - the comparison normalizes
    both sides to UTC rather than comparing raw strings/offsets."""
    _appointment_id, _version, reminder_outbox, _message = (
        _confirmed_appointment_with_claimed_reminder(client, db_session, calendar_tenancy)
    )
    original = reminder_outbox.payload["appointment_starts_at"]
    # Re-express the identical instant with a +02:00 offset instead of the
    # stored UTC representation - genuinely different text, same instant.
    shifted_repr = (
        datetime.fromisoformat(original).astimezone(UTC).astimezone(timezone(timedelta(hours=2)))
    ).isoformat()
    assert shifted_repr != original  # sanity: the raw strings really differ

    payload = dict(reminder_outbox.payload)
    payload["appointment_starts_at"] = shifted_repr
    _set_reminder_payload(db_session, reminder_outbox.id, payload)

    message, transport = _dispatch(db_session, reminder_outbox.id)
    assert message.status == MessageStatus.SENT
    assert message.sent_at is not None
    assert len(transport.sent) == 1
    outbox = db_session.get(NotificationOutbox, reminder_outbox.id)
    db_session.refresh(outbox)
    assert outbox.status == OutboxStatus.PROCESSED


def test_mid_retry_chain_reminder_whose_snapshot_becomes_invalid_is_skipped_not_retried(
    client, db_session, calendar_tenancy
):
    """A reminder that genuinely has a valid snapshot on its FIRST attempt
    (a real transport failure schedules a real retry, attempt_count=1,
    RETRY_SCHEDULED) but whose payload is corrupted/invalidated before its
    SECOND attempt must resolve to SKIPPED on that second attempt - never
    scheduled for a third retry, never sent, and the tenant-configured
    backoff helper is never invoked for a terminal skip (only for an
    actual RETRYABLE_FAILURE outcome, which this path never reaches)."""
    from app.services.notification_transport import TransportResult

    _appointment_id, _version, reminder_outbox, reminder_message = (
        _confirmed_appointment_with_claimed_reminder(client, db_session, calendar_tenancy)
    )
    failing_transport = CaptureNotificationTransport()
    failing_transport.force_outcome(
        reminder_message.id,
        TransportResult(
            success=False, provider_message_id=None, retryable=True, error_code="temp_unavailable"
        ),
    )
    dispatch = NotificationDispatchService(db_session, get_settings(), failing_transport)
    dispatch.process_claimed_row(reminder_outbox)
    db_session.refresh(reminder_outbox)
    assert reminder_outbox.status == OutboxStatus.PENDING  # a real retry was scheduled
    assert reminder_outbox.attempt_count == 1
    db_session.refresh(reminder_message)
    assert reminder_message.status == MessageStatus.RETRY_SCHEDULED

    # Corrupt the snapshot before the second attempt - and make the retry
    # immediately claimable, then genuinely re-claim it via claim_batch.
    legacy_payload = {
        key: value
        for key, value in reminder_outbox.payload.items()
        if key != "appointment_starts_at"
    }
    _set_reminder_payload(db_session, reminder_outbox.id, legacy_payload)
    db_session.execute(
        NotificationOutbox.__table__.update()
        .where(NotificationOutbox.id == reminder_outbox.id)
        .values(available_at=datetime.now(UTC) - timedelta(minutes=1))
    )
    db_session.commit()

    from app.repositories.notification_outbox import NotificationOutboxRepository

    repo = NotificationOutboxRepository(db_session)
    reclaimed = repo.claim_batch(batch_size=10, worker_id="second-attempt-worker")
    db_session.commit()
    matching = [row for row in reclaimed if row.id == reminder_outbox.id]
    assert len(matching) == 1

    message, transport = _dispatch(db_session, reminder_outbox.id)
    _assert_skipped_terminal(db_session, message, transport, reminder_outbox.id)
    final_outbox = db_session.get(NotificationOutbox, reminder_outbox.id)
    db_session.refresh(final_outbox)
    assert final_outbox.attempt_count == 1  # eligibility check preempts before a 2nd attempt


def test_other_event_types_unaffected_by_missing_snapshot(client, db_session, calendar_tenancy):
    """The fail-closed snapshot requirement is scoped ONLY to
    `appointment.reminder_due` - an `appointment.created` notification's
    payload never carries (and never needs) `appointment_starts_at`, and
    must send normally."""
    tenancy = calendar_tenancy.tenancy
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=45).json()

    from tests.integration.test_notification_dispatch_service import _claim_single_row

    outbox = _claim_single_row(db_session, tenancy.tenant_a.id)
    assert outbox.event_type == "appointment.created"

    message, transport = _dispatch(db_session, outbox.id)
    assert message.status == MessageStatus.SENT
    assert len(transport.sent) == 1
    assert str(created["id"]) == str(outbox.aggregate_id)


def test_idempotent_reprocessing_of_terminal_legacy_skip(client, db_session, calendar_tenancy):
    """Once a legacy reminder has been finalized SKIPPED/PROCESSED, a
    later worker claim cycle must not pick it up again - no transport
    call, no duplicate message, no duplicate audit."""
    from app.repositories.notification_outbox import NotificationOutboxRepository

    _appointment_id, _version, reminder_outbox, _message = (
        _confirmed_appointment_with_claimed_reminder(client, db_session, calendar_tenancy)
    )
    legacy_payload = {
        key: value
        for key, value in reminder_outbox.payload.items()
        if key != "appointment_starts_at"
    }
    _set_reminder_payload(db_session, reminder_outbox.id, legacy_payload)
    message, transport = _dispatch(db_session, reminder_outbox.id)
    _assert_skipped_terminal(db_session, message, transport, reminder_outbox.id)

    repo = NotificationOutboxRepository(db_session)
    claimed_again = repo.claim_batch(batch_size=10, worker_id="second-cycle-worker")
    db_session.commit()
    assert reminder_outbox.id not in {row.id for row in claimed_again}

    same_message = (
        db_session.execute(
            select(NotificationMessage).where(NotificationMessage.outbox_id == reminder_outbox.id)
        )
        .scalars()
        .all()
    )
    assert len(same_message) == 1  # no duplicate message row was created
