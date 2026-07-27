import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.patient_identifier import PatientIdentifier, PatientIdentifierStatus


class PatientIdentifierRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def list_active_by_patient(
        self, tenant_id: uuid.UUID, patient_id: uuid.UUID
    ) -> list[PatientIdentifier]:
        stmt = select(PatientIdentifier).where(
            PatientIdentifier.tenant_id == tenant_id,
            PatientIdentifier.patient_id == patient_id,
            PatientIdentifier.status == PatientIdentifierStatus.ACTIVE,
        )
        return list(self._db.execute(stmt).scalars().all())

    def get_by_id(self, tenant_id: uuid.UUID, identifier_id: uuid.UUID) -> PatientIdentifier | None:
        stmt = select(PatientIdentifier).where(
            PatientIdentifier.tenant_id == tenant_id, PatientIdentifier.id == identifier_id
        )
        return self._db.execute(stmt).scalar_one_or_none()

    def exists_by_lookup_hash(self, tenant_id: uuid.UUID, lookup_hash: str) -> bool:
        stmt = select(PatientIdentifier.id).where(
            PatientIdentifier.tenant_id == tenant_id,
            PatientIdentifier.lookup_hash == lookup_hash,
            PatientIdentifier.status == PatientIdentifierStatus.ACTIVE,
        )
        return self._db.execute(stmt).first() is not None

    def create(self, identifier: PatientIdentifier) -> PatientIdentifier:
        self._db.add(identifier)
        self._db.flush()
        return identifier

    def mark_superseded(self, identifier: PatientIdentifier) -> None:
        identifier.status = PatientIdentifierStatus.SUPERSEDED
        self._db.flush()
