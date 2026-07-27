import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, func, text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.db.base import Base


class PatientIdentifierType(StrEnum):
    EGN = "egn"
    LNCH = "lnch"
    FOREIGN = "foreign"
    OTHER = "other"


class PatientIdentifierStatus(StrEnum):
    ACTIVE = "active"
    SUPERSEDED = "superseded"


class PatientIdentifier(Base):
    """A national/administrative identifier for a `Patient`, stored ONLY as
    an authenticated ciphertext + a keyed HMAC lookup digest + a
    pre-computed masked suffix - there is no plaintext column anywhere on
    this table (see app.core.identifier_encryption /
    app.core.identifier_hmac / app.core.identifier_masking, and
    tasks/current/task.md "National identifiers"). A separate table from
    `Patient` (not columns on it) so a patient can carry more than one
    identifier type/history entry without a schema migration touching
    `Patient` itself.

    `tenant_id` is deliberately denormalized from `patient.tenant_id` (like
    `Appointment.tenant_id` is denormalized from its service/room chain) so
    every uniqueness/lookup query stays single-table and tenant-scoped
    without a join."""

    __tablename__ = "patient_identifiers"
    __table_args__ = (
        # Partial unique index: uniqueness applies only among ACTIVE
        # identifiers within a tenant - a SUPERSEDED one no longer blocks
        # reuse of the same lookup_hash. Postgres-specific `postgresql_where`.
        Index(
            "uq_patient_identifiers_tenant_lookup_hash_active",
            "tenant_id",
            "lookup_hash",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        Index("ix_patient_identifiers_patient_id", "patient_id"),
        Index("ix_patient_identifiers_tenant_id", "tenant_id"),
        CheckConstraint(
            "length(ciphertext) > 0", name="ck_patient_identifiers_ciphertext_not_blank"
        ),
        CheckConstraint(
            "length(lookup_hash) > 0", name="ck_patient_identifiers_lookup_hash_not_blank"
        ),
        CheckConstraint(
            "length(masked_suffix) > 0", name="ck_patient_identifiers_masked_suffix_not_blank"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id"), nullable=False
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("patients.id"), nullable=False
    )
    identifier_type: Mapped[PatientIdentifierType] = mapped_column(
        SAEnum(
            PatientIdentifierType,
            name="patient_identifier_type",
            native_enum=False,
            length=20,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
    )
    # Versioned AEAD envelope (base64) - see app.core.identifier_encryption.
    ciphertext: Mapped[str] = mapped_column(Text(), nullable=False)
    # Keyed HMAC-SHA256 hex digest - see app.core.identifier_hmac. Never
    # the raw identifier, never returned to any API response.
    lookup_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # Pre-computed at write time - see app.core.identifier_masking. Never
    # recomputed on read, never a source for decrypting anything.
    masked_suffix: Mapped[str] = mapped_column(String(20), nullable=False)
    issuing_country: Mapped[str | None] = mapped_column(String(2), nullable=True)
    status: Mapped[PatientIdentifierStatus] = mapped_column(
        SAEnum(
            PatientIdentifierStatus,
            name="patient_identifier_status",
            native_enum=False,
            length=20,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
        default=PatientIdentifierStatus.ACTIVE,
    )
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
