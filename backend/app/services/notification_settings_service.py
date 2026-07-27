import uuid

from sqlalchemy.orm import Session

from app.core.audit import AuditEvent, AuditOutcome, emit_audit_event
from app.core.authorization import (
    NOTIFICATION_SETTINGS_READ_ROLES,
    NOTIFICATION_SETTINGS_WRITE_ROLES,
    require_role,
)
from app.core.errors import ForbiddenError, NotificationConflictError
from app.core.tenant_context import TenantContext
from app.models.notification_settings import TenantNotificationSettings
from app.repositories.notification_settings import TenantNotificationSettingsRepository

_RESOURCE_TYPE = "notification_settings"


class NotificationSettingsService:
    """Every notification-aware mutation path must always resolve to
    *some* settings row, never `None` - `get_or_create` is idempotent and
    safe to call from any read/write path (see tasks/current/task.md
    "Tenant notification settings")."""

    def __init__(self, db: Session) -> None:
        self._db = db
        self._repo = TenantNotificationSettingsRepository(db)

    def get_or_create(self, tenant_id: uuid.UUID) -> TenantNotificationSettings:
        return self._repo.get_or_create_default(tenant_id)

    def get(self, context: TenantContext) -> TenantNotificationSettings:
        require_role(context, NOTIFICATION_SETTINGS_READ_ROLES)
        return self.get_or_create(context.tenant_id)

    def update(
        self, context: TenantContext, expected_version: int, *, values: dict[str, object]
    ) -> TenantNotificationSettings:
        try:
            require_role(context, NOTIFICATION_SETTINGS_WRITE_ROLES)
            self.get_or_create(context.tenant_id)
        except ForbiddenError:
            self._audit(context, AuditOutcome.REJECTED)
            raise

        updated = self._repo.update_with_version(context.tenant_id, expected_version, values=values)
        if updated is None:
            self._audit(context, AuditOutcome.REJECTED)
            raise NotificationConflictError(
                "These settings were modified by someone else. Reload and try again.",
                code="stale_version",
            )

        self._db.commit()
        self._audit(context, AuditOutcome.SUCCESS)
        return updated

    def _audit(self, context: TenantContext, outcome: AuditOutcome) -> None:
        emit_audit_event(
            AuditEvent(
                event_type="notification.settings_updated",
                actor_user_id=context.user_id,
                target_resource_type=_RESOURCE_TYPE,
                outcome=outcome,
                tenant_id=context.tenant_id,
                target_resource_id=context.tenant_id,
            )
        )
