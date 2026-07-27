import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Integer, String, func
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.db.base import Base
from app.models.notification_common import NotificationChannel

DEFAULT_NOTIFICATION_LOCALE = "bg-BG"


class TenantNotificationSettings(Base):
    """One row per tenant - same "exactly one" shape as
    `PatientNumberCounter`, but created EAGERLY via an idempotent
    get-or-create service method (see
    app.services.notification_settings_service) rather than lazily,
    because every notification-aware mutation path must always resolve to
    *some* settings row, never `None`.

    No provider credentials of any kind are stored here or on any other
    DB row - provider secrets belong in `Settings` (environment/secret-
    manager configuration) exclusively, mirroring MED-006's own
    encryption-key precedent. "Quiet hours" are explicitly deferred (see
    tasks/current/task.md) - no field for them exists here."""

    __tablename__ = "tenant_notification_settings"
    __table_args__ = (
        CheckConstraint(
            "reminder_grace_minutes BETWEEN 0 AND 1440",
            name="ck_tenant_notification_settings_reminder_grace_minutes_range",
        ),
        CheckConstraint(
            "max_retry_attempts BETWEEN 1 AND 20",
            name="ck_tenant_notification_settings_max_retry_attempts_range",
        ),
        CheckConstraint(
            "retry_backoff_base_seconds >= 1",
            name="ck_tenant_notification_settings_retry_backoff_positive",
        ),
        CheckConstraint(
            "worker_batch_size BETWEEN 1 AND 200",
            name="ck_tenant_notification_settings_worker_batch_size_range",
        ),
        CheckConstraint("version >= 1", name="ck_tenant_notification_settings_version_positive"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id"), primary_key=True
    )
    notifications_enabled: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    email_enabled: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    # SMS requires a real provider far more often than email does -
    # default it off.
    sms_enabled: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=False)
    automatic_confirmation_enabled: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False
    )
    appointment_created_notification_enabled: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=True
    )
    confirmation_notification_enabled: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=True
    )
    reschedule_notification_enabled: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=True
    )
    cancellation_notification_enabled: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=True
    )
    reminder_notifications_enabled: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=True
    )
    default_preferred_channel: Mapped[NotificationChannel] = mapped_column(
        SAEnum(
            NotificationChannel,
            name="notification_channel",
            native_enum=False,
            length=20,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
        default=NotificationChannel.EMAIL,
    )
    sender_display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # How long past a reminder's due time it may still be sent before
    # being skipped as stale - see tasks/current/task.md "Due-time races".
    reminder_grace_minutes: Mapped[int] = mapped_column(Integer(), nullable=False, default=15)
    max_retry_attempts: Mapped[int] = mapped_column(Integer(), nullable=False, default=5)
    retry_backoff_base_seconds: Mapped[int] = mapped_column(Integer(), nullable=False, default=60)
    worker_batch_size: Mapped[int] = mapped_column(Integer(), nullable=False, default=20)
    default_locale: Mapped[str] = mapped_column(
        String(10), nullable=False, default=DEFAULT_NOTIFICATION_LOCALE
    )
    version: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
