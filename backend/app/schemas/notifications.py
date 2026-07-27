import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.notification_common import NotificationChannel
from app.models.notification_delivery_attempt import DeliveryOutcome
from app.models.notification_message import MessageStatus
from app.models.reminder_rule import MAX_REMINDER_OFFSET_MINUTES, MIN_REMINDER_OFFSET_MINUTES

# --- Tenant notification settings --------------------------------------


class TenantNotificationSettingsRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    tenant_id: uuid.UUID
    notifications_enabled: bool
    email_enabled: bool
    sms_enabled: bool
    automatic_confirmation_enabled: bool
    appointment_created_notification_enabled: bool
    confirmation_notification_enabled: bool
    reschedule_notification_enabled: bool
    cancellation_notification_enabled: bool
    reminder_notifications_enabled: bool
    default_preferred_channel: NotificationChannel
    sender_display_name: str | None
    reminder_grace_minutes: int
    max_retry_attempts: int
    retry_backoff_base_seconds: int
    worker_batch_size: int
    default_locale: str
    version: int
    created_at: datetime
    updated_at: datetime


class TenantNotificationSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    notifications_enabled: bool | None = None
    email_enabled: bool | None = None
    sms_enabled: bool | None = None
    automatic_confirmation_enabled: bool | None = None
    appointment_created_notification_enabled: bool | None = None
    confirmation_notification_enabled: bool | None = None
    reschedule_notification_enabled: bool | None = None
    cancellation_notification_enabled: bool | None = None
    reminder_notifications_enabled: bool | None = None
    default_preferred_channel: NotificationChannel | None = None
    sender_display_name: str | None = Field(default=None, max_length=200)
    reminder_grace_minutes: int | None = Field(default=None, ge=0, le=1440)
    max_retry_attempts: int | None = Field(default=None, ge=1, le=20)
    retry_backoff_base_seconds: int | None = Field(default=None, ge=1)
    worker_batch_size: int | None = Field(default=None, ge=1, le=200)
    default_locale: str | None = Field(default=None, max_length=10)

    def to_values(self) -> dict[str, object]:
        return self.model_dump(exclude={"expected_version"}, exclude_none=True)


# --- Reminder rules -----------------------------------------------------


class AppointmentReminderRuleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    channel: NotificationChannel
    offset_minutes: int
    enabled: bool
    event_type: str
    priority: int
    version: int
    created_at: datetime
    updated_at: datetime


class AppointmentReminderRuleList(BaseModel):
    items: list[AppointmentReminderRuleRead]
    total: int
    limit: int
    offset: int


class AppointmentReminderRuleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: NotificationChannel
    offset_minutes: int = Field(ge=MIN_REMINDER_OFFSET_MINUTES, le=MAX_REMINDER_OFFSET_MINUTES)
    enabled: bool = True
    priority: int = 0


class AppointmentReminderRuleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    channel: NotificationChannel | None = None
    offset_minutes: int | None = Field(
        default=None, ge=MIN_REMINDER_OFFSET_MINUTES, le=MAX_REMINDER_OFFSET_MINUTES
    )
    priority: int | None = None

    def to_values(self) -> dict[str, object]:
        return self.model_dump(exclude={"expected_version"}, exclude_none=True)


class ReminderRuleVersionedActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int


# --- Notification templates ---------------------------------------------


class NotificationTemplateRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    channel: NotificationChannel
    event_type: str
    locale: str
    subject: str | None
    body: str
    enabled: bool
    version: int
    created_at: datetime
    updated_at: datetime


class NotificationTemplateList(BaseModel):
    items: list[NotificationTemplateRead]
    total: int
    limit: int
    offset: int


class NotificationTemplateCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: NotificationChannel
    event_type: str = Field(min_length=1, max_length=60)
    locale: str = Field(default="bg-BG", max_length=10)
    subject: str | None = Field(default=None, max_length=200)
    body: str = Field(min_length=1, max_length=4000)
    enabled: bool = True


class NotificationTemplateUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    subject: str | None = Field(default=None, max_length=200)
    body: str | None = Field(default=None, min_length=1, max_length=4000)
    enabled: bool | None = None

    def to_values(self) -> dict[str, object]:
        return self.model_dump(exclude={"expected_version"}, exclude_none=True)


class NotificationTemplatePreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: NotificationChannel
    event_type: str = Field(min_length=1, max_length=60)
    locale: str = Field(default="bg-BG", max_length=10)
    # If provided, preview against a REAL appointment's context - only
    # for a caller who could already view that appointment (see
    # NOTIFICATION_TEMPLATE_PREVIEW_REAL_ROLES). If omitted, the
    # synthetic placeholder context is used (always available to any
    # role permitted to view templates).
    appointment_id: uuid.UUID | None = None


class NotificationTemplatePreviewResponse(BaseModel):
    subject: str | None
    body: str


# --- Notification messages / history -------------------------------------


class NotificationDeliveryAttemptRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    attempt_number: int
    transport: str
    started_at: datetime
    completed_at: datetime | None
    outcome: DeliveryOutcome
    retryable: bool
    error_code: str | None
    sanitized_error: str | None


class NotificationMessageRestrictedRead(BaseModel):
    """For AUDITOR and any other caller without
    `NOTIFICATION_BODY_VISIBLE_ROLES` - masked destination, no rendered
    body, sanitized status only. Never includes delivery-attempt
    `response_metadata`/raw provider fields."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    appointment_id: uuid.UUID | None
    patient_id: uuid.UUID | None
    channel: NotificationChannel
    event_type: str
    locale: str
    destination_masked: str
    status: MessageStatus
    created_at: datetime
    queued_at: datetime
    sent_at: datetime | None
    delivered_at: datetime | None
    failed_at: datetime | None
    cancelled_at: datetime | None


class NotificationMessageDetailRead(NotificationMessageRestrictedRead):
    """Only for `NOTIFICATION_BODY_VISIBLE_ROLES` - includes the rendered
    body/subject and full delivery-attempt history."""

    subject_rendered: str | None = None
    body_rendered: str = ""
    attempts: list[NotificationDeliveryAttemptRead] = Field(default_factory=list)


class NotificationMessageList(BaseModel):
    items: list[NotificationMessageRestrictedRead | NotificationMessageDetailRead]
    total: int
    limit: int
    offset: int


class NotificationResendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason_category: str = Field(min_length=1, max_length=300)


class NotificationSendReminderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_id: uuid.UUID | None = None


# --- Patient communication preferences -----------------------------------


class PatientCommunicationPreferenceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    patient_id: uuid.UUID
    email_enabled: bool
    sms_enabled: bool
    preferred_channel: NotificationChannel
    appointment_created_notifications_enabled: bool
    confirmation_notifications_enabled: bool
    reminder_notifications_enabled: bool
    reschedule_notifications_enabled: bool
    cancellation_notifications_enabled: bool
    locale: str | None
    version: int
    created_at: datetime
    updated_at: datetime


class PatientCommunicationPreferenceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    email_enabled: bool | None = None
    sms_enabled: bool | None = None
    preferred_channel: NotificationChannel | None = None
    appointment_created_notifications_enabled: bool | None = None
    confirmation_notifications_enabled: bool | None = None
    reminder_notifications_enabled: bool | None = None
    reschedule_notifications_enabled: bool | None = None
    cancellation_notifications_enabled: bool | None = None
    locale: str | None = Field(default=None, max_length=10)

    def to_values(self) -> dict[str, object]:
        return self.model_dump(exclude={"expected_version"}, exclude_none=True)
