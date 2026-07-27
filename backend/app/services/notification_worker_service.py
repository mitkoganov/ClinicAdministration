"""The polling loop, batch management, stale-lease reconciliation, and
graceful shutdown - see tasks/current/task.md "Worker foundation" /
"Claiming and lease recovery". A DB-backed worker - no Redis/Celery/RQ/
ARQ dependency (PostgreSQL is the source of truth, matching the "Redis is
only ever an optional non-load-bearing optimization" principle already
established by app.core.rate_limit)."""

import logging
import socket
import uuid
from collections.abc import Callable

from sqlalchemy.orm import Session

from app.core.audit import AuditEvent, AuditOutcome, emit_audit_event
from app.core.config import Settings
from app.models.notification_outbox import STALE_LEASE_MINUTES
from app.repositories.notification_outbox import NotificationOutboxRepository
from app.services.notification_dispatch_service import NotificationDispatchService
from app.services.notification_transport import NotificationTransport

logger = logging.getLogger("notifications")

DEFAULT_WORKER_BATCH_SIZE = 20
DEFAULT_POLL_INTERVAL_SECONDS = 1.0
# Stale-lease reconciliation runs on a longer cadence than the main claim
# loop - once per N claim cycles, never on every cycle.
DEFAULT_RECONCILE_EVERY_N_CYCLES = 10


def default_worker_id() -> str:
    return f"{socket.gethostname()}:{uuid.uuid4().hex[:8]}"


class NotificationWorkerService:
    def __init__(
        self,
        session_factory: Callable[[], Session],
        settings: Settings,
        transport: NotificationTransport,
        *,
        worker_id: str | None = None,
        batch_size: int = DEFAULT_WORKER_BATCH_SIZE,
        reconcile_every_n_cycles: int = DEFAULT_RECONCILE_EVERY_N_CYCLES,
        stale_lease_minutes: int = STALE_LEASE_MINUTES,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._transport = transport
        self.worker_id = worker_id or default_worker_id()
        self.batch_size = batch_size
        self.reconcile_every_n_cycles = reconcile_every_n_cycles
        self.stale_lease_minutes = stale_lease_minutes
        self._shutdown_requested = False
        self._cycle_count = 0

    def request_shutdown(self) -> None:
        """Called from a SIGTERM handler - finishes the CURRENT batch,
        never claims a new one (see "Worker foundation")."""
        self._shutdown_requested = True

    @property
    def shutdown_requested(self) -> bool:
        return self._shutdown_requested

    def run_claim_cycle(self) -> int:
        """Claims and fully processes one batch. Returns the number of
        rows claimed (0 means nothing was due)."""
        db = self._session_factory()
        try:
            repo = NotificationOutboxRepository(db)
            claimed = repo.claim_batch(batch_size=self.batch_size, worker_id=self.worker_id)
            # Extract plain (tenant_id, id) pairs BEFORE commit/close - a
            # `commit()` expires ORM instance attributes by default, and
            # this session is about to be closed to release the SKIP
            # LOCKED row locks, so the ORM objects themselves must never
            # be touched again after this point.
            claimed_keys = [(row.tenant_id, row.id) for row in claimed]
            db.commit()  # persists PROCESSING + releases the SKIP LOCKED row locks
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

        for tenant_id, outbox_id in claimed_keys:
            row_db = self._session_factory()
            try:
                repo = NotificationOutboxRepository(row_db)
                current = repo.get_by_id(tenant_id, outbox_id)
                if current is None:  # pragma: no cover - defensive only
                    continue
                dispatch = NotificationDispatchService(row_db, self._settings, self._transport)
                dispatch.process_claimed_row(current)
            except Exception:
                row_db.rollback()
                logger.exception("Unhandled error processing outbox row %s", outbox_id)
            finally:
                row_db.close()

        self._cycle_count += 1
        if self._cycle_count % self.reconcile_every_n_cycles == 0:
            self.run_reconciliation_pass()
        return len(claimed_keys)

    def run_reconciliation_pass(self) -> int:
        """Resets any `PROCESSING` row whose lease has gone stale back to
        `PENDING` - `attempt_count` is never reset. Runs on a longer
        cadence than the main claim loop (see "Claiming and lease
        recovery")."""
        db = self._session_factory()
        try:
            repo = NotificationOutboxRepository(db)
            recovered = repo.recover_stale_leases(stale_lease_minutes=self.stale_lease_minutes)
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

        for row in recovered:
            emit_audit_event(
                AuditEvent(
                    event_type="notification.outbox_recovered",
                    actor_user_id=None,
                    target_resource_type="notification",
                    outcome=AuditOutcome.SUCCESS,
                    tenant_id=row.tenant_id,
                    target_resource_id=row.id,
                )
            )
        return len(recovered)
