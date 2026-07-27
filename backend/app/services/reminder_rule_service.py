import uuid

from sqlalchemy.orm import Session

from app.core.audit import AuditEvent, AuditOutcome, emit_audit_event
from app.core.authorization import (
    REMINDER_RULE_READ_ROLES,
    REMINDER_RULE_WRITE_ROLES,
    require_role,
)
from app.core.errors import ConflictError, ForbiddenError, NotFoundError, NotificationConflictError
from app.core.tenant_context import TenantContext
from app.models.notification_common import NotificationChannel
from app.models.reminder_rule import (
    MAX_REMINDER_OFFSET_MINUTES,
    MIN_REMINDER_OFFSET_MINUTES,
    REMINDER_EVENT_TYPE,
    AppointmentReminderRule,
)
from app.repositories.reminder_rule import ReminderRuleRepository

_RESOURCE_TYPE = "reminder_rule"


class ReminderRuleService:
    def __init__(self, db: Session) -> None:
        self._db = db
        self._repo = ReminderRuleRepository(db)

    def _validate_offset(self, offset_minutes: int) -> None:
        if not (MIN_REMINDER_OFFSET_MINUTES <= offset_minutes <= MAX_REMINDER_OFFSET_MINUTES):
            raise ConflictError(
                f"offset_minutes must be between {MIN_REMINDER_OFFSET_MINUTES} and "
                f"{MAX_REMINDER_OFFSET_MINUTES}."
            )

    def get_by_id(self, context: TenantContext, rule_id: uuid.UUID) -> AppointmentReminderRule:
        require_role(context, REMINDER_RULE_READ_ROLES)
        rule = self._repo.get_by_id(context.tenant_id, rule_id)
        if rule is None:
            raise NotFoundError()
        return rule

    def list(
        self, context: TenantContext, *, limit: int, offset: int
    ) -> tuple[list[AppointmentReminderRule], int]:
        require_role(context, REMINDER_RULE_READ_ROLES)
        return self._repo.list_by_tenant(context.tenant_id, limit=limit, offset=offset)

    def create(
        self,
        context: TenantContext,
        *,
        channel: NotificationChannel,
        offset_minutes: int,
        enabled: bool = True,
        priority: int = 0,
    ) -> AppointmentReminderRule:
        try:
            require_role(context, REMINDER_RULE_WRITE_ROLES)
            self._validate_offset(offset_minutes)
        except (ForbiddenError, ConflictError):
            self._audit(context, "notification.reminder_rule_created", AuditOutcome.REJECTED)
            raise

        rule = AppointmentReminderRule(
            tenant_id=context.tenant_id,
            channel=channel,
            offset_minutes=offset_minutes,
            enabled=enabled,
            event_type=REMINDER_EVENT_TYPE,
            priority=priority,
            created_by_user_id=context.user_id,
        )
        try:
            created = self._repo.create(rule)
        except Exception as exc:
            self._db.rollback()
            self._audit(context, "notification.reminder_rule_created", AuditOutcome.REJECTED)
            raise NotificationConflictError(
                "An active rule with this channel/offset already exists.",
                code="reminder_rule_conflict",
            ) from exc

        self._db.commit()
        self._audit(context, "notification.reminder_rule_created", AuditOutcome.SUCCESS, created.id)
        return created

    def update(
        self,
        context: TenantContext,
        rule_id: uuid.UUID,
        expected_version: int,
        *,
        values: dict[str, object],
    ) -> AppointmentReminderRule:
        try:
            require_role(context, REMINDER_RULE_WRITE_ROLES)
            existing = self._repo.get_by_id(context.tenant_id, rule_id)
            if existing is None:
                raise NotFoundError()
            offset_minutes = values.get("offset_minutes", existing.offset_minutes)
            assert isinstance(offset_minutes, int)
            self._validate_offset(offset_minutes)
        except (ForbiddenError, ConflictError, NotFoundError):
            self._audit(
                context, "notification.reminder_rule_updated", AuditOutcome.REJECTED, rule_id
            )
            raise

        try:
            updated = self._repo.update_with_version(
                context.tenant_id,
                rule_id,
                expected_version,
                updated_by_user_id=context.user_id,
                values=values,
            )
        except Exception as exc:
            self._db.rollback()
            self._audit(
                context, "notification.reminder_rule_updated", AuditOutcome.REJECTED, rule_id
            )
            raise NotificationConflictError(
                "An active rule with this channel/offset already exists.",
                code="reminder_rule_conflict",
            ) from exc

        if updated is None:
            self._audit(
                context, "notification.reminder_rule_updated", AuditOutcome.REJECTED, rule_id
            )
            raise NotificationConflictError(
                "This rule was modified by someone else. Reload and try again.",
                code="stale_version",
            )

        self._db.commit()
        self._audit(context, "notification.reminder_rule_updated", AuditOutcome.SUCCESS, updated.id)
        return updated

    def set_enabled(
        self,
        context: TenantContext,
        rule_id: uuid.UUID,
        expected_version: int,
        *,
        enabled: bool,
    ) -> AppointmentReminderRule:
        """Deactivate/reactivate - a disabled rule never blocks a new
        active rule at the same (channel, offset) via the partial-unique
        index (see "Reminder rules")."""
        return self.update(context, rule_id, expected_version, values={"enabled": enabled})

    def _audit(
        self,
        context: TenantContext,
        event_type: str,
        outcome: AuditOutcome,
        rule_id: uuid.UUID | None = None,
    ) -> None:
        emit_audit_event(
            AuditEvent(
                event_type=event_type,
                actor_user_id=context.user_id,
                target_resource_type=_RESOURCE_TYPE,
                outcome=outcome,
                tenant_id=context.tenant_id,
                target_resource_id=rule_id,
            )
        )
