import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    func,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.db.base import Base
from app.models.notification_common import NotificationChannel

MAX_TEMPLATE_SUBJECT_LENGTH = 200
MAX_TEMPLATE_BODY_LENGTH_EMAIL = 4000
MAX_TEMPLATE_BODY_LENGTH_SMS = 1600
DEFAULT_TEMPLATE_LOCALE = "bg-BG"


class NotificationTemplate(Base):
    """Tenant-scoped override of the application-level default fallback
    templates (see tasks/current/task.md "Templates" / "Default
    templates") - the built-in hardcoded `bg-BG` defaults are never
    migration-inserted seed rows; a tenant only gets a row here once an
    admin actually customizes a template.

    Unique per (tenant_id, channel, event_type, locale) among ENABLED
    templates only - a partial-unique-index shape identical to
    `AppointmentReminderRule`'s active-rule uniqueness, so editing a
    template is a plain versioned-overwrite via optimistic locking (this
    foundation's chosen approach - a full multi-version history table is
    explicit future scope)."""

    __tablename__ = "notification_templates"
    __table_args__ = (
        Index(
            "uq_notification_templates_tenant_channel_event_locale_enabled",
            "tenant_id",
            "channel",
            "event_type",
            "locale",
            unique=True,
            postgresql_where=text("enabled = true"),
        ),
        Index("ix_notification_templates_tenant_id", "tenant_id"),
        CheckConstraint(
            f"length(subject) <= {MAX_TEMPLATE_SUBJECT_LENGTH}",
            name="ck_notification_templates_subject_length",
        ),
        CheckConstraint(
            "length(body) <= "
            f"(CASE WHEN channel = 'sms' THEN {MAX_TEMPLATE_BODY_LENGTH_SMS} "
            f"ELSE {MAX_TEMPLATE_BODY_LENGTH_EMAIL} END)",
            name="ck_notification_templates_body_length",
        ),
        CheckConstraint("length(btrim(body)) > 0", name="ck_notification_templates_body_not_blank"),
        CheckConstraint("version >= 1", name="ck_notification_templates_version_positive"),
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
    event_type: Mapped[str] = mapped_column(String(60), nullable=False)
    locale: Mapped[str] = mapped_column(String(10), nullable=False, default=DEFAULT_TEMPLATE_LOCALE)
    # Nullable - SMS has no subject.
    subject: Mapped[str | None] = mapped_column(String(MAX_TEMPLATE_SUBJECT_LENGTH), nullable=True)
    body: Mapped[str] = mapped_column(Text(), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
