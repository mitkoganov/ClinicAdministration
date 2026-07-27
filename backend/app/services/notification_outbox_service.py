"""Enqueues a `NotificationOutbox` row (and its 1:1 `NotificationMessage`
row) inside the CALLER's existing DB transaction - see tasks/current/
task.md "Atomic outbox enqueue". Every public method here is called from
inside `AppointmentService`'s own mutating methods, immediately before
that method's existing `self._db.commit()` - this service never commits
or rolls back itself; the caller's transaction boundary covers both the
business mutation and the outbox/message insert."""

import uuid
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.core.config import Settings, resolve_notification_destination_keys
from app.core.errors import NotificationDestinationUnavailableError
from app.core.identifier_encryption import IdentifierEncryptionError, encrypt_identifier
from app.core.identifier_masking import mask_identifier
from app.core.notification_rendering import TemplateRenderError
from app.core.timezone import resolve_timezone
from app.models.appointment import Appointment
from app.models.notification_common import NotificationChannel
from app.models.notification_message import MessageStatus, NotificationMessage
from app.models.notification_outbox import NotificationOutbox, OutboxStatus
from app.models.notification_settings import TenantNotificationSettings
from app.models.patient import Patient
from app.models.patient_communication_preference import PatientCommunicationPreference
from app.models.tenant import Tenant
from app.repositories.notification_message import NotificationMessageRepository
from app.repositories.notification_outbox import NotificationOutboxRepository
from app.repositories.patient_communication_preference import (
    PatientCommunicationPreferenceRepository,
)
from app.services.notification_template_service import NotificationTemplateService

# Maps a business event type to the tenant-settings toggle that gates it,
# and (when a patient is linked) the matching patient-preference toggle -
# see tasks/current/task.md "Notification event types" /
# "Tenant notification settings" / "Patient communication preferences".
_SETTINGS_TOGGLE_ATTR: dict[str, str] = {
    "appointment.created": "appointment_created_notification_enabled",
    "appointment.confirmed": "confirmation_notification_enabled",
    "appointment.rescheduled": "reschedule_notification_enabled",
    "appointment.cancelled": "cancellation_notification_enabled",
    "appointment.reminder_due": "reminder_notifications_enabled",
}
_PREFERENCE_TOGGLE_ATTR: dict[str, str] = {
    "appointment.created": "appointment_created_notifications_enabled",
    "appointment.confirmed": "confirmation_notifications_enabled",
    "appointment.rescheduled": "reschedule_notifications_enabled",
    "appointment.cancelled": "cancellation_notifications_enabled",
    "appointment.reminder_due": "reminder_notifications_enabled",
}


def _aad(tenant_id: uuid.UUID, channel: NotificationChannel) -> bytes:
    """Dedicated notification-destination AAD builder - lives in the
    SERVICE layer (mirroring where `PatientIdentifierService._aad`
    lives), never the crypto module. Deliberately distinct string prefix
    from patient-identifier AAD, even though both ultimately call the
    same `encrypt_identifier`/`decrypt_identifier` primitives."""
    return f"notification-destination|{tenant_id}|{channel.value}".encode()


class NotificationOutboxService:
    def __init__(self, db: Session, settings: Settings) -> None:
        self._db = db
        self._settings = settings
        self._outbox = NotificationOutboxRepository(db)
        self._messages = NotificationMessageRepository(db)
        self._preferences = PatientCommunicationPreferenceRepository(db)
        self._templates = NotificationTemplateService(db)

    def _keys(self) -> tuple[bytes, int, bytes]:
        try:
            return resolve_notification_destination_keys(self._settings)
        except Exception as exc:
            raise NotificationDestinationUnavailableError() from exc

    def _resolve_channel(
        self,
        tenant_settings: TenantNotificationSettings,
        preference: PatientCommunicationPreference | None,
    ) -> NotificationChannel:
        return (
            preference.preferred_channel
            if preference is not None
            else tenant_settings.default_preferred_channel
        )

    def _channel_enabled_at_tenant(
        self, tenant_settings: TenantNotificationSettings, channel: NotificationChannel
    ) -> bool:
        if channel == NotificationChannel.EMAIL:
            return tenant_settings.email_enabled
        if channel == NotificationChannel.SMS:
            return tenant_settings.sms_enabled
        return True  # INTERNAL - development/test transport only

    def _channel_enabled_at_preference(
        self, preference: PatientCommunicationPreference | None, channel: NotificationChannel
    ) -> bool:
        if preference is None:
            return True
        if channel == NotificationChannel.EMAIL:
            return preference.email_enabled
        if channel == NotificationChannel.SMS:
            return preference.sms_enabled
        return True

    def _resolve_destination(
        self, appointment: Appointment, patient: Patient | None, channel: NotificationChannel
    ) -> str | None:
        """See tasks/current/task.md "Destination source policy": the
        CURRENT destination from the linked Patient if one exists,
        otherwise the appointment's own contact snapshot - resolved once,
        at enqueue time, never re-resolved at send time."""
        if patient is not None:
            return patient.email if channel == NotificationChannel.EMAIL else patient.primary_phone
        return (
            appointment.patient_email
            if channel == NotificationChannel.EMAIL
            else appointment.patient_phone
        )

    def build_context(
        self,
        *,
        appointment: Appointment,
        tenant: Tenant,
        patient: Patient | None,
        room_name: str | None,
        service_type_name: str,
        previous_starts_at: datetime | None,
        cancellation_reason_category: str | None,
    ) -> dict[str, str | None]:
        tz = resolve_timezone(tenant.timezone)
        local_start = appointment.starts_at.astimezone(tz)
        patient_display_name = (
            (patient.preferred_name or f"{patient.first_name} {patient.last_name}")
            if patient is not None
            else appointment.patient_display_name
        )
        context: dict[str, str | None] = {
            "patient_display_name": patient_display_name,
            "appointment_date": local_start.strftime("%d.%m.%Y"),
            "appointment_time": local_start.strftime("%H:%M"),
            # MED-005 has no practitioner-profile module yet - this
            # honestly resolves to a bare user id, per tasks/current/
            # task.md "Template variable allowlist".
            "provider_display_name": str(appointment.provider_user_id),
            "room_name": room_name,
            "service_type_name": service_type_name,
            "tenant_display_name": tenant.name,
            "cancellation_reason_category": cancellation_reason_category,
            "previous_appointment_date": None,
            "previous_appointment_time": None,
        }
        if previous_starts_at is not None:
            previous_local = previous_starts_at.astimezone(tz)
            context["previous_appointment_date"] = previous_local.strftime("%d.%m.%Y")
            context["previous_appointment_time"] = previous_local.strftime("%H:%M")
        return context

    def enqueue_appointment_event(
        self,
        *,
        tenant: Tenant,
        tenant_settings: TenantNotificationSettings,
        appointment: Appointment,
        patient: Patient | None,
        event_type: str,
        room_name: str | None,
        service_type_name: str,
        previous_starts_at: datetime | None = None,
        cancellation_reason_category: str | None = None,
        idempotency_suffix: str | None = None,
        reminder_rule_id: uuid.UUID | None = None,
        available_at: datetime | None = None,
        forced_channel: NotificationChannel | None = None,
        idempotency_key_override: str | None = None,
        template_event_type: str | None = None,
    ) -> NotificationOutbox | None:
        """Returns the created outbox row, or `None` if the event is
        gated off (settings/preference disabled, or no destination
        available for the resolved channel) - never raises for those
        expected, non-error cases. A duplicate idempotency key (a retried
        business operation at the same appointment version) is treated as
        success - the notification is already queued - and this method
        returns `None` in that case too."""
        if not tenant_settings.notifications_enabled:
            return None
        settings_toggle = _SETTINGS_TOGGLE_ATTR.get(event_type)
        if settings_toggle is not None and not getattr(tenant_settings, settings_toggle):
            return None

        preference = (
            self._preferences.get_or_create_default(tenant.id, patient.id)
            if patient is not None
            else None
        )
        preference_toggle = _PREFERENCE_TOGGLE_ATTR.get(event_type)
        if (
            preference is not None
            and preference_toggle is not None
            and not getattr(preference, preference_toggle)
        ):
            return None

        # A reminder rule pins its own channel (rule.channel) - never the
        # preference/settings-resolved default - see "Reminder rules".
        channel = forced_channel or self._resolve_channel(tenant_settings, preference)
        if not self._channel_enabled_at_tenant(tenant_settings, channel):
            return None
        if not self._channel_enabled_at_preference(preference, channel):
            return None

        destination = self._resolve_destination(appointment, patient, channel)
        if not destination:
            return None

        if idempotency_key_override is not None:
            idempotency_key = idempotency_key_override
        else:
            suffix = f":{idempotency_suffix}" if idempotency_suffix else ""
            idempotency_key = (
                f"{tenant.id}:{appointment.id}:{event_type}:{appointment.version}{suffix}"
            )
        if self._outbox.get_by_idempotency_key(tenant.id, idempotency_key) is not None:
            return None

        context = self.build_context(
            appointment=appointment,
            tenant=tenant,
            patient=patient,
            room_name=room_name,
            service_type_name=service_type_name,
            previous_starts_at=previous_starts_at,
            cancellation_reason_category=cancellation_reason_category,
        )
        locale = (preference.locale if preference is not None and preference.locale else None) or (
            tenant_settings.default_locale
        )
        try:
            resolved = self._templates.resolve_and_render(
                tenant.id,
                channel=channel,
                # A manual resend's OWN event_type ("notification.manual_
                # resend") has no template of its own - template
                # resolution always uses the original semantic event
                # (e.g. "appointment.confirmed") that the resend is
                # re-sending, so the same tenant-override/default lookup
                # applies. `event_type` on the outbox/message row itself
                # is left untouched (kept for audit/history distinctness
                # - see "Notification event types").
                event_type=template_event_type or event_type,
                locale=locale,
                context=context,
            )
        except TemplateRenderError:
            # A foundation-level configuration gap (no tenant override and
            # no built-in default for this channel/event) - never surfaced
            # as a caller-facing error from an appointment mutation; the
            # notification is simply not queued.
            return None

        encryption_key, key_id, _hmac_key = self._keys()
        try:
            ciphertext = encrypt_identifier(
                destination, key=encryption_key, key_id=key_id, aad=_aad(tenant.id, channel)
            )
        except IdentifierEncryptionError as exc:
            raise NotificationDestinationUnavailableError() from exc
        masked = mask_identifier(destination)

        payload: dict[str, object] = {
            "appointment_id": str(appointment.id),
            # Source-state snapshot at materialization time - lets the
            # dispatch worker detect a stale claimed reminder (appointment
            # rescheduled/mutated after this row was materialized) via a
            # final version/start-time comparison immediately before the
            # transport call, without any new column (see tasks/current/
            # task.md "Due-time races" / "Source metadata").
            "appointment_version": appointment.version,
            "appointment_starts_at": appointment.starts_at.isoformat(),
        }
        if patient is not None:
            payload["patient_id"] = str(patient.id)
        if reminder_rule_id is not None:
            payload["reminder_rule_id"] = str(reminder_rule_id)
        if previous_starts_at is not None:
            payload["previous_starts_at"] = previous_starts_at.isoformat()

        outbox = NotificationOutbox(
            tenant_id=tenant.id,
            aggregate_type="appointment",
            aggregate_id=appointment.id,
            event_type=event_type,
            idempotency_key=idempotency_key,
            payload=payload,
            status=OutboxStatus.PENDING,
            available_at=available_at if available_at is not None else datetime.now(UTC),
            attempt_count=0,
            max_attempts=tenant_settings.max_retry_attempts,
        )
        # `INSERT ... ON CONFLICT DO NOTHING RETURNING` - never
        # insert-then-catch: this call shares the CALLER's transaction
        # (see "Atomic outbox enqueue"), so raising/catching an
        # IntegrityError here would force a rollback() that also discards
        # the caller's not-yet-committed business mutation. A conflict
        # (a genuinely concurrent retried request racing the earlier
        # get_by_idempotency_key check) simply resolves to `None` -
        # the intended, safe outcome of a retry, per "Idempotency".
        created = self._outbox.create_if_not_exists(outbox)
        if created is None:
            return None

        self._messages.create(
            NotificationMessage(
                tenant_id=tenant.id,
                patient_id=patient.id if patient is not None else None,
                appointment_id=appointment.id,
                outbox_id=created.id,
                channel=channel,
                event_type=event_type,
                template_id=resolved.template_id,
                template_version=resolved.template_version,
                locale=locale,
                destination_ciphertext=ciphertext,
                destination_masked=masked,
                subject_rendered=resolved.rendered.subject,
                body_rendered=resolved.rendered.body,
                status=MessageStatus.QUEUED,
                idempotency_key=idempotency_key,
            )
        )
        return created
