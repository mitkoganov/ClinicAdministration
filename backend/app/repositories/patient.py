import uuid
from collections.abc import Mapping
from datetime import date

from sqlalchemy import ColumnElement, func, or_, select, update
from sqlalchemy.orm import Session

from app.models.patient import Patient, PatientStatus


class PatientRepository:
    """Every method takes `tenant_id` explicitly and issues a single query
    with `tenant_id` in the WHERE clause - no method looks a patient up by
    `id` alone, so a foreign-tenant row and a missing row always produce
    the identical "no row" result (see app.core.errors.NotFoundError)."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def get_by_id(self, tenant_id: uuid.UUID, patient_id: uuid.UUID) -> Patient | None:
        stmt = select(Patient).where(Patient.tenant_id == tenant_id, Patient.id == patient_id)
        return self._db.execute(stmt).scalar_one_or_none()

    def get_by_id_for_update(self, tenant_id: uuid.UUID, patient_id: uuid.UUID) -> Patient | None:
        """`SELECT ... FOR UPDATE` - used only where a concurrent archive
        must serialize against a concurrent read-then-use (e.g. linking an
        appointment to a patient), mirroring
        app.repositories.membership.MembershipRepository
        .lock_active_owner_ids's existing row-lock precedent."""
        stmt = (
            select(Patient)
            .where(Patient.tenant_id == tenant_id, Patient.id == patient_id)
            .with_for_update()
        )
        return self._db.execute(stmt).scalar_one_or_none()

    def list_by_tenant(
        self,
        tenant_id: uuid.UUID,
        *,
        query: str | None = None,
        patient_number: str | None = None,
        phone: str | None = None,
        email: str | None = None,
        date_of_birth: date | None = None,
        status: PatientStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Patient], int]:
        conditions = [Patient.tenant_id == tenant_id]
        if status is not None:
            conditions.append(Patient.status == status)
        else:
            # Default excludes archived patients (see task.md "Patient
            # lifecycle" - archived is opt-in via an explicit status filter).
            conditions.append(Patient.status == PatientStatus.ACTIVE)
        if query:
            conditions.append(Patient.search_name_normalized.ilike(f"%{query}%"))
        if patient_number:
            conditions.append(Patient.patient_number.ilike(f"{patient_number}%"))
        if phone:
            conditions.append(or_(Patient.primary_phone == phone, Patient.secondary_phone == phone))
        if email:
            conditions.append(Patient.email == email)
        if date_of_birth is not None:
            conditions.append(Patient.date_of_birth == date_of_birth)

        total = self._db.execute(
            select(func.count()).select_from(Patient).where(*conditions)
        ).scalar_one()
        stmt = (
            select(Patient)
            .where(*conditions)
            .order_by(Patient.last_name.asc(), Patient.first_name.asc(), Patient.id.asc())
            .limit(limit)
            .offset(offset)
        )
        items = list(self._db.execute(stmt).scalars().all())
        return items, total

    def find_duplicate_candidates(
        self,
        tenant_id: uuid.UUID,
        *,
        primary_phone: str | None,
        secondary_phone: str | None,
        email: str | None,
        search_name_normalized: str,
        date_of_birth: date | None,
        exclude_patient_id: uuid.UUID | None = None,
    ) -> list[Patient]:
        """Tenant-scoped candidate rows for the phone/email/name+DOB
        signals - scoring itself happens in
        app.services.patient_duplicate_service (pure, testable), this
        method only narrows the search space with an OR of the raw
        signals so the service can score each candidate independently."""
        phone_values = [v for v in (primary_phone, secondary_phone) if v]
        signal_conditions: list[ColumnElement[bool]] = []
        if phone_values:
            signal_conditions.append(Patient.primary_phone.in_(phone_values))
            signal_conditions.append(Patient.secondary_phone.in_(phone_values))
        if email:
            signal_conditions.append(Patient.email == email)
        if date_of_birth is not None:
            signal_conditions.append(
                (Patient.search_name_normalized == search_name_normalized)
                & (Patient.date_of_birth == date_of_birth)
            )
        signal_conditions.append(Patient.search_name_normalized == search_name_normalized)

        if not signal_conditions:
            return []

        conditions = [Patient.tenant_id == tenant_id, or_(*signal_conditions)]
        if exclude_patient_id is not None:
            conditions.append(Patient.id != exclude_patient_id)

        stmt = select(Patient).where(*conditions).limit(50)
        return list(self._db.execute(stmt).scalars().all())

    def create(self, patient: Patient) -> Patient:
        self._db.add(patient)
        self._db.flush()
        return patient

    def update_with_version(
        self,
        tenant_id: uuid.UUID,
        patient_id: uuid.UUID,
        expected_version: int,
        *,
        updated_by_user_id: uuid.UUID,
        values: Mapping[str, object],
    ) -> Patient | None:
        """Atomic `UPDATE ... WHERE version = :expected_version` - mirrors
        app.repositories.appointment.AppointmentRepository
        .update_with_version exactly."""
        stmt = (
            update(Patient)
            .where(
                Patient.tenant_id == tenant_id,
                Patient.id == patient_id,
                Patient.version == expected_version,
            )
            .values(**values, version=Patient.version + 1, updated_by_user_id=updated_by_user_id)
            .returning(Patient)
        )
        result = self._db.execute(stmt)
        updated = result.scalar_one_or_none()
        self._db.flush()
        return updated
