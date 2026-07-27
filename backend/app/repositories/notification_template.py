import uuid
from collections.abc import Mapping

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models.notification_common import NotificationChannel
from app.models.notification_template import NotificationTemplate


class NotificationTemplateRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def get_by_id(
        self, tenant_id: uuid.UUID, template_id: uuid.UUID
    ) -> NotificationTemplate | None:
        stmt = select(NotificationTemplate).where(
            NotificationTemplate.tenant_id == tenant_id, NotificationTemplate.id == template_id
        )
        return self._db.execute(stmt).scalar_one_or_none()

    def get_enabled_by_dimensions(
        self,
        tenant_id: uuid.UUID,
        *,
        channel: NotificationChannel,
        event_type: str,
        locale: str,
    ) -> NotificationTemplate | None:
        """The tenant-override lookup used by the rendering service before
        it falls back to the application-level default template (see
        "Templates" - never a migration-inserted seed row)."""
        stmt = select(NotificationTemplate).where(
            NotificationTemplate.tenant_id == tenant_id,
            NotificationTemplate.channel == channel,
            NotificationTemplate.event_type == event_type,
            NotificationTemplate.locale == locale,
            NotificationTemplate.enabled.is_(True),
        )
        return self._db.execute(stmt).scalar_one_or_none()

    def list_by_tenant(
        self, tenant_id: uuid.UUID, *, limit: int = 50, offset: int = 0
    ) -> tuple[list[NotificationTemplate], int]:
        conditions = [NotificationTemplate.tenant_id == tenant_id]
        total = self._db.execute(
            select(func.count()).select_from(NotificationTemplate).where(*conditions)
        ).scalar_one()
        stmt = (
            select(NotificationTemplate)
            .where(*conditions)
            .order_by(
                NotificationTemplate.event_type.asc(),
                NotificationTemplate.channel.asc(),
                NotificationTemplate.locale.asc(),
            )
            .limit(limit)
            .offset(offset)
        )
        items = list(self._db.execute(stmt).scalars().all())
        return items, total

    def create(self, template: NotificationTemplate) -> NotificationTemplate:
        self._db.add(template)
        self._db.flush()
        return template

    def update_with_version(
        self,
        tenant_id: uuid.UUID,
        template_id: uuid.UUID,
        expected_version: int,
        *,
        updated_by_user_id: uuid.UUID,
        values: Mapping[str, object],
    ) -> NotificationTemplate | None:
        stmt = (
            update(NotificationTemplate)
            .where(
                NotificationTemplate.tenant_id == tenant_id,
                NotificationTemplate.id == template_id,
                NotificationTemplate.version == expected_version,
            )
            .values(
                **values,
                version=NotificationTemplate.version + 1,
                updated_by_user_id=updated_by_user_id,
            )
            .returning(NotificationTemplate)
        )
        result = self._db.execute(stmt)
        updated = result.scalar_one_or_none()
        self._db.flush()
        return updated
