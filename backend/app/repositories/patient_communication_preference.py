import uuid
from collections.abc import Mapping

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.patient_communication_preference import PatientCommunicationPreference


class PatientCommunicationPreferenceRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def get_by_patient(
        self, tenant_id: uuid.UUID, patient_id: uuid.UUID
    ) -> PatientCommunicationPreference | None:
        stmt = select(PatientCommunicationPreference).where(
            PatientCommunicationPreference.tenant_id == tenant_id,
            PatientCommunicationPreference.patient_id == patient_id,
        )
        return self._db.execute(stmt).scalar_one_or_none()

    def get_or_create_default(
        self, tenant_id: uuid.UUID, patient_id: uuid.UUID
    ) -> PatientCommunicationPreference:
        """Idempotent get-or-create - the migration already backfills one
        default row per pre-existing patient, but a patient created after
        this task's migration still needs this fallback path (see
        tasks/current/task.md "Patient communication preferences")."""
        stmt = (
            pg_insert(PatientCommunicationPreference)
            .values(tenant_id=tenant_id, patient_id=patient_id)
            .on_conflict_do_nothing(index_elements=["patient_id"])
        )
        self._db.execute(stmt)
        self._db.flush()
        preference = self.get_by_patient(tenant_id, patient_id)
        if preference is None:
            raise RuntimeError(
                "Patient communication preference row missing immediately after upsert."
            )
        return preference

    def update_with_version(
        self,
        tenant_id: uuid.UUID,
        patient_id: uuid.UUID,
        expected_version: int,
        *,
        updated_by_user_id: uuid.UUID,
        values: Mapping[str, object],
    ) -> PatientCommunicationPreference | None:
        stmt = (
            update(PatientCommunicationPreference)
            .where(
                PatientCommunicationPreference.tenant_id == tenant_id,
                PatientCommunicationPreference.patient_id == patient_id,
                PatientCommunicationPreference.version == expected_version,
            )
            .values(
                **values,
                version=PatientCommunicationPreference.version + 1,
                updated_by_user_id=updated_by_user_id,
            )
            .returning(PatientCommunicationPreference)
        )
        result = self._db.execute(stmt)
        updated = result.scalar_one_or_none()
        self._db.flush()
        return updated
