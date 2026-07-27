"""Read-only notification history - appointment/patient message lists and
single-message detail. Field-level visibility is decided by the API
layer's centralized serializer (see app.api.notifications._serialize),
never here - this service returns full ORM rows plus their delivery
attempts; role-based redaction is a presentation concern."""

import uuid

from sqlalchemy.orm import Session

from app.core.authorization import NOTIFICATION_HISTORY_READ_ROLES, require_role
from app.core.errors import NotFoundError
from app.core.tenant_context import TenantContext
from app.models.notification_delivery_attempt import NotificationDeliveryAttempt
from app.models.notification_message import NotificationMessage
from app.repositories.appointment import AppointmentRepository
from app.repositories.notification_delivery_attempt import NotificationDeliveryAttemptRepository
from app.repositories.notification_message import NotificationMessageRepository
from app.repositories.patient import PatientRepository


class NotificationHistoryService:
    def __init__(self, db: Session) -> None:
        self._db = db
        self._messages = NotificationMessageRepository(db)
        self._attempts = NotificationDeliveryAttemptRepository(db)
        self._appointments = AppointmentRepository(db)
        self._patients = PatientRepository(db)

    def get_detail(
        self, context: TenantContext, message_id: uuid.UUID
    ) -> tuple[NotificationMessage, list[NotificationDeliveryAttempt]]:
        require_role(context, NOTIFICATION_HISTORY_READ_ROLES)
        message = self._messages.get_by_id(context.tenant_id, message_id)
        if message is None:
            raise NotFoundError()
        attempts = self._attempts.list_by_message(context.tenant_id, message_id)
        return message, attempts

    def get_detail_by_outbox_id(
        self, context: TenantContext, outbox_id: uuid.UUID
    ) -> tuple[NotificationMessage, list[NotificationDeliveryAttempt]]:
        require_role(context, NOTIFICATION_HISTORY_READ_ROLES)
        message = self._messages.get_by_outbox_id(context.tenant_id, outbox_id)
        if message is None:
            raise NotFoundError()
        attempts = self._attempts.list_by_message(context.tenant_id, message.id)
        return message, attempts

    def list_for_appointment(
        self,
        context: TenantContext,
        appointment_id: uuid.UUID,
        *,
        limit: int,
        offset: int,
    ) -> tuple[list[NotificationMessage], int]:
        require_role(context, NOTIFICATION_HISTORY_READ_ROLES)
        appointment = self._appointments.get_by_id(context.tenant_id, appointment_id)
        if appointment is None:
            raise NotFoundError()
        return self._messages.list_by_appointment(
            context.tenant_id, appointment_id, limit=limit, offset=offset
        )

    def list_for_patient(
        self,
        context: TenantContext,
        patient_id: uuid.UUID,
        *,
        limit: int,
        offset: int,
    ) -> tuple[list[NotificationMessage], int]:
        require_role(context, NOTIFICATION_HISTORY_READ_ROLES)
        patient = self._patients.get_by_id(context.tenant_id, patient_id)
        if patient is None:
            raise NotFoundError()
        return self._messages.list_by_patient(
            context.tenant_id, patient_id, limit=limit, offset=offset
        )
