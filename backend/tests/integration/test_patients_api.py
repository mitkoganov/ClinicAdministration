import pytest

from tests.integration.conftest import dev_headers

pytestmark = pytest.mark.integration

PATIENTS_URL = "/api/v1/patients"


def _minimal_payload(**overrides):
    payload = {
        "first_name": "Georgi",
        "last_name": "Petrov",
        "primary_phone": "+359 88 999 1111",
    }
    payload.update(overrides)
    return payload


def _create(client, tenancy, actor, **overrides):
    return client.post(
        PATIENTS_URL,
        json=_minimal_payload(**overrides),
        headers=dev_headers(actor, tenancy.tenant_a.id),
    )


# --- CRUD -----------------------------------------------------------------


def test_owner_can_create_patient(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = _create(client, tenancy, tenancy.owner_a)
    assert response.status_code == 200
    body = response.json()
    assert body["patient_number"].startswith("P-")
    assert body["version"] == 1
    assert body["primary_phone"] == "+359889991111"


def test_content_editor_cannot_create_patient(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = _create(client, tenancy, tenancy.content_editor_a)
    assert response.status_code == 403


def test_auditor_cannot_create_patient(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = _create(client, tenancy, tenancy.auditor_a)
    assert response.status_code == 403


def test_operator_can_create_patient(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = _create(client, tenancy, tenancy.operator_a)
    assert response.status_code == 200


def test_get_patient(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = client.get(
        f"{PATIENTS_URL}/{patient_tenancy.patient_a.id}",
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200
    assert response.json()["first_name"] == "Ivan"


def test_cross_tenant_patient_get_is_not_found(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = client.get(
        f"{PATIENTS_URL}/{patient_tenancy.patient_a.id}",
        headers=dev_headers(tenancy.owner_b, tenancy.tenant_b.id),
    )
    assert response.status_code == 404


def test_list_patients_default_active_only(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = client.get(PATIENTS_URL, headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id))
    assert response.status_code == 200
    body = response.json()
    assert body["total"] >= 1
    assert all(item["status"] == "active" for item in body["items"])


def test_list_patients_tenant_isolated(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = client.get(PATIENTS_URL, headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id))
    names = [item["first_name"] for item in response.json()["items"]]
    assert "Maria" not in names


def test_update_patient_omitted_fields_unchanged(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={"expected_version": patient.version, "city": "Sofia"},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["city"] == "Sofia"
    assert body["primary_phone"] == "+359881234567"


def test_update_patient_explicit_null_clears_phone(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={"expected_version": patient.version, "primary_phone": None},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200
    assert response.json()["primary_phone"] is None


def test_update_patient_null_first_name_rejected(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={"expected_version": patient.version, "first_name": None},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 422


def test_update_patient_empty_payload_rejected(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={"expected_version": patient.version},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 422


def test_update_patient_stale_version_rejected(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={"expected_version": patient.version + 1, "city": "Plovdiv"},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 409
    assert response.json()["code"] == "stale_version"


# --- Minimal record ---------------------------------------------------------


def test_create_rejects_insufficient_data(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = client.post(
        PATIENTS_URL,
        json={"first_name": "No", "last_name": "Contact"},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 409
    assert response.json()["code"] == "insufficient_patient_data"


def test_create_accepts_date_of_birth_only(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = client.post(
        PATIENTS_URL,
        json={"first_name": "Dob", "last_name": "Only", "date_of_birth": "1990-01-01"},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200


# --- Patient number ---------------------------------------------------------


def test_patient_number_generated_server_side(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = _create(client, tenancy, tenancy.owner_a, patient_number="P-999999")
    assert response.status_code == 422  # extra field forbidden


def test_patient_number_unique_per_tenant_not_global(client, patient_tenancy):
    # patient_a (tenant_a) and patient_b (tenant_b) both have P-000900 in
    # the fixture itself - proves cross-tenant reuse is allowed.
    assert patient_tenancy.patient_a.patient_number == "P-000900"
    assert patient_tenancy.patient_b.patient_number == "P-000900"


# --- Archive / reactivate ---------------------------------------------------


def test_archive_and_reactivate(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    archived = client.post(
        f"{PATIENTS_URL}/{patient.id}/archive",
        json={"expected_version": patient.version, "archive_reason": "duplicate_record"},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert archived.status_code == 200
    body = archived.json()
    assert body["status"] == "archived"
    assert body["archived_at"] is not None

    reactivated = client.post(
        f"{PATIENTS_URL}/{patient.id}/reactivate",
        json={"expected_version": body["version"]},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert reactivated.status_code == 200
    assert reactivated.json()["status"] == "active"
    assert reactivated.json()["archived_at"] is None


def test_operator_cannot_archive(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    response = client.post(
        f"{PATIENTS_URL}/{patient.id}/archive",
        json={"expected_version": patient.version},
        headers=dev_headers(tenancy.operator_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 403


def test_archived_patient_excluded_from_default_list(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    client.post(
        f"{PATIENTS_URL}/{patient.id}/archive",
        json={"expected_version": patient.version},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    response = client.get(PATIENTS_URL, headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id))
    ids = [item["id"] for item in response.json()["items"]]
    assert str(patient.id) not in ids


# --- Contact visibility -----------------------------------------------------


def test_auditor_sees_restricted_no_contact_fields(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = client.get(
        f"{PATIENTS_URL}/{patient_tenancy.patient_a.id}",
        headers=dev_headers(tenancy.auditor_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200
    body = response.json()
    assert "primary_phone" not in body
    assert "email" not in body
    assert "address_line1" not in body
    assert body["patient_number"] == "P-000900"


def test_owner_sees_full_contact_fields(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = client.get(
        f"{PATIENTS_URL}/{patient_tenancy.patient_a.id}",
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    body = response.json()
    assert body["primary_phone"] == "+359881234567"
    assert body["email"] == "ivan@example.com"


def test_content_editor_cannot_read_patient(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = client.get(
        f"{PATIENTS_URL}/{patient_tenancy.patient_a.id}",
        headers=dev_headers(tenancy.content_editor_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 403


# --- Duplicate detection -----------------------------------------------------


def test_duplicate_phone_is_warned_and_blocked_by_default(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = _create(
        client,
        tenancy,
        tenancy.owner_a,
        first_name="Ivan",
        last_name="Ivanov",
        primary_phone="+359881234567",
        date_of_birth="1985-03-12",
    )
    assert response.status_code == 409
    assert response.json()["code"] == "patient_duplicate_warning"


def test_duplicate_override_by_owner_succeeds(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = _create(
        client,
        tenancy,
        tenancy.owner_a,
        first_name="Ivan",
        last_name="Ivanov",
        primary_phone="+359881234567",
        date_of_birth="1985-03-12",
        duplicate_override=True,
        override_reason="confirmed_different_person",
    )
    assert response.status_code == 200


def test_duplicate_override_by_operator_rejected(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = _create(
        client,
        tenancy,
        tenancy.operator_a,
        first_name="Ivan",
        last_name="Ivanov",
        primary_phone="+359881234567",
        date_of_birth="1985-03-12",
        duplicate_override=True,
        override_reason="confirmed_different_person",
    )
    assert response.status_code == 403


def test_duplicate_check_endpoint_returns_candidates(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = client.post(
        f"{PATIENTS_URL}/duplicate-check",
        json={
            "first_name": "Ivan",
            "last_name": "Ivanov",
            "primary_phone": "+359881234567",
        },
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200
    body = response.json()
    assert len(body["candidates"]) >= 1
    candidate = body["candidates"][0]
    assert "match_reasons" in candidate
    assert candidate["patient_number"] == "P-000900"


def test_duplicate_check_no_cross_tenant_candidates(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = client.post(
        f"{PATIENTS_URL}/duplicate-check",
        json={
            "first_name": "Maria",
            "last_name": "Petrova",
            "primary_phone": "+359882223344",
        },
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200
    assert response.json()["candidates"] == []
