from datetime import UTC, datetime, timedelta

import pytest

from tests.integration.conftest import dev_headers

pytestmark = pytest.mark.integration

APPOINTMENTS_URL = "/api/v1/appointments"
PATIENTS_URL = "/api/v1/patients"


def _near_future_window(minutes_ahead=10, duration_minutes=30):
    starts_at = datetime.now(UTC) + timedelta(minutes=minutes_ahead)
    ends_at = starts_at + timedelta(minutes=duration_minutes)
    return starts_at, ends_at


def _create_with_patient(client, calendar_tenancy, patient, actor, *, minutes_ahead=10, extra=None):
    tenancy = calendar_tenancy.tenancy
    starts_at, ends_at = _near_future_window(minutes_ahead)
    payload = {
        "provider_user_id": str(tenancy.owner_a),
        "room_id": str(calendar_tenancy.room_a.id),
        "service_type_id": str(calendar_tenancy.service_type_a.id),
        "patient_id": str(patient.id),
        "starts_at": starts_at.isoformat(),
        "ends_at": ends_at.isoformat(),
    }
    if extra:
        payload.update(extra)
    return client.post(
        APPOINTMENTS_URL, json=payload, headers=dev_headers(actor, tenancy.tenant_a.id)
    )


@pytest.fixture
def linked_patient(patient_tenancy, calendar_tenancy):
    """calendar_tenancy and patient_tenancy both build on the same
    `tenancy` fixture, so tenant_a/owner_a line up across both."""
    return patient_tenancy.patient_a


def test_create_appointment_with_patient_id_derives_snapshot(
    client, calendar_tenancy, linked_patient
):
    tenancy = calendar_tenancy.tenancy
    response = _create_with_patient(client, calendar_tenancy, linked_patient, tenancy.owner_a)
    assert response.status_code == 200
    body = response.json()
    assert body["patient_id"] == str(linked_patient.id)
    assert body["patient_display_name"] == "Ivan Ivanov"
    assert body["patient_phone"] == "+359881234567"
    assert body["patient_email"] == "ivan@example.com"


def test_client_supplied_conflicting_snapshot_is_ignored(client, calendar_tenancy, linked_patient):
    tenancy = calendar_tenancy.tenancy
    response = _create_with_patient(
        client,
        calendar_tenancy,
        linked_patient,
        tenancy.owner_a,
        extra={
            "patient_display_name": "Spoofed Name",
            "patient_phone": "+000000000",
            "patient_email": "spoofed@example.com",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["patient_display_name"] == "Ivan Ivanov"
    assert body["patient_phone"] == "+359881234567"
    assert body["patient_email"] == "ivan@example.com"


def test_cross_tenant_patient_id_rejected(client, calendar_tenancy, patient_tenancy):
    tenancy = calendar_tenancy.tenancy
    response = _create_with_patient(
        client, calendar_tenancy, patient_tenancy.patient_b, tenancy.owner_a
    )
    assert response.status_code == 404


def test_archived_patient_rejected_for_new_appointment(client, calendar_tenancy, linked_patient):
    tenancy = calendar_tenancy.tenancy
    archive_resp = client.post(
        f"{PATIENTS_URL}/{linked_patient.id}/archive",
        json={"expected_version": linked_patient.version},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert archive_resp.status_code == 200

    response = _create_with_patient(client, calendar_tenancy, linked_patient, tenancy.owner_a)
    assert response.status_code == 409
    assert response.json()["code"] == "patient_archived"


def test_legacy_appointment_without_patient_id_remains_valid(client, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    starts_at, ends_at = _near_future_window(20)
    response = client.post(
        APPOINTMENTS_URL,
        json={
            "provider_user_id": str(tenancy.owner_a),
            "room_id": str(calendar_tenancy.room_a.id),
            "service_type_id": str(calendar_tenancy.service_type_a.id),
            "starts_at": starts_at.isoformat(),
            "ends_at": ends_at.isoformat(),
            "patient_display_name": "Walk-in Patient",
        },
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200
    assert response.json()["patient_id"] is None


def test_patient_update_does_not_mutate_existing_snapshot(client, calendar_tenancy, linked_patient):
    tenancy = calendar_tenancy.tenancy
    created = _create_with_patient(client, calendar_tenancy, linked_patient, tenancy.owner_a).json()

    update_resp = client.patch(
        f"{PATIENTS_URL}/{linked_patient.id}",
        json={"expected_version": linked_patient.version, "primary_phone": "+359889999999"},
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert update_resp.status_code == 200

    refetched = client.get(
        f"{APPOINTMENTS_URL}/{created['id']}",
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    ).json()
    assert refetched["patient_phone"] == "+359881234567"


def test_patient_appointment_history(client, calendar_tenancy, linked_patient):
    tenancy = calendar_tenancy.tenancy
    _create_with_patient(client, calendar_tenancy, linked_patient, tenancy.owner_a)
    response = client.get(
        f"{PATIENTS_URL}/{linked_patient.id}/appointments",
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["total"] >= 1
    assert body["items"][0]["patient_id"] == str(linked_patient.id)


def test_patient_appointment_history_tenant_scoped(client, calendar_tenancy, patient_tenancy):
    tenancy = calendar_tenancy.tenancy
    response = client.get(
        f"{PATIENTS_URL}/{patient_tenancy.patient_b.id}/appointments",
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 404
