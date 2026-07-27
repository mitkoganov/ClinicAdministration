"""MED-006 test fixtures - built on top of `tests.factories`' `tenancy`
fixture, never a separate identity system."""

from dataclasses import dataclass

import pytest
from sqlalchemy.orm import Session

from app.core.patient_normalization import normalize_search_text
from app.models.patient import Patient, PatientStatus
from tests.factories import Tenancy


@dataclass
class PatientTenancy:
    tenancy: Tenancy
    patient_a: Patient
    patient_b: Patient


@pytest.fixture
def patient_tenancy(db_session: Session, tenancy: Tenancy) -> PatientTenancy:
    db = db_session

    # Deliberately NOT "P-000001" - that value would collide with the
    # first real allocation the counter (starting fresh) would hand out
    # to any test that goes through PatientService.create() in the same
    # tenant (see app.repositories.patient_number_counter).
    patient_a = Patient(
        tenant_id=tenancy.tenant_a.id,
        patient_number="P-000900",
        first_name="Ivan",
        last_name="Ivanov",
        primary_phone="+359881234567",
        email="ivan@example.com",
        status=PatientStatus.ACTIVE,
        search_name_normalized=normalize_search_text("Ivan Ivanov"),
        created_by_user_id=tenancy.owner_a,
        version=1,
    )
    patient_b = Patient(
        tenant_id=tenancy.tenant_b.id,
        patient_number="P-000900",
        first_name="Maria",
        last_name="Petrova",
        primary_phone="+359882223344",
        email="maria@example.com",
        status=PatientStatus.ACTIVE,
        search_name_normalized=normalize_search_text("Maria Petrova"),
        created_by_user_id=tenancy.owner_b,
        version=1,
    )
    db.add_all([patient_a, patient_b])
    db.flush()

    return PatientTenancy(tenancy=tenancy, patient_a=patient_a, patient_b=patient_b)
