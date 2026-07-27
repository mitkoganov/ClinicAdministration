import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.db.base import Base
from app.models.notification_common import NotificationChannel


class MessageStatus(StrEnum):
    QUEUED = "queued"
    SENDING = "sending"
    SENT = "sent"
    # Only if a transport actually reports delivery confirmation - the
    # development transport never does, so this value exists for the
    # contract but is never produced by this task's own transport.
    DELIVERED = "delivered"
    RETRY_SCHEDULED = "retry_scheduled"
    FAILED = "failed"
    CANCELLED = "cancelled"
    # A worker re-check found the message no longer eligible (see
    # "Due-time races") - distinct from CANCELLED (explicit human/system
    # cancellation): SKIPPED means "this became moot before it could be
    # sent."
    SKIPPED = "skipped"


class NotificationMessage(Base):
    """The immutable logical send record, created at outbox-enqueue time
    in the SAME transaction (the simpler foundation choice - see
    tasks/current/task.md "Notification message model"), `status`
    starting at QUEUED.

    `destination_ciphertext`/`destination_masked` protect the resolved
    destination exactly like a MED-006 national identifier (see
    app.core.identifier_encryption, app.core.identifier_masking) - the
    destination is snapshotted at creation time and never re-resolved.

    Rendered `subject_rendered`/`body_rendered` ARE persisted
    (snapshotted at creation) - auditability requires seeing exactly what
    was sent, and a later template edit must never retroactively change a
    historical message record. This content is protected by role-based
    field-level authorization (see app.api - NOTIFICATION_BODY_VISIBLE_
    ROLES), not a separate encryption layer, since (unlike a raw national
    identifier) an authorized staff member investigating a delivery issue
    legitimately needs to see it."""

    __tablename__ = "notification_messages"
    __table_args__ = (
        Index("ix_notification_messages_tenant_id", "tenant_id"),
        Index("ix_notification_messages_tenant_id_appointment_id", "tenant_id", "appointment_id"),
        Index("ix_notification_messages_tenant_id_patient_id", "tenant_id", "patient_id"),
        Index("ix_notification_messages_outbox_id", "outbox_id"),
        Index("ix_notification_messages_tenant_id_status", "tenant_id", "status"),
        CheckConstraint(
            "length(destination_ciphertext) > 0",
            name="ck_notification_messages_destination_ciphertext_not_blank",
        ),
        CheckConstraint(
            "length(destination_masked) > 0",
            name="ck_notification_messages_destination_masked_not_blank",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id"), nullable=False
    )
    patient_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("patients.id"), nullable=True
    )
    appointment_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("appointments.id"), nullable=True
    )
    outbox_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("notification_outbox.id"), nullable=False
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
    # NULL if the built-in default fallback template was used.
    template_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("notification_templates.id"), nullable=True
    )
    template_version: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    locale: Mapped[str] = mapped_column(String(10), nullable=False)
    # Versioned AEAD envelope (base64) - see app.core.identifier_encryption,
    # reused verbatim with a dedicated notification-destination key pair.
    destination_ciphertext: Mapped[str] = mapped_column(Text(), nullable=False)
    destination_masked: Mapped[str] = mapped_column(String(320), nullable=False)
    subject_rendered: Mapped[str | None] = mapped_column(String(200), nullable=True)
    body_rendered: Mapped[str] = mapped_column(Text(), nullable=False)
    status: Mapped[MessageStatus] = mapped_column(
        SAEnum(
            MessageStatus,
            name="notification_message_status",
            native_enum=False,
            length=20,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
        default=MessageStatus.QUEUED,
    )
    # Denormalized from the outbox row for direct lookup - the outbox/
    # message relationship is 1:1 in this foundation, so no separate
    # uniqueness constraint is added here (would be redundant with
    # uq_notification_outbox_tenant_idempotency_key).
    idempotency_key: Mapped[str] = mapped_column(String(300), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    queued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
