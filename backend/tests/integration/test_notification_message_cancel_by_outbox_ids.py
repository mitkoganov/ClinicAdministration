"""Codex repair (MEDIUM, second/final attempt, reported against MED-007
HEAD 1cf7fd9758bb4d0f2b0c2ff668270730a60a3f29):
`NotificationMessageRepository.cancel_by_outbox_ids()` must use an
EXPLICIT ALLOWLIST (`QUEUED`/`RETRY_SCHEDULED` only) - never negative
filtering - so an in-flight `SENDING` message (and every other
already-terminal status) is left completely untouched by this bulk
reminder-invalidation path, matching `cancel_queued_message()`'s
identical in-flight-is-non-cancelable rule for the per-message path."""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.orm import Session

from app.core.config import get_settings, resolve_notification_destination_keys
from app.core.identifier_encryption import encrypt_identifier
from app.models.notification_common import NotificationChannel
from app.models.notification_message import MessageStatus, NotificationMessage
from app.models.notification_outbox import NotificationOutbox, OutboxStatus
from app.repositories.notification_message import NotificationMessageRepository

pytestmark = pytest.mark.integration

_CANCELABLE_STATUSES = (MessageStatus.QUEUED, MessageStatus.RETRY_SCHEDULED)
_NON_CANCELABLE_STATUSES = (
    MessageStatus.SENDING,
    MessageStatus.SENT,
    MessageStatus.DELIVERED,
    MessageStatus.FAILED,
    MessageStatus.CANCELLED,
    MessageStatus.SKIPPED,
)


def _make_message(
    db_session: Session, tenant_id: uuid.UUID, status: MessageStatus
) -> tuple[NotificationOutbox, NotificationMessage]:
    encryption_key, key_id, _hmac_key = resolve_notification_destination_keys(get_settings())
    aad = f"notification-destination|{tenant_id}|email".encode()
    ciphertext = encrypt_identifier(
        "cancel-allowlist-test@example.invalid", key=encryption_key, key_id=key_id, aad=aad
    )
    outbox = NotificationOutbox(
        tenant_id=tenant_id,
        aggregate_type="appointment",
        aggregate_id=uuid.uuid4(),
        event_type="appointment.reminder_due",
        idempotency_key=f"{tenant_id}:{uuid.uuid4()}",
        payload={},
        status=OutboxStatus.PENDING,
        available_at=datetime.now(UTC),
        attempt_count=0,
        max_attempts=5,
    )
    db_session.add(outbox)
    db_session.flush()
    message = NotificationMessage(
        tenant_id=tenant_id,
        patient_id=None,
        appointment_id=None,
        outbox_id=outbox.id,
        channel=NotificationChannel.EMAIL,
        event_type="appointment.reminder_due",
        template_id=None,
        template_version=None,
        locale="bg-BG",
        destination_ciphertext=ciphertext,
        destination_masked="***@***",
        subject_rendered=None,
        body_rendered="test",
        status=status,
        idempotency_key=outbox.idempotency_key,
    )
    db_session.add(message)
    db_session.flush()
    db_session.commit()
    return outbox, message


@pytest.mark.parametrize("status", _CANCELABLE_STATUSES)
def test_cancelable_statuses_are_cancelled_with_cancelled_at_set(db_session, tenancy, status):
    outbox, message = _make_message(db_session, tenancy.tenant_a.id, status)
    NotificationMessageRepository(db_session).cancel_by_outbox_ids([outbox.id])
    db_session.commit()
    db_session.refresh(message)
    assert message.status == MessageStatus.CANCELLED
    assert message.cancelled_at is not None


@pytest.mark.parametrize("status", _NON_CANCELABLE_STATUSES)
def test_non_cancelable_statuses_are_left_completely_untouched(db_session, tenancy, status):
    outbox, message = _make_message(db_session, tenancy.tenant_a.id, status)
    NotificationMessageRepository(db_session).cancel_by_outbox_ids([outbox.id])
    db_session.commit()
    db_session.refresh(message)
    assert message.status == status  # never rewritten - not even to itself via a no-op write
    assert message.cancelled_at is None


def test_only_the_addressed_outbox_ids_are_affected(db_session, tenancy):
    """Scoping proof: passing outbox A's id must never touch outbox B's
    message, even when both are QUEUED and in the same tenant."""
    outbox_a, message_a = _make_message(db_session, tenancy.tenant_a.id, MessageStatus.QUEUED)
    outbox_b, message_b = _make_message(db_session, tenancy.tenant_a.id, MessageStatus.QUEUED)

    NotificationMessageRepository(db_session).cancel_by_outbox_ids([outbox_a.id])
    db_session.commit()
    db_session.refresh(message_a)
    db_session.refresh(message_b)

    assert message_a.status == MessageStatus.CANCELLED
    assert message_b.status == MessageStatus.QUEUED
    assert message_b.cancelled_at is None


def test_empty_outbox_id_list_is_a_no_op(db_session, tenancy):
    outbox, message = _make_message(db_session, tenancy.tenant_a.id, MessageStatus.QUEUED)
    NotificationMessageRepository(db_session).cancel_by_outbox_ids([])
    db_session.commit()
    db_session.refresh(message)
    assert message.status == MessageStatus.QUEUED
