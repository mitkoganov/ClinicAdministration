import uuid

from sqlalchemy import BigInteger, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.db.base import Base


class PatientNumberCounter(Base):
    """One row per tenant, allocated lazily via a single atomic
    `INSERT ... ON CONFLICT ... DO UPDATE ... RETURNING` statement (see
    app.repositories.patient_number_counter) - never `MAX(patient_number) +
    1`. `tenant_id` is both the primary key and the FK: exactly one counter
    per tenant, by construction."""

    __tablename__ = "patient_number_counters"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id"), primary_key=True
    )
    next_value: Mapped[int] = mapped_column(BigInteger(), nullable=False, default=1)
