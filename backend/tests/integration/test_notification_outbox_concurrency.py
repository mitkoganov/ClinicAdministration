"""Real-concurrency proof for MED-007's outbox claim query - two
independent DB connections/threads, never a sequential simulation
(mirrors test_patient_concurrency.py's established shape exactly). This
is the first use of `FOR UPDATE SKIP LOCKED` in this codebase - see
app.repositories.notification_outbox.NotificationOutboxRepository
.claim_batch and tasks/current/task.md "Claiming and lease recovery"."""

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.notification_outbox import NotificationOutbox, OutboxStatus
from app.models.tenant import Tenant, TenantStatus
from app.repositories.notification_outbox import NotificationOutboxRepository

pytestmark = pytest.mark.integration


def _make_tenant(db_engine) -> uuid.UUID:
    session = Session(bind=db_engine)
    try:
        tenant = Tenant(
            name="Outbox Concurrency Tenant",
            slug=f"outbox-conc-{uuid.uuid4().hex[:8]}",
            status=TenantStatus.ACTIVE,
        )
        session.add(tenant)
        session.commit()
        return tenant.id
    finally:
        session.close()


def _make_pending_rows(db_engine, tenant_id: uuid.UUID, count: int) -> list[uuid.UUID]:
    session = Session(bind=db_engine)
    ids: list[uuid.UUID] = []
    try:
        for i in range(count):
            row = NotificationOutbox(
                tenant_id=tenant_id,
                aggregate_type="appointment",
                aggregate_id=uuid.uuid4(),
                event_type="appointment.created",
                idempotency_key=f"{tenant_id}:{uuid.uuid4()}:{i}",
                payload={},
                status=OutboxStatus.PENDING,
                available_at=datetime.now(UTC) - timedelta(minutes=1),
                attempt_count=0,
                max_attempts=5,
            )
            session.add(row)
            session.flush()
            ids.append(row.id)
        session.commit()
        return ids
    finally:
        session.close()


def _cleanup(db_engine, tenant_id: uuid.UUID) -> None:
    session = Session(bind=db_engine)
    try:
        session.execute(
            text("DELETE FROM notification_outbox WHERE tenant_id = :tid"), {"tid": str(tenant_id)}
        )
        session.execute(text("DELETE FROM tenants WHERE id = :tid"), {"tid": str(tenant_id)})
        session.commit()
    finally:
        session.close()


def test_two_workers_claiming_concurrently_never_overlap(db_engine):
    tenant_id = _make_tenant(db_engine)
    row_ids = set(_make_pending_rows(db_engine, tenant_id, count=4))

    claimed_by_a: list[uuid.UUID] = []
    claimed_by_b: list[uuid.UUID] = []
    errors: list[Exception] = []
    a_claimed_event = threading.Event()
    b_done_event = threading.Event()

    session_a = Session(bind=db_engine)

    def _worker_a() -> None:
        try:
            repo = NotificationOutboxRepository(session_a)
            claimed = repo.claim_batch(batch_size=2, worker_id="worker-a")
            claimed_by_a.extend(row.id for row in claimed)
            # Deliberately hold the transaction open (no commit yet) so
            # the claimed rows stay locked at the DB level while worker B
            # runs its own claim concurrently.
            a_claimed_event.set()
            b_done_event.wait(timeout=30)
            session_a.commit()
        except Exception as exc:  # pragma: no cover - surfaced via `errors`
            errors.append(exc)
        finally:
            session_a.close()

    def _worker_b() -> None:
        session_b = Session(bind=db_engine)
        try:
            a_claimed_event.wait(timeout=30)
            repo = NotificationOutboxRepository(session_b)
            claimed = repo.claim_batch(batch_size=4, worker_id="worker-b")
            claimed_by_b.extend(row.id for row in claimed)
            session_b.commit()
        except Exception as exc:  # pragma: no cover
            errors.append(exc)
        finally:
            b_done_event.set()
            session_b.close()

    try:
        thread_a = threading.Thread(target=_worker_a)
        thread_b = threading.Thread(target=_worker_b)
        thread_a.start()
        thread_b.start()
        thread_a.join(timeout=30)
        thread_b.join(timeout=30)

        assert not errors
        assert len(claimed_by_a) == 2
        # SKIP LOCKED means worker B's claim query never blocks on
        # worker A's still-uncommitted locked rows - it simply skips
        # them and claims the remaining ones instead.
        assert set(claimed_by_a).isdisjoint(claimed_by_b)
        assert set(claimed_by_a) | set(claimed_by_b) == row_ids
    finally:
        _cleanup(db_engine, tenant_id)


def test_stale_lease_recovery_resets_status_without_touching_attempt_count(db_engine):
    tenant_id = _make_tenant(db_engine)
    session = Session(bind=db_engine)
    try:
        row = NotificationOutbox(
            tenant_id=tenant_id,
            aggregate_type="appointment",
            aggregate_id=uuid.uuid4(),
            event_type="appointment.created",
            idempotency_key=f"{tenant_id}:{uuid.uuid4()}:stale",
            payload={},
            status=OutboxStatus.PROCESSING,
            available_at=datetime.now(UTC) - timedelta(minutes=10),
            attempt_count=3,
            max_attempts=5,
            locked_by="crashed-worker",
        )
        session.add(row)
        session.commit()
        row_id = row.id
        # Simulate a crashed worker: locked_at far in the past, well
        # beyond STALE_LEASE_MINUTES.
        session.execute(
            text(
                "UPDATE notification_outbox SET locked_at = now() - interval '30 minutes' "
                "WHERE id = :id"
            ),
            {"id": str(row_id)},
        )
        session.commit()

        repo = NotificationOutboxRepository(session)
        recovered = repo.recover_stale_leases(stale_lease_minutes=5)
        session.commit()

        assert len(recovered) == 1
        assert recovered[0].id == row_id
        assert recovered[0].status == OutboxStatus.PENDING
        assert recovered[0].locked_at is None
        assert recovered[0].locked_by is None
        assert recovered[0].attempt_count == 3  # never reset
    finally:
        session.close()
        _cleanup(db_engine, tenant_id)
