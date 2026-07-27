import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    func,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.db.base import Base
from app.models.notification_common import NotificationChannel

# 15 minutes to 30 days - a deliberate, conservative default a tenant
# cannot exceed, not an arbitrary guess: reminding less than 15 minutes
# ahead is operationally useless given realistic delivery latency, and
# more than 30 days ahead is outside any reasonable appointment-booking
# horizon this product already enforces elsewhere (MAX_BOOKING_HORIZON_
# DAYS = 365 in AppointmentService, so 30 days is comfortably inside it).
MIN_REMINDER_OFFSET_MINUTES = 15
MAX_REMINDER_OFFSET_MINUTES = 43200

# A single reminder event type for this foundation - multiple rules per
# channel/offset are supported, but every one of them fires this same
# business event key.
REMINDER_EVENT_TYPE = "appointment.reminder_due"


class AppointmentReminderRule(Base):
    """Tenant-scoped configuration of when/how a reminder is sent ahead
    of an appointment's `starts_at`. See tasks/current/task.md "Reminder
    rules" / "Tenant timezone and DST" - the offset is always computed
    against the UTC-aware `starts_at` instant, never a naive local time."""

    __tablename__ = "appointment_reminder_rules"
    __table_args__ = (
        Index(
            "uq_appointment_reminder_rules_tenant_channel_offset_active",
            "tenant_id",
            "channel",
            "offset_minutes",
            unique=True,
            postgresql_where=text("enabled = true"),
        ),
        Index("ix_appointment_reminder_rules_tenant_id", "tenant_id"),
        CheckConstraint(
            f"offset_minutes BETWEEN {MIN_REMINDER_OFFSET_MINUTES} AND "
            f"{MAX_REMINDER_OFFSET_MINUTES}",
            name="ck_appointment_reminder_rules_offset_range",
        ),
        CheckConstraint("version >= 1", name="ck_appointment_reminder_rules_version_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id"), nullable=False
    )
    channel: Mapped[NotificationChannel] = mapped_column(
        SAEnum(
            NotificationChannel,
            name="notification_channel",
            native_enum=False,
            length=20,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
    )
    offset_minutes: Mapped[int] = mapped_column(Integer(), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    # Fixed to REMINDER_EVENT_TYPE for this foundation - a single reminder
    # event type, multiple rules per channel/offset. Stored (rather than
    # hardcoded everywhere) so a future task can add a second reminder
    # event type without a schema change.
    event_type: Mapped[str] = mapped_column(String(60), nullable=False, default=REMINDER_EVENT_TYPE)
    # Ordering hint only, never a uniqueness key.
    priority: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
