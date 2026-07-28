"""Shared MED-007 notification enums - kept in their own module (rather
than on any single model file) since `NotificationChannel` is referenced
by `TenantNotificationSettings`, `PatientCommunicationPreference`,
`AppointmentReminderRule`, `NotificationTemplate`, and
`NotificationMessage` alike."""

from enum import StrEnum


class NotificationChannel(StrEnum):
    EMAIL = "email"
    SMS = "sms"
    # Development/test-only transport's own channel - never used for a
    # real tenant-facing template by default (see
    # app.services.notification_transport / "Development transports").
    INTERNAL = "internal"
