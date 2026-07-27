import uuid
from collections.abc import Mapping

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.notification_settings import TenantNotificationSettings


class TenantNotificationSettingsRepository:
    """Tenant-scoped, single-query lookups only - no autonomous commits, no
    transport calls, no encryption (those stay in the service layer)."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def get_by_tenant(self, tenant_id: uuid.UUID) -> TenantNotificationSettings | None:
        stmt = select(TenantNotificationSettings).where(
            TenantNotificationSettings.tenant_id == tenant_id
        )
        return self._db.execute(stmt).scalar_one_or_none()

    def get_or_create_default(self, tenant_id: uuid.UUID) -> TenantNotificationSettings:
        """Idempotent `INSERT ... ON CONFLICT (tenant_id) DO NOTHING`
        followed by a plain `SELECT` - safe under concurrent first-touch
        callers, and every column is a documented, universal default (see
        app.models.notification_settings), never a tenant-specific
        inference."""
        stmt = (
            pg_insert(TenantNotificationSettings)
            .values(tenant_id=tenant_id)
            .on_conflict_do_nothing(index_elements=["tenant_id"])
        )
        self._db.execute(stmt)
        self._db.flush()
        settings = self.get_by_tenant(tenant_id)
        if settings is None:
            raise RuntimeError("Notification settings row missing immediately after upsert.")
        return settings

    def update_with_version(
        self,
        tenant_id: uuid.UUID,
        expected_version: int,
        *,
        values: Mapping[str, object],
    ) -> TenantNotificationSettings | None:
        stmt = (
            update(TenantNotificationSettings)
            .where(
                TenantNotificationSettings.tenant_id == tenant_id,
                TenantNotificationSettings.version == expected_version,
            )
            .values(**values, version=TenantNotificationSettings.version + 1)
            .returning(TenantNotificationSettings)
        )
        result = self._db.execute(stmt)
        updated = result.scalar_one_or_none()
        self._db.flush()
        return updated
