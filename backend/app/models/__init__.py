"""Import every ORM model module here so Alembic autogenerate (which only
walks `Base.metadata`) picks up new tables. `app.db.base` imports this
package for the same reason."""

from app.models.appointment import Appointment, AppointmentStatus
from app.models.appointment_service_type import AppointmentServiceType, ServiceTypeStatus
from app.models.auth_session import AuthSession
from app.models.calendar_block import CalendarBlock, CalendarBlockType
from app.models.clinic_room import ClinicRoom, ClinicRoomStatus
from app.models.membership import MembershipRole, MembershipStatus, TenantMembership
from app.models.notification_common import NotificationChannel
from app.models.notification_delivery_attempt import DeliveryOutcome, NotificationDeliveryAttempt
from app.models.notification_message import MessageStatus, NotificationMessage
from app.models.notification_outbox import NotificationOutbox, OutboxStatus
from app.models.notification_settings import TenantNotificationSettings
from app.models.notification_template import NotificationTemplate
from app.models.one_time_token import OneTimeToken, TokenPurpose
from app.models.patient import Patient, PatientAdministrativeSex, PatientStatus
from app.models.patient_communication_preference import PatientCommunicationPreference
from app.models.patient_identifier import (
    PatientIdentifier,
    PatientIdentifierStatus,
    PatientIdentifierType,
)
from app.models.patient_number_counter import PatientNumberCounter
from app.models.provider_schedule import ProviderSchedule, ProviderScheduleStatus, ScheduleBreak
from app.models.reminder_rule import AppointmentReminderRule
from app.models.tenant import Tenant, TenantStatus
from app.models.tenant_scoped_record import TenantScopedRecord
from app.models.user_account import EmailVerificationState, UserAccount, UserAccountStatus

__all__ = [
    "Appointment",
    "AppointmentReminderRule",
    "AppointmentServiceType",
    "AppointmentStatus",
    "AuthSession",
    "CalendarBlock",
    "CalendarBlockType",
    "ClinicRoom",
    "ClinicRoomStatus",
    "DeliveryOutcome",
    "EmailVerificationState",
    "MembershipRole",
    "MembershipStatus",
    "MessageStatus",
    "NotificationChannel",
    "NotificationDeliveryAttempt",
    "NotificationMessage",
    "NotificationOutbox",
    "NotificationTemplate",
    "OneTimeToken",
    "OutboxStatus",
    "Patient",
    "PatientAdministrativeSex",
    "PatientCommunicationPreference",
    "PatientIdentifier",
    "PatientIdentifierStatus",
    "PatientIdentifierType",
    "PatientNumberCounter",
    "PatientStatus",
    "ProviderSchedule",
    "ProviderScheduleStatus",
    "ScheduleBreak",
    "ServiceTypeStatus",
    "Tenant",
    "TenantMembership",
    "TenantNotificationSettings",
    "TenantScopedRecord",
    "TenantStatus",
    "TokenPurpose",
    "UserAccount",
    "UserAccountStatus",
]
