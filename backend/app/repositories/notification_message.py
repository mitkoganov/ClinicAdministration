import uuid
from datetime import datetime

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.models.notification_message import MessageStatus, NotificationMessage


class NotificationMessageRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def get_by_id(self, tenant_id: uuid.UUID, message_id: uuid.UUID) -> NotificationMessage | None:
        stmt = select(NotificationMessage).where(
            NotificationMessage.tenant_id == tenant_id, NotificationMessage.id == message_id
        )
        return self._db.execute(stmt).scalar_one_or_none()

    def get_by_outbox_id(
        self, tenant_id: uuid.UUID, outbox_id: uuid.UUID
    ) -> NotificationMessage | None:
        stmt = select(NotificationMessage).where(
            NotificationMessage.tenant_id == tenant_id, NotificationMessage.outbox_id == outbox_id
        )
        return self._db.execute(stmt).scalar_one_or_none()

    def list_by_appointment(
        self, tenant_id: uuid.UUID, appointment_id: uuid.UUID, *, limit: int = 50, offset: int = 0
    ) -> tuple[list[NotificationMessage], int]:
        conditions = [
            NotificationMessage.tenant_id == tenant_id,
            NotificationMessage.appointment_id == appointment_id,
        ]
        total = self._db.execute(
            select(func.count()).select_from(NotificationMessage).where(*conditions)
        ).scalar_one()
        stmt = (
            select(NotificationMessage)
            .where(*conditions)
            .order_by(NotificationMessage.created_at.desc(), NotificationMessage.id.desc())
            .limit(limit)
            .offset(offset)
        )
        items = list(self._db.execute(stmt).scalars().all())
        return items, total

    def list_by_patient(
        self, tenant_id: uuid.UUID, patient_id: uuid.UUID, *, limit: int = 50, offset: int = 0
    ) -> tuple[list[NotificationMessage], int]:
        conditions = [
            NotificationMessage.tenant_id == tenant_id,
            NotificationMessage.patient_id == patient_id,
        ]
        total = self._db.execute(
            select(func.count()).select_from(NotificationMessage).where(*conditions)
        ).scalar_one()
        stmt = (
            select(NotificationMessage)
            .where(*conditions)
            .order_by(NotificationMessage.created_at.desc(), NotificationMessage.id.desc())
            .limit(limit)
            .offset(offset)
        )
        items = list(self._db.execute(stmt).scalars().all())
        return items, total

    def create(self, message: NotificationMessage) -> NotificationMessage:
        self._db.add(message)
        self._db.flush()
        return message

    def cancel_by_outbox_ids(self, outbox_ids: list[uuid.UUID]) -> None:
        """Bulk-marks CANCELLED every message whose linked outbox row was
        just cancelled (see AppointmentService._cancel_pending_reminders)
        - but ONLY a message that is genuinely still queued
        (`QUEUED`/`RETRY_SCHEDULED`) transitions. This is a deliberate,
        explicit ALLOWLIST (never negative filtering like `status !=
        SENT`): `SENDING` is excluded on purpose - an in-flight send is
        non-cancelable everywhere else in this codebase too (see
        `cancel_queued_message`'s identical rule for the per-message
        path), because the worker's own `mark_*` methods write
        unconditionally by id and would otherwise silently overwrite this
        bulk path's `CANCELLED` with `SENT`/`RETRY_SCHEDULED`/`FAILED`,
        producing a contradictory, race-dependent history. `SENT`/
        `DELIVERED`/`FAILED`/`CANCELLED`/`SKIPPED` are all already-
        terminal history and are never rewritten either."""
        if not outbox_ids:
            return
        self._db.execute(
            update(NotificationMessage)
            .where(
                NotificationMessage.outbox_id.in_(outbox_ids),
                NotificationMessage.status.in_(
                    [MessageStatus.QUEUED, MessageStatus.RETRY_SCHEDULED]
                ),
            )
            .values(status=MessageStatus.CANCELLED, cancelled_at=text("clock_timestamp()"))
        )
        self._db.flush()

    def update_status(
        self,
        message_id: uuid.UUID,
        *,
        status: MessageStatus,
        sent_at: datetime | None = None,
        delivered_at: datetime | None = None,
        failed_at: datetime | None = None,
        cancelled_at: datetime | None = None,
    ) -> None:
        """Every status transition happens exclusively through this
        method (called only by the service-layer allowed-transition map
        - see app.services.notification_dispatch_service) - never a
        generic PATCH-with-status route."""
        values: dict[str, object] = {"status": status}
        if sent_at is not None:
            values["sent_at"] = sent_at
        if delivered_at is not None:
            values["delivered_at"] = delivered_at
        if failed_at is not None:
            values["failed_at"] = failed_at
        if cancelled_at is not None:
            values["cancelled_at"] = cancelled_at
        self._db.execute(
            update(NotificationMessage).where(NotificationMessage.id == message_id).values(**values)
        )
        self._db.flush()
