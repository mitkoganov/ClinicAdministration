import uuid
from datetime import datetime

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.notification_outbox import STALE_LEASE_MINUTES, NotificationOutbox, OutboxStatus
from app.models.reminder_rule import REMINDER_EVENT_TYPE

# The first use of `FOR UPDATE SKIP LOCKED` in this codebase (extending,
# not contradicting, the existing plain-`FOR UPDATE` precedent in
# PatientRepository.get_by_id_for_update /
# MembershipRepository.lock_active_owner_ids) - see tasks/current/task.md
# "Claiming and lease recovery". Two workers can never claim the same row:
# a row already locked by another transaction is simply invisible to the
# second worker's claim query, rather than blocking on it.
_CLAIM_SELECT_SQL = text(
    """
    SELECT id FROM notification_outbox
    WHERE status = 'pending' AND available_at <= clock_timestamp()
    ORDER BY available_at ASC
    LIMIT :batch_size
    FOR UPDATE SKIP LOCKED
    """
)


class NotificationOutboxRepository:
    """Tenant-scoped, single-query lookups for ordinary reads; the claim
    and stale-lease-recovery queries below are the two exceptions that
    deliberately operate globally (across tenants) - the worker is a
    single global polling loop, per tasks/current/task.md "Worker
    foundation"."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def get_by_id(self, tenant_id: uuid.UUID, outbox_id: uuid.UUID) -> NotificationOutbox | None:
        stmt = select(NotificationOutbox).where(
            NotificationOutbox.tenant_id == tenant_id, NotificationOutbox.id == outbox_id
        )
        return self._db.execute(stmt).scalar_one_or_none()

    def get_by_idempotency_key(
        self, tenant_id: uuid.UUID, idempotency_key: str
    ) -> NotificationOutbox | None:
        stmt = select(NotificationOutbox).where(
            NotificationOutbox.tenant_id == tenant_id,
            NotificationOutbox.idempotency_key == idempotency_key,
        )
        return self._db.execute(stmt).scalar_one_or_none()

    def create(self, outbox: NotificationOutbox) -> NotificationOutbox:
        self._db.add(outbox)
        self._db.flush()
        return outbox

    def create_if_not_exists(self, outbox: NotificationOutbox) -> NotificationOutbox | None:
        """`INSERT ... ON CONFLICT (tenant_id, idempotency_key) DO
        NOTHING RETURNING *` - deliberately NOT insert-then-catch: this
        call happens inside the SAME transaction as the caller's business
        mutation (see "Atomic outbox enqueue"), so raising/catching an
        `IntegrityError` here would force a `rollback()` that also
        discards the not-yet-committed business mutation. The upsert
        avoids that entirely - a conflict resolves to `None` (already
        queued - the intended, safe outcome of a retried request) without
        ever touching transaction/session state."""
        stmt = (
            pg_insert(NotificationOutbox)
            .values(
                id=outbox.id if outbox.id is not None else uuid.uuid4(),
                tenant_id=outbox.tenant_id,
                aggregate_type=outbox.aggregate_type,
                aggregate_id=outbox.aggregate_id,
                event_type=outbox.event_type,
                idempotency_key=outbox.idempotency_key,
                payload=outbox.payload,
                status=outbox.status,
                available_at=outbox.available_at,
                attempt_count=outbox.attempt_count,
                max_attempts=outbox.max_attempts,
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "idempotency_key"])
            .returning(NotificationOutbox)
        )
        result = self._db.execute(stmt)
        row = result.scalar_one_or_none()
        self._db.flush()
        return row

    def claim_batch(self, *, batch_size: int, worker_id: str) -> list[NotificationOutbox]:
        """`SELECT ... FOR UPDATE SKIP LOCKED` followed by an atomic
        `UPDATE ... SET status='processing', locked_at=clock_timestamp(),
        locked_by=:worker_id WHERE id IN (:claimed_ids)` in the SAME
        transaction - the caller (NotificationWorkerService) commits (or
        rolls back) that transaction as a whole. Uses `clock_timestamp()`
        rather than `now()`/`transaction_timestamp()` deliberately: the
        latter is frozen at the enclosing transaction's start, which is
        wrong for a long-lived worker transaction (and, incidentally,
        also wrong under this test suite's SAVEPOINT-per-test isolation,
        where `now()` would never advance past the test's outer
        transaction start)."""
        claimed_ids = [
            row[0] for row in self._db.execute(_CLAIM_SELECT_SQL, {"batch_size": batch_size}).all()
        ]
        if not claimed_ids:
            return []
        stmt = (
            update(NotificationOutbox)
            .where(NotificationOutbox.id.in_(claimed_ids))
            .values(
                status=OutboxStatus.PROCESSING,
                locked_at=text("clock_timestamp()"),
                locked_by=worker_id,
            )
            .returning(NotificationOutbox)
        )
        result = self._db.execute(stmt)
        claimed = list(result.scalars().all())
        self._db.flush()
        return claimed

    def recover_stale_leases(
        self, *, stale_lease_minutes: int = STALE_LEASE_MINUTES
    ) -> list[NotificationOutbox]:
        """Resets `status`/`locked_at`/`locked_by` for any row whose
        `locked_at` is older than `stale_lease_minutes` - `attempt_count`
        is NEVER reset (a crashed attempt still counts toward the bound).
        Returns the recovered rows so the caller can emit a
        `notification.outbox_recovered` audit event without any PII (row
        id, tenant id, how long it was stuck)."""
        stmt = (
            update(NotificationOutbox)
            .where(
                NotificationOutbox.status == OutboxStatus.PROCESSING,
                NotificationOutbox.locked_at.is_not(None),
                NotificationOutbox.locked_at
                < text(f"clock_timestamp() - interval '{stale_lease_minutes} minutes'"),
            )
            .values(status=OutboxStatus.PENDING, locked_at=None, locked_by=None)
            .returning(NotificationOutbox)
        )
        result = self._db.execute(stmt)
        recovered = list(result.scalars().all())
        self._db.flush()
        return recovered

    def cancel_pending_for_aggregate(
        self, tenant_id: uuid.UUID, aggregate_type: str, aggregate_id: uuid.UUID
    ) -> list[NotificationOutbox]:
        """Marks every `PENDING`/`PROCESSING` outbox row for this
        aggregate `CANCELLED` - the BROAD, aggregate-wide invalidation
        used only by `AppointmentService.cancel()` (an appointment that
        will never happen at all - see "Reminder invalidation"). Never
        used by reschedule/complete/no_show, which use the narrower
        `cancel_pending_reminders_for_aggregate` instead so an unsent
        appointment.created/appointment.confirmed/manual-send
        notification survives those transitions. Already-`PROCESSED`
        rows are never touched."""
        stmt = (
            update(NotificationOutbox)
            .where(
                NotificationOutbox.tenant_id == tenant_id,
                NotificationOutbox.aggregate_type == aggregate_type,
                NotificationOutbox.aggregate_id == aggregate_id,
                NotificationOutbox.status.in_([OutboxStatus.PENDING, OutboxStatus.PROCESSING]),
            )
            .values(status=OutboxStatus.CANCELLED)
            .returning(NotificationOutbox)
        )
        result = self._db.execute(stmt)
        cancelled = list(result.scalars().all())
        self._db.flush()
        return cancelled

    def cancel_pending_reminders_for_aggregate(
        self, tenant_id: uuid.UUID, aggregate_type: str, aggregate_id: uuid.UUID
    ) -> list[NotificationOutbox]:
        """Narrower than `cancel_pending_for_aggregate`: cancels ONLY
        pending REMINDER-derived rows
        (`event_type == "appointment.reminder_due"`, never subject/body/
        template text) for this aggregate - used by
        `AppointmentService.reschedule`/`complete`/`no_show`, which must
        leave unrelated pending `appointment.created`/`appointment.
        confirmed`/`appointment.rescheduled`/manual-send notifications
        untouched (see tasks/current/task.md "Reminder invalidation" /
        "Complete/no-show"). `cancel()`'s own broader aggregate-wide
        invalidation is intentionally left alone - see
        `cancel_pending_for_aggregate`.

        Deliberately excludes `PROCESSING` - a row already claimed by the
        worker is in-flight and non-cancelable, matching the identical
        rule `cancel_by_id`/`NotificationMessageRepository
        .cancel_by_outbox_ids` already enforce: this codebase's `mark_*`
        methods write unconditionally by id, so cancelling a claimed row
        here would only be silently overwritten by the worker's own
        in-flight completion moments later, producing a contradictory,
        race-dependent history."""
        stmt = (
            update(NotificationOutbox)
            .where(
                NotificationOutbox.tenant_id == tenant_id,
                NotificationOutbox.aggregate_type == aggregate_type,
                NotificationOutbox.aggregate_id == aggregate_id,
                NotificationOutbox.event_type == REMINDER_EVENT_TYPE,
                NotificationOutbox.status == OutboxStatus.PENDING,
            )
            .values(status=OutboxStatus.CANCELLED)
            .returning(NotificationOutbox)
        )
        result = self._db.execute(stmt)
        cancelled = list(result.scalars().all())
        self._db.flush()
        return cancelled

    def cancel_by_id(self, tenant_id: uuid.UUID, outbox_id: uuid.UUID) -> NotificationOutbox | None:
        """Cancels exactly ONE outbox row by its own id - never
        aggregate-wide - used for a per-notification cancel request (see
        NotificationManagementService.cancel_queued_message). Only a
        `PENDING` row transitions; `PROCESSING` is deliberately excluded
        (a worker has already claimed it and this codebase's `mark_*`
        methods write unconditionally by id, so cancelling a `PROCESSING`
        row here could be silently overwritten by the worker's own
        in-flight completion - this repository does not claim to support
        safe interruption of an in-flight send). Any other status is a
        no-op (returns `None`) so the caller can surface a controlled
        conflict rather than silently rewriting already-terminal
        history."""
        stmt = (
            update(NotificationOutbox)
            .where(
                NotificationOutbox.tenant_id == tenant_id,
                NotificationOutbox.id == outbox_id,
                NotificationOutbox.status == OutboxStatus.PENDING,
            )
            .values(status=OutboxStatus.CANCELLED)
            .returning(NotificationOutbox)
        )
        result = self._db.execute(stmt)
        cancelled = result.scalar_one_or_none()
        self._db.flush()
        return cancelled

    def mark_processed(self, outbox_id: uuid.UUID) -> None:
        self._db.execute(
            update(NotificationOutbox)
            .where(NotificationOutbox.id == outbox_id)
            .values(
                status=OutboxStatus.PROCESSED,
                processed_at=text("clock_timestamp()"),
                locked_at=None,
                locked_by=None,
            )
        )
        self._db.flush()

    def mark_retry(
        self, outbox_id: uuid.UUID, *, available_at: datetime, error_code: str | None
    ) -> None:
        self._db.execute(
            update(NotificationOutbox)
            .where(NotificationOutbox.id == outbox_id)
            .values(
                status=OutboxStatus.PENDING,
                available_at=available_at,
                locked_at=None,
                locked_by=None,
                last_error_code=error_code,
            )
        )
        self._db.flush()

    def mark_failed(self, outbox_id: uuid.UUID, *, error_code: str | None) -> None:
        self._db.execute(
            update(NotificationOutbox)
            .where(NotificationOutbox.id == outbox_id)
            .values(status=OutboxStatus.FAILED, last_error_code=error_code)
        )
        self._db.flush()

    def increment_attempt_count(self, outbox_id: uuid.UUID) -> None:
        self._db.execute(
            update(NotificationOutbox)
            .where(NotificationOutbox.id == outbox_id)
            .values(attempt_count=NotificationOutbox.attempt_count + 1)
        )
        self._db.flush()
