import uuid
from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, validates
from sqlalchemy.types import Uuid

from app.db.base import Base
from app.models.appointment import normalize_patient_phone
from app.models.user_account import normalize_email

MAX_PATIENT_NOTES_LENGTH = 1000


class PatientStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class PatientAdministrativeSex(StrEnum):
    FEMALE = "female"
    MALE = "male"
    OTHER = "other"
    UNKNOWN = "unknown"


class Patient(Base):
    """A tenant-scoped administrative identity/contact record - the
    authoritative source for "who is this patient", distinct from the
    per-appointment contact SNAPSHOT MED-005 already captures (see
    tasks/current/task.md "Snapshot policy"). Deliberately administrative
    only: no clinical/EMR field of any kind belongs on this model (see
    task.md Non-goals).

    `version` mirrors `Appointment.version` exactly - the same optimistic-
    locking column/pattern, reused rather than reinvented (see
    app.repositories.patient.PatientRepository.update_with_version)."""

    __tablename__ = "patients"
    __table_args__ = (
        UniqueConstraint("tenant_id", "patient_number", name="uq_patients_tenant_patient_number"),
        Index("ix_patients_tenant_id", "tenant_id"),
        Index("ix_patients_tenant_id_status", "tenant_id", "status"),
        Index(
            "ix_patients_tenant_id_search_name_normalized", "tenant_id", "search_name_normalized"
        ),
        CheckConstraint("length(btrim(first_name)) > 0", name="ck_patients_first_name_not_blank"),
        CheckConstraint("length(btrim(last_name)) > 0", name="ck_patients_last_name_not_blank"),
        CheckConstraint(
            f"notes IS NULL OR length(notes) <= {MAX_PATIENT_NOTES_LENGTH}",
            name="ck_patients_notes_length",
        ),
        CheckConstraint("version >= 1", name="ck_patients_version_positive"),
        CheckConstraint(
            "length(btrim(patient_number)) > 0", name="ck_patients_patient_number_not_blank"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id"), nullable=False
    )
    # Server-generated (see app.repositories.patient_number_counter),
    # immutable, never client-supplied - unique per tenant only (never
    # global), see uq_patients_tenant_patient_number below.
    patient_number: Mapped[str] = mapped_column(String(20), nullable=False)
    first_name: Mapped[str] = mapped_column(String(200), nullable=False)
    middle_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    last_name: Mapped[str] = mapped_column(String(200), nullable=False)
    preferred_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    date_of_birth: Mapped[date | None] = mapped_column(Date(), nullable=True)
    administrative_sex: Mapped[PatientAdministrativeSex | None] = mapped_column(
        SAEnum(
            PatientAdministrativeSex,
            name="patient_administrative_sex",
            native_enum=False,
            length=20,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=True,
    )
    primary_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    secondary_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    address_line1: Mapped[str | None] = mapped_column(String(200), nullable=True)
    address_line2: Mapped[str | None] = mapped_column(String(200), nullable=True)
    city: Mapped[str | None] = mapped_column(String(120), nullable=True)
    postal_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    country_code: Mapped[str | None] = mapped_column(String(2), nullable=True)
    # Administrative front-desk context ONLY - never clinical information
    # (mirrors Appointment.notes's identical, already-documented boundary).
    notes: Mapped[str | None] = mapped_column(Text(), nullable=True)
    status: Mapped[PatientStatus] = mapped_column(
        SAEnum(
            PatientStatus,
            name="patient_status",
            native_enum=False,
            length=20,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
        default=PatientStatus.ACTIVE,
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    archive_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # A manual-review marker only (see task.md "Duplicate merge") - never
    # a live merge/redirect; no application code follows this reference.
    duplicate_of_patient_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("patients.id"), nullable=True
    )
    # Derived, indexed search representation of the name - see
    # app.core.patient_normalization.normalize_search_text. Recomputed by
    # PatientService on every create/name-affecting update (it depends on
    # first_name + last_name together, so a single-column `@validates`
    # hook cannot derive it reliably) - never independently client-set.
    search_name_normalized: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    @validates("primary_phone", "secondary_phone")
    def _validate_phone(self, key: str, value: str | None) -> str | None:
        if value is None or value.strip() == "":
            return None
        return normalize_patient_phone(value)

    @validates("email")
    def _validate_email(self, key: str, value: str | None) -> str | None:
        if value is None or value.strip() == "":
            return None
        return normalize_email(value)

    @validates("country_code")
    def _validate_country_code(self, key: str, value: str | None) -> str | None:
        if value is None or value.strip() == "":
            return None
        return value.strip().upper()
