import uuid
from collections.abc import Mapping

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models.reminder_rule import AppointmentReminderRule


class ReminderRuleRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def get_by_id(self, tenant_id: uuid.UUID, rule_id: uuid.UUID) -> AppointmentReminderRule | None:
        stmt = select(AppointmentReminderRule).where(
            AppointmentReminderRule.tenant_id == tenant_id, AppointmentReminderRule.id == rule_id
        )
        return self._db.execute(stmt).scalar_one_or_none()

    def list_by_tenant(
        self, tenant_id: uuid.UUID, *, limit: int = 50, offset: int = 0
    ) -> tuple[list[AppointmentReminderRule], int]:
        conditions = [AppointmentReminderRule.tenant_id == tenant_id]
        total = self._db.execute(
            select(func.count()).select_from(AppointmentReminderRule).where(*conditions)
        ).scalar_one()
        stmt = (
            select(AppointmentReminderRule)
            .where(*conditions)
            .order_by(
                AppointmentReminderRule.priority.desc(),
                AppointmentReminderRule.offset_minutes.asc(),
            )
            .limit(limit)
            .offset(offset)
        )
        items = list(self._db.execute(stmt).scalars().all())
        return items, total

    def list_enabled_by_tenant(self, tenant_id: uuid.UUID) -> list[AppointmentReminderRule]:
        """Every enabled rule for a tenant - used by
        `ReminderSchedulingService` to materialize reminder outbox rows at
        appointment create/reschedule time (see "Reminder generation
        strategy")."""
        stmt = select(AppointmentReminderRule).where(
            AppointmentReminderRule.tenant_id == tenant_id,
            AppointmentReminderRule.enabled.is_(True),
        )
        return list(self._db.execute(stmt).scalars().all())

    def create(self, rule: AppointmentReminderRule) -> AppointmentReminderRule:
        self._db.add(rule)
        self._db.flush()
        return rule

    def update_with_version(
        self,
        tenant_id: uuid.UUID,
        rule_id: uuid.UUID,
        expected_version: int,
        *,
        updated_by_user_id: uuid.UUID,
        values: Mapping[str, object],
    ) -> AppointmentReminderRule | None:
        stmt = (
            update(AppointmentReminderRule)
            .where(
                AppointmentReminderRule.tenant_id == tenant_id,
                AppointmentReminderRule.id == rule_id,
                AppointmentReminderRule.version == expected_version,
            )
            .values(
                **values,
                version=AppointmentReminderRule.version + 1,
                updated_by_user_id=updated_by_user_id,
            )
            .returning(AppointmentReminderRule)
        )
        result = self._db.execute(stmt)
        updated = result.scalar_one_or_none()
        self._db.flush()
        return updated
