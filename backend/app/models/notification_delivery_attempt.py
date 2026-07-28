import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.db.base import Base


class DeliveryOutcome(StrEnum):
    SUCCESS = "success"
    RETRYABLE_FAILURE = "retryable_failure"
    PERMANENT_FAILURE = "permanent_failure"
    CANCELLED = "cancelled"


class NotificationDeliveryAttempt(Base):
    """One row per transport-send attempt for a `NotificationMessage`.
    Never persists: raw provider response bodies that might contain PII,
    credentials, auth headers, the full destination, or a duplicate copy
    of the rendered message (that already lives on `NotificationMessage`).
    `sanitized_error` is a short, provider-agnostic description - never a
    raw provider exception message (see
    app.services.notification_transport)."""

    __tablename__ = "notification_delivery_attempts"
    __table_args__ = (
        Index("ix_notification_delivery_attempts_tenant_id", "tenant_id"),
        Index("ix_notification_delivery_attempts_message_id", "message_id"),
        CheckConstraint(
            "attempt_number >= 1", name="ck_notification_delivery_attempts_attempt_number_positive"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id"), nullable=False
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("notification_messages.id"), nullable=False
    )
    attempt_number: Mapped[int] = mapped_column(Integer(), nullable=False)
    # e.g. "development_capture", "development_console" - see
    # "Development transports".
    transport: Mapped[str] = mapped_column(String(60), nullable=False)
    provider_message_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    outcome: Mapped[DeliveryOutcome] = mapped_column(
        SAEnum(
            DeliveryOutcome,
            name="notification_delivery_outcome",
            native_enum=False,
            length=20,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
    )
    retryable: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=False)
    error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    sanitized_error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # Only safe, non-PII fields (e.g. a provider's rate-limit-remaining
    # header) - never headers containing credentials or the destination.
    response_metadata: Mapped[dict[str, object] | None] = mapped_column(JSONB(), nullable=True)
