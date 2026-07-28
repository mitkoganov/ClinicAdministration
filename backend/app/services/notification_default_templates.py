"""Application-level default fallback templates - a small, hardcoded,
`bg-BG`-only set covering every event type/channel this task defines (see
tasks/current/task.md "Templates" / "Default templates"). Deliberately
NOT a migration-inserted seed row: the rendering service falls back to
one of these when no enabled tenant-specific template exists for a given
`(channel, event_type, locale)`. Adding other locale defaults is explicit
future scope."""

from app.models.notification_common import NotificationChannel

DEFAULT_LOCALE = "bg-BG"

# key: (channel, event_type) -> (subject | None, body)
_DEFAULT_TEMPLATES: dict[tuple[NotificationChannel, str], tuple[str | None, str]] = {
    (NotificationChannel.EMAIL, "appointment.created"): (
        "Записан час в {{ tenant_display_name }}",
        "Здравейте, {{ patient_display_name }}! Записахте час на {{ appointment_date }} "
        "в {{ appointment_time }} ч. за {{ service_type_name }}.",
    ),
    (NotificationChannel.SMS, "appointment.created"): (
        None,
        "{{ tenant_display_name }}: записан час на {{ appointment_date }} {{ appointment_time }}.",
    ),
    (NotificationChannel.EMAIL, "appointment.confirmed"): (
        "Потвърден час в {{ tenant_display_name }}",
        "Здравейте, {{ patient_display_name }}! Часът Ви на {{ appointment_date }} "
        "в {{ appointment_time }} ч. е потвърден.",
    ),
    (NotificationChannel.SMS, "appointment.confirmed"): (
        None,
        "{{ tenant_display_name }}: часът Ви на {{ appointment_date }} {{ appointment_time }} "
        "е потвърден.",
    ),
    (NotificationChannel.EMAIL, "appointment.rescheduled"): (
        "Пренасрочен час в {{ tenant_display_name }}",
        "Здравейте, {{ patient_display_name }}! Часът Ви беше пренасрочен от "
        "{{ previous_appointment_date }} {{ previous_appointment_time }} за "
        "{{ appointment_date }} {{ appointment_time }} ч.",
    ),
    (NotificationChannel.SMS, "appointment.rescheduled"): (
        None,
        "{{ tenant_display_name }}: часът Ви е пренасрочен за {{ appointment_date }} "
        "{{ appointment_time }}.",
    ),
    (NotificationChannel.EMAIL, "appointment.cancelled"): (
        "Отменен час в {{ tenant_display_name }}",
        "Здравейте, {{ patient_display_name }}! Часът Ви на {{ appointment_date }} "
        "в {{ appointment_time }} ч. беше отменен ({{ cancellation_reason_category }}).",
    ),
    (NotificationChannel.SMS, "appointment.cancelled"): (
        None,
        "{{ tenant_display_name }}: часът Ви на {{ appointment_date }} {{ appointment_time }} "
        "е отменен.",
    ),
    (NotificationChannel.EMAIL, "appointment.reminder_due"): (
        "Напомняне за час в {{ tenant_display_name }}",
        "Здравейте, {{ patient_display_name }}! Напомняме Ви за час на "
        "{{ appointment_date }} в {{ appointment_time }} ч. за {{ service_type_name }}.",
    ),
    (NotificationChannel.SMS, "appointment.reminder_due"): (
        None,
        "{{ tenant_display_name }}: напомняне за час на {{ appointment_date }} "
        "{{ appointment_time }}.",
    ),
}


def get_default_template(
    channel: NotificationChannel, event_type: str
) -> tuple[str | None, str] | None:
    return _DEFAULT_TEMPLATES.get((channel, event_type))
