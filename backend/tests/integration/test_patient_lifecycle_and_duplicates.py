"""Repair-round regression tests for MED-006 Codex findings:
1. Patient update must re-run duplicate detection (self-excluded).
2. Create/update must reject a future date_of_birth.
3. Archive/reactivate must reject no-op/invalid lifecycle transitions.
"""

from datetime import date, timedelta

import pytest

from tests.integration.conftest import dev_headers

pytestmark = pytest.mark.integration

PATIENTS_URL = "/api/v1/patients"


def _create(client, tenancy, actor, **overrides):
    payload = {
        "first_name": "Second",
        "last_name": "Patient",
        "primary_phone": "+359889990000",
        "email": "second@example.com",
    }
    payload.update(overrides)
    return client.post(PATIENTS_URL, json=payload, headers=dev_headers(actor, tenancy.tenant_a.id))


# --- Finding 1: duplicate detection on update -------------------------------


def test_update_phone_to_match_another_patient_is_blocked(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    other = _create(
        client, tenancy, tenancy.owner_a, first_name=patient.first_name, last_name=patient.last_name
    ).json()

    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={"expected_version": patient.version, "primary_phone": other["primary_phone"]},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 409
    assert response.json()["code"] == "patient_duplicate_warning"


def test_update_email_to_match_another_patient_is_blocked(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    other = _create(
        client, tenancy, tenancy.owner_a, first_name=patient.first_name, last_name=patient.last_name
    ).json()

    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={"expected_version": patient.version, "email": other["email"]},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 409
    assert response.json()["code"] == "patient_duplicate_warning"


def test_update_name_and_dob_to_match_another_patient_is_blocked(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    _create(
        client,
        tenancy,
        tenancy.owner_a,
        first_name="Unique",
        last_name="Person",
        date_of_birth="1985-03-12",
    ).json()

    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={
            "expected_version": patient.version,
            "first_name": "Unique",
            "last_name": "Person",
            "date_of_birth": "1985-03-12",
        },
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 409
    assert response.json()["code"] == "patient_duplicate_warning"


def test_patient_is_not_its_own_duplicate(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    # Re-submitting the patient's own unchanged phone must never trip
    # duplicate detection against itself.
    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={"expected_version": patient.version, "primary_phone": patient.primary_phone},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200


def test_update_unrelated_address_field_never_triggers_duplicate_check(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    _create(client, tenancy, tenancy.owner_a)  # a candidate that WOULD match on name/phone

    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={"expected_version": patient.version, "city": "Plovdiv"},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200
    assert response.json()["city"] == "Plovdiv"


def test_owner_override_update_succeeds(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    other = _create(
        client, tenancy, tenancy.owner_a, first_name=patient.first_name, last_name=patient.last_name
    ).json()

    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={
            "expected_version": patient.version,
            "primary_phone": other["primary_phone"],
            "duplicate_override": True,
            "override_reason": "confirmed_different_person",
        },
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200
    assert response.json()["primary_phone"] == other["primary_phone"]


def test_manager_override_update_succeeds(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    other = _create(
        client, tenancy, tenancy.owner_a, first_name=patient.first_name, last_name=patient.last_name
    ).json()

    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={
            "expected_version": patient.version,
            "primary_phone": other["primary_phone"],
            "duplicate_override": True,
            "override_reason": "confirmed_different_person",
        },
        headers=dev_headers(tenancy.manager_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200


def test_override_without_reason_is_rejected(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    other = _create(
        client, tenancy, tenancy.owner_a, first_name=patient.first_name, last_name=patient.last_name
    ).json()

    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={
            "expected_version": patient.version,
            "primary_phone": other["primary_phone"],
            "duplicate_override": True,
        },
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 409


def test_operator_override_is_rejected(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    other = _create(
        client, tenancy, tenancy.owner_a, first_name=patient.first_name, last_name=patient.last_name
    ).json()

    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={
            "expected_version": patient.version,
            "primary_phone": other["primary_phone"],
            "duplicate_override": True,
            "override_reason": "confirmed_different_person",
        },
        headers=dev_headers(tenancy.operator_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 403


def test_auditor_cannot_update_patient(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={"expected_version": patient.version, "city": "Varna"},
        headers=dev_headers(tenancy.auditor_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 403


def test_content_editor_cannot_update_patient(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={"expected_version": patient.version, "city": "Varna"},
        headers=dev_headers(tenancy.content_editor_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 403


def test_rejected_duplicate_update_does_not_change_patient_or_version(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    other = _create(
        client, tenancy, tenancy.owner_a, first_name=patient.first_name, last_name=patient.last_name
    ).json()

    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={"expected_version": patient.version, "primary_phone": other["primary_phone"]},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 409

    refetched = client.get(
        f"{PATIENTS_URL}/{patient.id}", headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id)
    ).json()
    assert refetched["primary_phone"] == patient.primary_phone
    assert refetched["version"] == patient.version


def test_cross_tenant_patient_never_a_duplicate_candidate(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient_a = patient_tenancy.patient_a
    patient_b = patient_tenancy.patient_b

    # patient_b lives in tenant_b with a distinct phone/email - updating
    # patient_a (tenant_a) to patient_b's exact phone must never be
    # blocked, since duplicate matching is tenant-scoped only.
    response = client.patch(
        f"{PATIENTS_URL}/{patient_a.id}",
        json={"expected_version": patient_a.version, "primary_phone": patient_b.primary_phone},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200


# --- Finding 2: future date_of_birth -----------------------------------------


def _tomorrow_iso() -> str:
    return (date.today() + timedelta(days=2)).isoformat()


def test_create_with_future_dob_rejected(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = client.post(
        PATIENTS_URL,
        json={"first_name": "Future", "last_name": "Baby", "date_of_birth": _tomorrow_iso()},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 409
    assert response.json()["code"] == "invalid_date_of_birth"


def test_create_with_today_dob_accepted(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = client.post(
        PATIENTS_URL,
        json={
            "first_name": "Born",
            "last_name": "Today",
            "date_of_birth": date.today().isoformat(),
        },
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200


def test_update_to_future_dob_rejected(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={"expected_version": patient.version, "date_of_birth": _tomorrow_iso()},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 409
    assert response.json()["code"] == "invalid_date_of_birth"


def test_update_to_today_dob_accepted(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={"expected_version": patient.version, "date_of_birth": date.today().isoformat()},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200


def test_update_omitted_dob_stays_unchanged(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    response = client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={"expected_version": patient.version, "city": "Burgas"},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200
    assert response.json()["date_of_birth"] == patient.date_of_birth


def test_rejected_future_dob_does_not_create_patient(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    headers = dev_headers(tenancy.owner_a, tenancy.tenant_a.id)
    before = client.get(PATIENTS_URL, headers=headers).json()
    client.post(
        PATIENTS_URL,
        json={"first_name": "Future", "last_name": "Ghost", "date_of_birth": _tomorrow_iso()},
        headers=headers,
    )
    after = client.get(PATIENTS_URL, headers=headers).json()
    assert after["total"] == before["total"]


def test_rejected_future_dob_update_does_not_change_version(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    client.patch(
        f"{PATIENTS_URL}/{patient.id}",
        json={"expected_version": patient.version, "date_of_birth": _tomorrow_iso()},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    refetched = client.get(
        f"{PATIENTS_URL}/{patient.id}", headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id)
    ).json()
    assert refetched["version"] == patient.version


# --- Finding 3: lifecycle transitions ----------------------------------------


def test_archive_active_patient_succeeds(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    response = client.post(
        f"{PATIENTS_URL}/{patient.id}/archive",
        json={"expected_version": patient.version},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200
    assert response.json()["status"] == "archived"


def test_archive_already_archived_is_conflict(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    archived = client.post(
        f"{PATIENTS_URL}/{patient.id}/archive",
        json={"expected_version": patient.version},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    ).json()

    second = client.post(
        f"{PATIENTS_URL}/{patient.id}/archive",
        json={"expected_version": archived["version"]},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert second.status_code == 409
    assert second.json()["code"] == "invalid_status_transition"
    # No version churn on the rejected no-op.
    refetched = client.get(
        f"{PATIENTS_URL}/{patient.id}", headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id)
    ).json()
    assert refetched["version"] == archived["version"]


def test_reactivate_archived_patient_succeeds(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    archived = client.post(
        f"{PATIENTS_URL}/{patient.id}/archive",
        json={"expected_version": patient.version},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    ).json()

    response = client.post(
        f"{PATIENTS_URL}/{patient.id}/reactivate",
        json={"expected_version": archived["version"]},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200
    assert response.json()["status"] == "active"


def test_reactivate_already_active_is_conflict(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    response = client.post(
        f"{PATIENTS_URL}/{patient.id}/reactivate",
        json={"expected_version": patient.version},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 409
    assert response.json()["code"] == "invalid_status_transition"

    refetched = client.get(
        f"{PATIENTS_URL}/{patient.id}", headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id)
    ).json()
    assert refetched["version"] == patient.version
    assert refetched["status"] == "active"


def test_invalid_archive_does_not_change_archived_at(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    archived = client.post(
        f"{PATIENTS_URL}/{patient.id}/archive",
        json={"expected_version": patient.version},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    ).json()

    client.post(
        f"{PATIENTS_URL}/{patient.id}/archive",
        json={"expected_version": archived["version"]},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    refetched = client.get(
        f"{PATIENTS_URL}/{patient.id}", headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id)
    ).json()
    assert refetched["archived_at"] == archived["archived_at"]


def test_stale_version_on_archive_still_reported(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    response = client.post(
        f"{PATIENTS_URL}/{patient.id}/archive",
        json={"expected_version": patient.version + 5},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 409
    assert response.json()["code"] == "stale_version"


def test_stale_version_on_reactivate_still_reported(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    archived = client.post(
        f"{PATIENTS_URL}/{patient.id}/archive",
        json={"expected_version": patient.version},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    ).json()

    response = client.post(
        f"{PATIENTS_URL}/{patient.id}/reactivate",
        json={"expected_version": archived["version"] + 5},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 409
    assert response.json()["code"] == "stale_version"


def test_cross_tenant_archive_is_not_found(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = client.post(
        f"{PATIENTS_URL}/{patient_tenancy.patient_a.id}/archive",
        json={"expected_version": patient_tenancy.patient_a.version},
        headers=dev_headers(tenancy.owner_b, tenancy.tenant_b.id),
    )
    assert response.status_code == 404


def test_operator_cannot_reactivate(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    patient = patient_tenancy.patient_a
    archived = client.post(
        f"{PATIENTS_URL}/{patient.id}/archive",
        json={"expected_version": patient.version},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    ).json()

    response = client.post(
        f"{PATIENTS_URL}/{patient.id}/reactivate",
        json={"expected_version": archived["version"]},
        headers=dev_headers(tenancy.operator_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 403
