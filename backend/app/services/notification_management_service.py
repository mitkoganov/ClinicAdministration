"""Manual send/resend/cancel + real-appointment preview - see
tasks/current/task.md "Manual send/resend" / "Preview". Every action here
goes through the SAME outbox/idempotency path as an automatic trigger -
never a direct transport call, never an arbitrary destination override."""

import uuid

from sqlalchemy.orm import Session

from app.core.audit import AuditEvent, AuditOutcome, emit_audit_event
from app.core.authorization import (
    NOTIFICATION_SEND_ROLES,
    NOTIFICATION_TEMPLATE_PREVIEW_REAL_ROLES,
    require_role,
)
from app.core.config import Settings
from app.core.errors import ConflictError, ForbiddenError, NotFoundError, NotificationConflictError
from app.core.notification_rendering import RenderedContent
from app.core.tenant_context import TenantContext
from app.models.appointment import Appointment
from app.models.notification_common import NotificationChannel
from app.models.notification_message import MessageStatus, NotificationMessage
from app.models.notification_outbox import NotificationOutbox
from app.models.patient import Patient
from app.models.tenant import Tenant
from app.repositories.appointment import AppointmentRepository
from app.repositories.appointment_service_type import AppointmentServiceTypeRepository
from app.repositories.clinic_room import ClinicRoomRepository
from app.repositories.notification_message import NotificationMessageRepository
from app.repositories.notification_outbox import NotificationOutboxRepository
from app.repositories.patient import PatientRepository
from app.repositories.reminder_rule import ReminderRuleRepository
from app.repositories.tenant import TenantRepository
from app.services.notification_outbox_service import NotificationOutboxService
from app.services.notification_settings_service import NotificationSettingsService
from app.services.notification_template_service import NotificationTemplateService

_RESOURCE_TYPE = "notification"


class NotificationManagementService:
    def __init__(self, db: Session, settings: Settings) -> None:
        self._db = db
        self._settings = settings
        self._appointments = AppointmentRepository(db)
        self._tenants = TenantRepository(db)
        self._patients = PatientRepository(db)
        self._rooms = ClinicRoomRepository(db)
        self._service_types = AppointmentServiceTypeRepository(db)
        self._rules = ReminderRuleRepository(db)
        self._notification_settings = NotificationSettingsService(db)
        self._outbox_service = NotificationOutboxService(db, settings)
        self._outbox_repo = NotificationOutboxRepository(db)
        self._messages = NotificationMessageRepository(db)
        self._templates = NotificationTemplateService(db)

    # --- Shared context resolution ---------------------------------------

    def _resolve_context(
        self, appointment: Appointment
    ) -> tuple[Tenant, Patient | None, str | None, str]:
        tenant = self._tenants.get_by_id(appointment.tenant_id)
        if tenant is None:
            raise NotFoundError()
        patient: Patient | None = None
        if appointment.patient_id is not None:
            patient = self._patients.get_by_id(appointment.tenant_id, appointment.patient_id)
        room_name: str | None = None
        if appointment.room_id is not None:
            room = self._rooms.get_by_id(appointment.tenant_id, appointment.room_id)
            room_name = room.name if room is not None else None
        service_type = self._service_types.get_by_id(
            appointment.tenant_id, appointment.service_type_id
        )
        service_type_name = service_type.name if service_type is not None else ""
        return tenant, patient, room_name, service_type_name

    def _get_appointment(self, context: TenantContext, appointment_id: uuid.UUID) -> Appointment:
        appointment = self._appointments.get_by_id(context.tenant_id, appointment_id)
        if appointment is None:
            raise NotFoundError()
        return appointment

    # --- Manual send now ---------------------------------------------------

    def send_confirmation_now(
        self, context: TenantContext, appointment_id: uuid.UUID
    ) -> NotificationOutbox | None:
        """OPERATOR is scoped to ordinary CALENDAR_WRITE_ROLES access to
        this appointment - `NOTIFICATION_SEND_ROLES` already equals
        `CALENDAR_WRITE_ROLES` (OWNER/MANAGER/OPERATOR), so no additional
        elevation is possible through this path."""
        try:
            require_role(context, NOTIFICATION_SEND_ROLES)
            appointment = self._get_appointment(context, appointment_id)
        except (ForbiddenError, NotFoundError):
            self._audit(context, AuditOutcome.REJECTED, appointment_id)
            raise

        tenant, patient, room_name, service_type_name = self._resolve_context(appointment)
        tenant_settings = self._notification_settings.get_or_create(tenant.id)
        row = self._outbox_service.enqueue_appointment_event(
            tenant=tenant,
            tenant_settings=tenant_settings,
            appointment=appointment,
            patient=patient,
            event_type="notification.manual_resend",
            template_event_type="appointment.confirmed",
            room_name=room_name,
            service_type_name=service_type_name,
            idempotency_key_override=(
                f"{tenant.id}:{appointment.id}:notification.manual_resend:"
                f"send_confirmation:{appointment.version}"
            ),
        )
        self._db.commit()
        self._audit(context, AuditOutcome.SUCCESS, appointment_id, event="manual_send_requested")
        return row

    def send_reminder_now(
        self, context: TenantContext, appointment_id: uuid.UUID, *, rule_id: uuid.UUID | None = None
    ) -> NotificationOutbox | None:
        """Sends a reminder irrespective of the rule's own schedule. If
        `rule_id` is omitted, uses the tenant's highest-priority enabled
        rule (or the first enabled rule) purely to pick a channel - a
        manual send is not itself bound to any rule's offset_minutes."""
        try:
            require_role(context, NOTIFICATION_SEND_ROLES)
            appointment = self._get_appointment(context, appointment_id)
            rules = self._rules.list_enabled_by_tenant(context.tenant_id)
            rule = None
            if rule_id is not None:
                rule = next((r for r in rules if r.id == rule_id), None)
                if rule is None:
                    raise NotFoundError("Reminder rule not found in this clinic.")
            elif rules:
                rule = rules[0]
            if rule is None:
                raise ConflictError("No enabled reminder rule exists for this tenant.")
        except (ForbiddenError, NotFoundError, ConflictError):
            self._audit(context, AuditOutcome.REJECTED, appointment_id)
            raise

        tenant, patient, room_name, service_type_name = self._resolve_context(appointment)
        tenant_settings = self._notification_settings.get_or_create(tenant.id)
        row = self._outbox_service.enqueue_appointment_event(
            tenant=tenant,
            tenant_settings=tenant_settings,
            appointment=appointment,
            patient=patient,
            event_type="notification.manual_resend",
            template_event_type="appointment.reminder_due",
            room_name=room_name,
            service_type_name=service_type_name,
            forced_channel=rule.channel,
            idempotency_key_override=(
                f"{tenant.id}:{appointment.id}:notification.manual_resend:"
                f"send_reminder:{rule.id}:{appointment.version}"
            ),
        )
        self._db.commit()
        self._audit(context, AuditOutcome.SUCCESS, appointment_id, event="manual_send_requested")
        return row

    # --- Resend / cancel ---------------------------------------------------

    def resend_failed_message(
        self,
        context: TenantContext,
        message_id: uuid.UUID,
        *,
        reason_category: str,
    ) -> NotificationOutbox | None:
        """Requires a short reason category (mirroring the MED-006
        duplicate-override-reason precedent) for audit clarity. Only a
        `FAILED` message may be resent - this is a NEW logical send, not
        a resumption of the exhausted attempt chain."""
        try:
            require_role(context, NOTIFICATION_SEND_ROLES)
            if not reason_category or not reason_category.strip():
                raise ConflictError("reason_category is required to resend a message.")
            message = self._messages.get_by_id(context.tenant_id, message_id)
            if message is None:
                raise NotFoundError()
            if message.status != MessageStatus.FAILED:
                raise NotificationConflictError(
                    "Only a failed message may be resent.", code="notification_not_sendable"
                )
            if message.appointment_id is None:
                raise NotificationConflictError(
                    "This message has no associated appointment to resend against.",
                    code="notification_not_sendable",
                )
            appointment = self._appointments.get_by_id(context.tenant_id, message.appointment_id)
            if appointment is None:
                raise NotFoundError()
        except (ForbiddenError, NotFoundError, ConflictError, NotificationConflictError):
            self._audit(context, AuditOutcome.REJECTED, message_id)
            raise

        tenant, patient, room_name, service_type_name = self._resolve_context(appointment)
        tenant_settings = self._notification_settings.get_or_create(tenant.id)
        row = self._outbox_service.enqueue_appointment_event(
            tenant=tenant,
            tenant_settings=tenant_settings,
            appointment=appointment,
            patient=patient,
            event_type="notification.manual_resend",
            template_event_type=message.event_type,
            room_name=room_name,
            service_type_name=service_type_name,
            forced_channel=message.channel,
            idempotency_key_override=(
                f"{tenant.id}:{appointment.id}:notification.manual_resend:resend:{message_id}"
            ),
        )
        self._db.commit()
        self._audit(context, AuditOutcome.SUCCESS, message_id, event="manual_retry_requested")
        return row

    def cancel_queued_message(
        self, context: TenantContext, message_id: uuid.UUID
    ) -> NotificationMessage:
        """Cancels ONLY the exact addressed message and its exact linked
        outbox row (`NotificationMessage.outbox_id`) - `appointment_id`
        is never used as a cancellation selector, only implicitly as
        tenant/aggregate context via the message itself. Every other
        message for the same appointment (a different channel, event
        type, reminder rule, or already-terminal history) is left
        completely untouched."""
        try:
            require_role(context, NOTIFICATION_SEND_ROLES)
            message = self._messages.get_by_id(context.tenant_id, message_id)
            if message is None:
                raise NotFoundError()
            if message.status not in (
                MessageStatus.QUEUED,
                MessageStatus.RETRY_SCHEDULED,
            ):
                raise NotificationConflictError(
                    "Only a queued or retry-scheduled message may be cancelled.",
                    code="notification_already_sent",
                )
        except (ForbiddenError, NotFoundError, NotificationConflictError):
            self._audit(context, AuditOutcome.REJECTED, message_id)
            raise

        cancelled_outbox = self._outbox_repo.cancel_by_id(context.tenant_id, message.outbox_id)
        if cancelled_outbox is None:
            # A genuine race: the outbox row was claimed by the worker
            # (PROCESSING) or otherwise left PENDING between our read
            # above and this atomic update - a controlled conflict, not
            # a silent no-op success, and no audit on this rejection.
            self._audit(context, AuditOutcome.REJECTED, message_id)
            raise NotificationConflictError(
                "This notification is already being processed and can no longer be cancelled.",
                code="notification_not_sendable",
            )

        self._messages.update_status(message.id, status=MessageStatus.CANCELLED)
        self._db.commit()
        self._audit(context, AuditOutcome.SUCCESS, message_id, event="cancelled")
        return message

    # --- Preview (real appointment context) --------------------------------

    def preview_for_appointment(
        self,
        context: TenantContext,
        appointment_id: uuid.UUID,
        *,
        channel: str,
        event_type: str,
        locale: str,
    ) -> RenderedContent:
        """Performs the IDENTICAL authorization check `AppointmentService
        .get` already performs - never a bypass of patient-visibility
        rules via the preview endpoint. Never sends, never creates an
        outbox row, never creates a delivery attempt."""
        require_role(context, NOTIFICATION_TEMPLATE_PREVIEW_REAL_ROLES)
        appointment = self._get_appointment(context, appointment_id)
        tenant, patient, room_name, service_type_name = self._resolve_context(appointment)
        context_dict = self._outbox_service.build_context(
            appointment=appointment,
            tenant=tenant,
            patient=patient,
            room_name=room_name,
            service_type_name=service_type_name,
            previous_starts_at=None,
            cancellation_reason_category=None,
        )
        resolved = self._templates.resolve_and_render(
            context.tenant_id,
            channel=NotificationChannel(channel),
            event_type=event_type,
            locale=locale,
            context=context_dict,
        )
        return resolved.rendered

    def _audit(
        self,
        context: TenantContext,
        outcome: AuditOutcome,
        resource_id: uuid.UUID,
        *,
        event: str = "manual_send_requested",
    ) -> None:
        emit_audit_event(
            AuditEvent(
                event_type=f"notification.{event}",
                actor_user_id=context.user_id,
                target_resource_type=_RESOURCE_TYPE,
                outcome=outcome,
                tenant_id=context.tenant_id,
                target_resource_id=resource_id,
            )
        )
