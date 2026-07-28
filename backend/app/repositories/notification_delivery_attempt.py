import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.notification_delivery_attempt import NotificationDeliveryAttempt


class NotificationDeliveryAttemptRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def list_by_message(
        self, tenant_id: uuid.UUID, message_id: uuid.UUID
    ) -> list[NotificationDeliveryAttempt]:
        stmt = (
            select(NotificationDeliveryAttempt)
            .where(
                NotificationDeliveryAttempt.tenant_id == tenant_id,
                NotificationDeliveryAttempt.message_id == message_id,
            )
            .order_by(NotificationDeliveryAttempt.attempt_number.asc())
        )
        return list(self._db.execute(stmt).scalars().all())

    def count_by_message(self, tenant_id: uuid.UUID, message_id: uuid.UUID) -> int:
        stmt = (
            select(func.count())
            .select_from(NotificationDeliveryAttempt)
            .where(
                NotificationDeliveryAttempt.tenant_id == tenant_id,
                NotificationDeliveryAttempt.message_id == message_id,
            )
        )
        return self._db.execute(stmt).scalar_one()

    def create(self, attempt: NotificationDeliveryAttempt) -> NotificationDeliveryAttempt:
        self._db.add(attempt)
        self._db.flush()
        return attempt
