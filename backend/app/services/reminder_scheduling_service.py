"""Materializes `NotificationOutbox` reminder rows at appointment
create/reschedule time (Option A from tasks/current/task.md "Reminder
generation strategy") - never a pure periodic scanner. A secondary,
periodic reconciliation scanner (part of the worker process) exists only
for recovery, never as the primary generation path (see
app.services.notification_worker_service)."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.appointment import Appointment
from app.models.notification_outbox import NotificationOutbox
from app.models.notification_settings import TenantNotificationSettings
from app.models.patient import Patient
from app.models.tenant import Tenant
from app.repositories.notification_outbox import NotificationOutboxRepository
from app.repositories.reminder_rule import ReminderRuleRepository
from app.services.notification_outbox_service import NotificationOutboxService


class ReminderSchedulingService:
    def __init__(self, db: Session, settings: Settings) -> None:
        self._db = db
        self._rules = ReminderRuleRepository(db)
        self._outbox_repo = NotificationOutboxRepository(db)
        self._outbox_service = NotificationOutboxService(db, settings)

    def materialize_for_appointment(
        self,
        *,
        tenant: Tenant,
        tenant_settings: TenantNotificationSettings,
        appointment: Appointment,
        patient: Patient | None,
        room_name: str | None,
        service_type_name: str,
    ) -> list[NotificationOutbox]:
        """Due time = `appointment.starts_at - offset_minutes`, computed
        on the UTC-aware instant - DST-safe by construction (see
        "Tenant timezone and DST"). A rule whose computed due time has
        already passed is silently skipped (never materialized into the
        past) - this is not an error, just a rule that no longer applies
        to this particular appointment instance."""
        if not tenant_settings.reminder_notifications_enabled:
            return []
        now = datetime.now(UTC)
        created: list[NotificationOutbox] = []
        for rule in self._rules.list_enabled_by_tenant(tenant.id):
            due_at = appointment.starts_at - timedelta(minutes=rule.offset_minutes)
            if due_at <= now:
                continue
            idempotency_key = (
                f"{tenant.id}:{appointment.id}:{rule.id}:{appointment.version}:{rule.channel.value}"
            )
            row = self._outbox_service.enqueue_appointment_event(
                tenant=tenant,
                tenant_settings=tenant_settings,
                appointment=appointment,
                patient=patient,
                event_type=rule.event_type,
                room_name=room_name,
                service_type_name=service_type_name,
                reminder_rule_id=rule.id,
                available_at=due_at,
                forced_channel=rule.channel,
                idempotency_key_override=idempotency_key,
            )
            if row is not None:
                created.append(row)
        return created

    def cancel_pending_for_appointment(
        self, tenant_id: uuid.UUID, appointment_id: uuid.UUID
    ) -> list[NotificationOutbox]:
        """Marks every pending/processing outbox row (reminders AND any
        other still-queued notification) for this appointment CANCELLED -
        used on reschedule/cancel/complete/no_show (see "Reminder
        invalidation"). Already-PROCESSED rows are never touched."""
        return self._outbox_repo.cancel_pending_for_aggregate(
            tenant_id, "appointment", appointment_id
        )
