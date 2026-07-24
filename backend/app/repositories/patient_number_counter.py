import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

_ALLOCATE_SQL = text(
    """
    INSERT INTO patient_number_counters (tenant_id, next_value)
    VALUES (:tenant_id, 2)
    ON CONFLICT (tenant_id) DO UPDATE
        SET next_value = patient_number_counters.next_value + 1
    RETURNING next_value - 1
    """
)


class PatientNumberCounterRepository:
    """A single atomic `INSERT ... ON CONFLICT ... RETURNING` statement -
    never `MAX(patient_number) + 1`. The `UPDATE` branch takes a row-level
    lock for the statement's duration, so two concurrent allocations for
    the same tenant serialize on this one row and never observe the same
    value (see tasks/current/task.md "Patient number policy")."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def allocate_next(self, tenant_id: uuid.UUID) -> int:
        result = self._db.execute(_ALLOCATE_SQL, {"tenant_id": str(tenant_id)})
        value = result.scalar_one()
        self._db.flush()
        return int(value)


def format_patient_number(value: int) -> str:
    return f"P-{value:06d}"
