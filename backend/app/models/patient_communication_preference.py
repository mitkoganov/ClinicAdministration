import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, String, func
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.db.base import Base
from app.models.notification_common import NotificationChannel


class PatientCommunicationPreference(Base):
    """A TRANSACTIONAL communication preference record, never a
    marketing-consent system - there is no "subscribe to newsletter"
    field, no marketing-campaign flag, and no bulk-send eligibility flag.
    A patient with every toggle disabled still receives zero
    notifications from this system; nothing here ever unlocks a bulk/
    marketing send path, because no such path exists anywhere in this
    codebase.

    A separate table from `Patient` (not columns on it) - same rationale
    MED-006 already used for `PatientIdentifier`: per-channel settings,
    consent/provenance timestamps, and future extensibility without a
    migration touching `Patient` itself. `tenant_id` is denormalized from
    `patient.tenant_id`, mirroring `PatientIdentifier.tenant_id`, so every
    query stays single-table and tenant-scoped without a join.

    If no row exists yet for a patient, the service layer treats that as
    "all defaults enabled, per tenant `default_preferred_channel`" - never
    a hard failure (see
    app.services.patient_communication_preference_service). This
    codebase's migration backfills one default-valued row per existing
    patient at migration time (safe: every value is a universal default,
    unlike duplicate-detection or identifier data)."""

    __tablename__ = "patient_communication_preferences"
    __table_args__ = (
        Index(
            "uq_patient_communication_preferences_patient",
            "patient_id",
            unique=True,
        ),
        Index("ix_patient_communication_preferences_tenant_id", "tenant_id"),
        CheckConstraint(
            "version >= 1", name="ck_patient_communication_preferences_version_positive"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id"), nullable=False
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("patients.id"), nullable=False
    )
    email_enabled: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    sms_enabled: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    preferred_channel: Mapped[NotificationChannel] = mapped_column(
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
    appointment_created_notifications_enabled: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=True
    )
    confirmation_notifications_enabled: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=True
    )
    reminder_notifications_enabled: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=True
    )
    reschedule_notifications_enabled: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=True
    )
    cancellation_notifications_enabled: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=True
    )
    # Nullable - falls back to the tenant default when unset.
    locale: Mapped[str | None] = mapped_column(String(10), nullable=True)
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
