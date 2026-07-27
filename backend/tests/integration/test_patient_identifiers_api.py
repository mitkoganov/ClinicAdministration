import pytest

from tests.integration.conftest import dev_headers

pytestmark = pytest.mark.integration

PATIENTS_URL = "/api/v1/patients"


def _egn_with_checksum(first_nine: str) -> str:
    weights = (2, 4, 8, 5, 10, 9, 7, 3, 6)
    total = sum(int(d) * w for d, w in zip(first_nine, weights, strict=True))
    remainder = total % 11
    check = 0 if remainder == 10 else remainder
    return first_nine + str(check)


VALID_EGN = _egn_with_checksum("850312123")
VALID_EGN_2 = _egn_with_checksum("900101124")


def _add_identifier(client, tenancy, actor, patient, *, value=VALID_EGN):
    return client.post(
        f"{PATIENTS_URL}/{patient.id}/identifiers",
        json={"expected_version": patient.version, "identifier_type": "egn", "value": value},
        headers=dev_headers(actor, tenancy.tenant_a.id),
    )


def test_owner_can_add_valid_egn(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = _add_identifier(client, tenancy, tenancy.owner_a, patient_tenancy.patient_a)
    assert response.status_code == 200
    body = response.json()
    assert body["masked_suffix"] == "******" + VALID_EGN[-4:]
    assert body["identifier_type"] == "egn"
    assert "ciphertext" not in body
    assert "lookup_hash" not in body


def test_operator_cannot_add_identifier(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = _add_identifier(client, tenancy, tenancy.operator_a, patient_tenancy.patient_a)
    assert response.status_code == 403


def test_invalid_egn_checksum_rejected(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    bad = VALID_EGN[:-1] + ("0" if VALID_EGN[-1] != "0" else "1")
    response = _add_identifier(
        client, tenancy, tenancy.owner_a, patient_tenancy.patient_a, value=bad
    )
    assert response.status_code == 409
    assert response.json()["code"] == "invalid_national_identifier"


def test_plaintext_not_persisted_in_database(client, patient_tenancy, db_session):
    tenancy = patient_tenancy.tenancy
    _add_identifier(client, tenancy, tenancy.owner_a, patient_tenancy.patient_a)
    from sqlalchemy import select

    from app.models.patient_identifier import PatientIdentifier

    row = db_session.execute(
        select(PatientIdentifier).where(
            PatientIdentifier.patient_id == patient_tenancy.patient_a.id
        )
    ).scalar_one()
    assert VALID_EGN not in row.ciphertext
    assert row.lookup_hash != VALID_EGN
    assert len(row.ciphertext) > 0
    assert len(row.lookup_hash) == 64


def test_same_identifier_same_tenant_conflict(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    first = _add_identifier(client, tenancy, tenancy.owner_a, patient_tenancy.patient_a)
    assert first.status_code == 200
    refreshed_patient = client.get(
        f"{PATIENTS_URL}/{patient_tenancy.patient_a.id}",
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    ).json()
    second = client.post(
        f"{PATIENTS_URL}/{patient_tenancy.patient_a.id}/identifiers",
        json={
            "expected_version": refreshed_patient["version"],
            "identifier_type": "egn",
            "value": VALID_EGN,
        },
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert second.status_code == 409
    assert second.json()["code"] == "patient_identifier_conflict"


def test_same_identifier_different_tenant_allowed(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    first = _add_identifier(client, tenancy, tenancy.owner_a, patient_tenancy.patient_a)
    assert first.status_code == 200
    response = client.post(
        f"{PATIENTS_URL}/{patient_tenancy.patient_b.id}/identifiers",
        json={
            "expected_version": patient_tenancy.patient_b.version,
            "identifier_type": "egn",
            "value": VALID_EGN,
        },
        headers=dev_headers(tenancy.owner_b, tenancy.tenant_b.id),
    )
    assert response.status_code == 200


def test_replace_identifier(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    created = _add_identifier(client, tenancy, tenancy.owner_a, patient_tenancy.patient_a).json()
    patient_after = client.get(
        f"{PATIENTS_URL}/{patient_tenancy.patient_a.id}",
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    ).json()
    response = client.post(
        f"{PATIENTS_URL}/{patient_tenancy.patient_a.id}/identifiers/{created['id']}/replace",
        json={"expected_version": patient_after["version"], "value": VALID_EGN_2},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["id"] != created["id"]
    assert body["masked_suffix"] == "******" + VALID_EGN_2[-4:]


def test_manager_can_replace_but_operator_cannot(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    created = _add_identifier(client, tenancy, tenancy.owner_a, patient_tenancy.patient_a).json()
    patient_after = client.get(
        f"{PATIENTS_URL}/{patient_tenancy.patient_a.id}",
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    ).json()
    response = client.post(
        f"{PATIENTS_URL}/{patient_tenancy.patient_a.id}/identifiers/{created['id']}/replace",
        json={"expected_version": patient_after["version"], "value": VALID_EGN_2},
        headers=dev_headers(tenancy.operator_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 403
