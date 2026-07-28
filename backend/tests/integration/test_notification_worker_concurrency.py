"""Real-concurrency proof at the WORKER/dispatch level (two full
`NotificationWorkerService` instances, each with its own session factory
and transport, driven from separate threads) - complements the lower-
level `FOR UPDATE SKIP LOCKED` proof in
test_notification_outbox_concurrency.py by proving the invariant that
actually matters end-to-end: no message is ever sent twice, even under
real concurrent claim cycles against the same disposable Postgres
container."""

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import get_settings, resolve_notification_destination_keys
from app.core.identifier_encryption import encrypt_identifier
from app.models.notification_common import NotificationChannel
from app.models.notification_message import MessageStatus, NotificationMessage
from app.models.notification_outbox import NotificationOutbox, OutboxStatus
from app.models.tenant import Tenant, TenantStatus
from app.services.notification_transport import CaptureNotificationTransport
from app.services.notification_worker_service import NotificationWorkerService

pytestmark = pytest.mark.integration

_ROW_COUNT = 20


def _make_tenant(db_engine) -> uuid.UUID:
    session = Session(bind=db_engine)
    try:
        tenant = Tenant(
            name="Worker Concurrency Tenant",
            slug=f"worker-conc-{uuid.uuid4().hex[:8]}",
            status=TenantStatus.ACTIVE,
        )
        session.add(tenant)
        session.commit()
        return tenant.id
    finally:
        session.close()


def _make_pending_rows_with_messages(
    db_engine, tenant_id: uuid.UUID, count: int
) -> list[uuid.UUID]:
    """`aggregate_type="manual_test"` (never "appointment") deliberately -
    the dispatch service's eligibility re-check only looks up an
    appointment for `aggregate_type == "appointment"`; this test isolates
    the WORKER's claim/dispatch safety from that separate concern (already
    covered by test_notification_dispatch_service.py)."""
    session = Session(bind=db_engine)
    message_ids: list[uuid.UUID] = []
    encryption_key, key_id, _hmac_key = resolve_notification_destination_keys(get_settings())
    aad = f"notification-destination|{tenant_id}|email".encode()
    ciphertext = encrypt_identifier(
        "worker-concurrency-test@example.invalid", key=encryption_key, key_id=key_id, aad=aad
    )
    try:
        for i in range(count):
            outbox = NotificationOutbox(
                tenant_id=tenant_id,
                aggregate_type="manual_test",
                aggregate_id=uuid.uuid4(),
                event_type="appointment.created",
                idempotency_key=f"{tenant_id}:{uuid.uuid4()}:{i}",
                payload={},
                status=OutboxStatus.PENDING,
                available_at=datetime.now(UTC) - timedelta(minutes=1),
                attempt_count=0,
                max_attempts=5,
            )
            session.add(outbox)
            session.flush()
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
            session.add(message)
            session.flush()
            message_ids.append(message.id)
        session.commit()
        return message_ids
    finally:
        session.close()


def _cleanup(db_engine, tenant_id: uuid.UUID) -> None:
    session = Session(bind=db_engine)
    try:
        session.execute(
            text("DELETE FROM notification_delivery_attempts WHERE tenant_id = :tid"),
            {"tid": str(tenant_id)},
        )
        session.execute(
            text("DELETE FROM notification_messages WHERE tenant_id = :tid"),
            {"tid": str(tenant_id)},
        )
        session.execute(
            text("DELETE FROM notification_outbox WHERE tenant_id = :tid"), {"tid": str(tenant_id)}
        )
        session.execute(text("DELETE FROM tenants WHERE id = :tid"), {"tid": str(tenant_id)})
        session.commit()
    finally:
        session.close()


def test_two_workers_never_double_send_the_same_message(db_engine):
    tenant_id = _make_tenant(db_engine)
    message_ids = set(_make_pending_rows_with_messages(db_engine, tenant_id, _ROW_COUNT))

    settings = get_settings()
    transport_a = CaptureNotificationTransport()
    transport_b = CaptureNotificationTransport()
    worker_a = NotificationWorkerService(
        lambda: Session(bind=db_engine), settings, transport_a, worker_id="worker-a", batch_size=3
    )
    worker_b = NotificationWorkerService(
        lambda: Session(bind=db_engine), settings, transport_b, worker_id="worker-b", batch_size=3
    )
    errors: list[Exception] = []

    def _drain(worker: NotificationWorkerService) -> None:
        try:
            # Keep claiming until nothing is left due - real network
            # round-trips to Postgres release the GIL between calls, so
            # the two threads genuinely interleave their claim attempts
            # against the same rows.
            for _ in range(_ROW_COUNT):
                claimed = worker.run_claim_cycle()
                if claimed == 0:
                    break
        except Exception as exc:  # pragma: no cover - surfaced via `errors`
            errors.append(exc)

    try:
        thread_a = threading.Thread(target=_drain, args=(worker_a,))
        thread_b = threading.Thread(target=_drain, args=(worker_b,))
        thread_a.start()
        thread_b.start()
        thread_a.join(timeout=60)
        thread_b.join(timeout=60)

        assert not errors
        sent_a = {entry["message_id"] for entry in transport_a.sent}
        sent_b = {entry["message_id"] for entry in transport_b.sent}
        # No message was ever sent by both workers.
        assert sent_a.isdisjoint(sent_b)
        # Every message was sent by exactly one worker - none lost, none
        # duplicated.
        assert sent_a | sent_b == message_ids

        verify_session = Session(bind=db_engine)
        try:
            statuses = (
                verify_session.query(NotificationMessage.status)
                .filter(NotificationMessage.tenant_id == tenant_id)
                .all()
            )
            assert all(status == MessageStatus.SENT for (status,) in statuses)
            assert len(statuses) == _ROW_COUNT
        finally:
            verify_session.close()
    finally:
        _cleanup(db_engine, tenant_id)
