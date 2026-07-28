"""MED-007: proves the outbox/message insert is atomic with the
AppointmentService mutation it is attached to, and that the enqueued
message's destination is genuinely encrypted (never plaintext) while
still decrypting back to the original value with the dedicated
notification-destination key pair - never the patient-identifier keys."""

import pytest
from sqlalchemy import select

from app.core.config import get_settings, resolve_notification_destination_keys
from app.core.identifier_encryption import decrypt_identifier
from app.models.notification_message import MessageStatus, NotificationMessage
from app.models.notification_outbox import NotificationOutbox, OutboxStatus
from tests.integration.conftest import dev_headers
from tests.integration.test_appointments_api import _create, _create_payload

pytestmark = pytest.mark.integration

APPOINTMENTS_URL = "/api/v1/appointments"


def test_create_enqueues_exactly_one_outbox_row_and_message(client, db_session, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    response = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=30)
    assert response.status_code == 200
    appointment_id = response.json()["id"]

    outbox_rows = (
        db_session.execute(
            select(NotificationOutbox).where(
                NotificationOutbox.aggregate_id == appointment_id,
                NotificationOutbox.event_type == "appointment.created",
            )
        )
        .scalars()
        .all()
    )
    assert len(outbox_rows) == 1
    outbox = outbox_rows[0]
    assert outbox.status == OutboxStatus.PENDING
    assert outbox.payload["appointment_id"] == str(appointment_id)
    # Never raw PII in the outbox payload.
    assert "patient_phone" not in outbox.payload
    assert "patient_email" not in outbox.payload

    messages = (
        db_session.execute(
            select(NotificationMessage).where(NotificationMessage.outbox_id == outbox.id)
        )
        .scalars()
        .all()
    )
    assert len(messages) == 1
    message = messages[0]
    assert message.status == MessageStatus.QUEUED
    assert message.channel.value == "email"
    # Destination is never stored in plaintext.
    assert "ivan@example.com" not in message.destination_ciphertext
    assert message.destination_masked != "ivan@example.com"
    assert message.destination_masked.endswith("m")  # last-4-visible masking

    # Decrypts back to the original destination using the DEDICATED
    # notification-destination key pair (never the patient-identifier
    # keys - see app.core.config.resolve_notification_destination_keys).
    settings = get_settings()
    encryption_key, key_id, _hmac_key = resolve_notification_destination_keys(settings)

    def _resolver(_key_id: int) -> bytes:
        return encryption_key

    plaintext = decrypt_identifier(
        message.destination_ciphertext,
        key_resolver=_resolver,
        aad=f"notification-destination|{tenancy.tenant_a.id}|email".encode(),
    )
    assert plaintext == "ivan@example.com"
    assert message.body_rendered  # rendered content persisted, non-empty


def test_failed_creation_enqueues_no_outbox_row(client, db_session, calendar_tenancy):
    """The overlap-conflict path rolls back the whole transaction - the
    outbox insert (which happens before the conflicting commit) must
    never survive that rollback (see "Atomic outbox enqueue")."""
    tenancy = calendar_tenancy.tenancy
    first = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=60)
    assert first.status_code == 200

    # Same provider/room/time window - triggers the exclusion-constraint
    # conflict path (409), never a successful creation.
    conflicting = client.post(
        APPOINTMENTS_URL,
        json=_create_payload(calendar_tenancy, minutes_ahead=60),
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert conflicting.status_code == 409

    outbox_rows = (
        db_session.execute(
            select(NotificationOutbox).where(NotificationOutbox.event_type == "appointment.created")
        )
        .scalars()
        .all()
    )
    # Every outbox row that DOES exist must belong to the first
    # (successful) appointment only - never a phantom row from the
    # rejected second attempt.
    first_id = first.json()["id"]
    assert all(str(row.aggregate_id) == first_id for row in outbox_rows)


def test_duplicate_confirm_retry_creates_exactly_one_outbox_row(
    client, db_session, calendar_tenancy
):
    """A retried API call at the SAME appointment version must not
    double-enqueue - the idempotency key is derived from
    (tenant, appointment, event_type, version), so calling confirm twice
    at version 1->2 only ever produces one appointment.confirmed row (the
    second call is rejected by the version check before any notification
    logic runs, since confirm() bumps the version on success)."""
    tenancy = calendar_tenancy.tenancy
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=90).json()

    confirm_body = {"expected_version": created["version"]}
    first = client.post(
        f"{APPOINTMENTS_URL}/{created['id']}/confirm",
        json=confirm_body,
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert first.status_code == 200

    # Retrying with the SAME stale expected_version is rejected as a
    # stale-version conflict, never a second confirmation notification.
    second = client.post(
        f"{APPOINTMENTS_URL}/{created['id']}/confirm",
        json=confirm_body,
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert second.status_code == 409

    outbox_rows = (
        db_session.execute(
            select(NotificationOutbox).where(
                NotificationOutbox.aggregate_id == created["id"],
                NotificationOutbox.event_type == "appointment.confirmed",
            )
        )
        .scalars()
        .all()
    )
    assert len(outbox_rows) == 1
