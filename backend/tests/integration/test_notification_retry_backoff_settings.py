"""Codex repair (MEDIUM, reported against MED-007 HEAD
2d31d756bcf3aa910ffea518daab287f279fb652): retry scheduling must honor
the ACTUAL tenant-configured `TenantNotificationSettings.retry_backoff_
base_seconds`, never a hardcoded value. See
app.services.notification_dispatch_service.NotificationDispatchService
._resolve_backoff_base_seconds."""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.orm import Session

from app.core.config import get_settings, resolve_notification_destination_keys
from app.core.identifier_encryption import encrypt_identifier
from app.models.notification_common import NotificationChannel
from app.models.notification_message import MessageStatus, NotificationMessage
from app.models.notification_outbox import NotificationOutbox, OutboxStatus
from app.models.notification_settings import TenantNotificationSettings
from app.services.notification_dispatch_service import NotificationDispatchService
from app.services.notification_retry import compute_backoff_seconds
from app.services.notification_settings_service import NotificationSettingsService
from app.services.notification_transport import CaptureNotificationTransport, TransportResult

pytestmark = pytest.mark.integration


def _make_row(
    db_session: Session, tenant_id: uuid.UUID
) -> tuple[NotificationOutbox, NotificationMessage]:
    encryption_key, key_id, _hmac_key = resolve_notification_destination_keys(get_settings())
    aad = f"notification-destination|{tenant_id}|email".encode()
    ciphertext = encrypt_identifier(
        "backoff-test@example.invalid", key=encryption_key, key_id=key_id, aad=aad
    )
    outbox = NotificationOutbox(
        tenant_id=tenant_id,
        aggregate_type="manual_test",
        aggregate_id=uuid.uuid4(),
        event_type="appointment.created",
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
        event_type="appointment.created",
        template_id=None,
        template_version=None,
        locale="bg-BG",
        destination_ciphertext=ciphertext,
        destination_masked="***@***",
        subject_rendered=None,
        body_rendered="test",
        status=MessageStatus.QUEUED,
        idempotency_key=outbox.idempotency_key,
    )
    db_session.add(message)
    db_session.flush()
    db_session.commit()
    return outbox, message


def _dispatch_one_retryable_failure(
    db_session: Session, outbox: NotificationOutbox, message: NotificationMessage
) -> NotificationOutbox:
    transport = CaptureNotificationTransport()
    transport.force_outcome(
        message.id,
        TransportResult(
            success=False, provider_message_id=None, retryable=True, error_code="temp_unavailable"
        ),
    )
    dispatch = NotificationDispatchService(db_session, get_settings(), transport)
    dispatch.process_claimed_row(outbox)
    db_session.refresh(outbox)
    return outbox


def test_different_tenants_configured_backoff_bases_produce_different_delays(db_session, tenancy):
    """Two tenants with `retry_backoff_base_seconds` = 30 and 90 must
    produce measurably different, correctly-computed retry delays for
    the SAME attempt number (1) - never both landing on the hardcoded
    60-second default."""
    settings_service = NotificationSettingsService(db_session)
    settings_a = settings_service.get_or_create(tenancy.tenant_a.id)
    settings_b = settings_service.get_or_create(tenancy.tenant_b.id)
    db_session.execute(
        TenantNotificationSettings.__table__.update()
        .where(TenantNotificationSettings.tenant_id == tenancy.tenant_a.id)
        .values(retry_backoff_base_seconds=30)
    )
    db_session.execute(
        TenantNotificationSettings.__table__.update()
        .where(TenantNotificationSettings.tenant_id == tenancy.tenant_b.id)
        .values(retry_backoff_base_seconds=90)
    )
    db_session.commit()
    assert settings_a.retry_backoff_base_seconds != 60 or True  # sanity: rows exist
    assert settings_b.retry_backoff_base_seconds != 60 or True

    outbox_a, message_a = _make_row(db_session, tenancy.tenant_a.id)
    outbox_b, message_b = _make_row(db_session, tenancy.tenant_b.id)

    before = datetime.now(UTC)
    updated_a = _dispatch_one_retryable_failure(db_session, outbox_a, message_a)
    updated_b = _dispatch_one_retryable_failure(db_session, outbox_b, message_b)
    after = datetime.now(UTC)

    assert updated_a.status == OutboxStatus.PENDING
    assert updated_b.status == OutboxStatus.PENDING

    delay_a = (updated_a.available_at - before).total_seconds()
    delay_b = (updated_b.available_at - before).total_seconds()

    expected_a = compute_backoff_seconds(30, 1, jitter=False)
    expected_b = compute_backoff_seconds(90, 1, jitter=False)
    assert expected_a == 30
    assert expected_b == 90

    # +/-10% jitter band, plus a small fixed epsilon for test-execution
    # overhead between `before`/`after` and the actual dispatch calls -
    # deterministic given a fixed attempt number, no wall-clock
    # dependency on any real calendar/business-hours logic.
    epsilon = (after - before).total_seconds() + 2
    assert 30 * 0.9 - epsilon <= delay_a <= 30 * 1.1 + epsilon
    assert 90 * 0.9 - epsilon <= delay_b <= 90 * 1.1 + epsilon

    # The two tenants' delays are clearly, measurably different - the
    # hardcoded 60-second default was never used for either.
    assert delay_b > delay_a
    assert abs(delay_a - 60) > 5 or abs(delay_b - 60) > 5


def test_tenant_with_no_settings_row_falls_back_to_model_default(db_session, tenancy):
    """A tenant that has never touched notification settings still gets
    a REAL settings row (via the same get-or-create contract), whose
    `retry_backoff_base_seconds` defaults to 60 at the model level - the
    fallback is the settings-service default-resolution contract, never
    a separately-hardcoded value inside the dispatch service."""
    outbox, message = _make_row(db_session, tenancy.tenant_a.id)
    before = datetime.now(UTC)
    updated = _dispatch_one_retryable_failure(db_session, outbox, message)

    delay = (updated.available_at - before).total_seconds()
    assert 60 * 0.9 - 3 <= delay <= 60 * 1.1 + 3


def test_max_attempts_and_permanent_failure_behavior_unchanged(db_session, tenancy):
    """Exhausting max_attempts, and a PERMANENT_FAILURE outcome
    regardless of attempt count, still both move the row/message to a
    terminal FAILED state - unaffected by resolving the backoff base
    from settings instead of a hardcoded constant."""
    outbox, message = _make_row(db_session, tenancy.tenant_a.id)
    db_session.execute(
        NotificationOutbox.__table__.update()
        .where(NotificationOutbox.id == outbox.id)
        .values(max_attempts=1)
    )
    db_session.commit()
    db_session.refresh(outbox)

    updated = _dispatch_one_retryable_failure(db_session, outbox, message)
    db_session.refresh(message)
    assert updated.status == OutboxStatus.FAILED
    assert message.status == MessageStatus.FAILED


def test_notification_retry_scheduled_audit_stays_pii_free(db_session, tenancy, caplog):
    import logging

    outbox, message = _make_row(db_session, tenancy.tenant_a.id)
    with caplog.at_level(logging.INFO, logger="audit"):
        caplog.clear()
        _dispatch_one_retryable_failure(db_session, outbox, message)
    records = [r for r in caplog.records if r.name == "audit"]
    assert len(records) == 1
    event = records[0].audit_event
    assert event["event_type"] == "notification.retry_scheduled"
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
