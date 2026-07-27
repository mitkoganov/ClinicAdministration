import pytest

from tests.integration.conftest import dev_headers

pytestmark = pytest.mark.integration


def _url(patient_id) -> str:
    return f"/api/v1/patients/{patient_id}/communication-preferences"


def test_get_or_create_returns_defaults(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    response = client.get(
        _url(patient_tenancy.patient_a.id),
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["email_enabled"] is True
    assert body["sms_enabled"] is True
    assert body["preferred_channel"] == "email"
    # Never a marketing-consent concept anywhere in the response.
    assert "marketing" not in body
    assert "newsletter" not in body


def test_update_with_optimistic_locking(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    headers = dev_headers(tenancy.owner_a, tenancy.tenant_a.id)
    current = client.get(_url(patient_tenancy.patient_a.id), headers=headers).json()

    updated = client.patch(
        _url(patient_tenancy.patient_a.id),
        json={"expected_version": current["version"], "sms_enabled": False},
        headers=headers,
    )
    assert updated.status_code == 200
    assert updated.json()["sms_enabled"] is False

    stale = client.patch(
        _url(patient_tenancy.patient_a.id),
        json={"expected_version": current["version"], "sms_enabled": True},
        headers=headers,
    )
    assert stale.status_code == 409


def test_content_editor_and_auditor_cannot_write(client, patient_tenancy):
    tenancy = patient_tenancy.tenancy
    for actor in (tenancy.content_editor_a, tenancy.auditor_a):
        response = client.patch(
            _url(patient_tenancy.patient_a.id),
            json={"expected_version": 1, "sms_enabled": False},
            headers=dev_headers(actor, tenancy.tenant_a.id),
        )
        assert response.status_code == 403
