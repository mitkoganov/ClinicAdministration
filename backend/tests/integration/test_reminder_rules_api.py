import pytest

from tests.integration.conftest import dev_headers

pytestmark = pytest.mark.integration

URL = "/api/v1/reminder-rules"


def test_create_list_and_duplicate_conflict(client, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    headers = dev_headers(tenancy.owner_a, tenancy.tenant_a.id)

    created = client.post(URL, json={"channel": "email", "offset_minutes": 60}, headers=headers)
    assert created.status_code == 200
    rule = created.json()
    assert rule["enabled"] is True

    duplicate = client.post(URL, json={"channel": "email", "offset_minutes": 60}, headers=headers)
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "reminder_rule_conflict"

    listed = client.get(URL, headers=headers)
    assert listed.status_code == 200
    assert listed.json()["total"] == 1


def test_invalid_offset_rejected(client, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    headers = dev_headers(tenancy.owner_a, tenancy.tenant_a.id)
    response = client.post(URL, json={"channel": "sms", "offset_minutes": 5}, headers=headers)
    assert response.status_code == 422  # pydantic-level ge= bound


def test_deactivate_then_reactivate_and_reuse_offset(client, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    headers = dev_headers(tenancy.owner_a, tenancy.tenant_a.id)
    rule = client.post(
        URL, json={"channel": "email", "offset_minutes": 120}, headers=headers
    ).json()

    deactivated = client.post(
        f"{URL}/{rule['id']}/deactivate",
        json={"expected_version": rule["version"]},
        headers=headers,
    )
    assert deactivated.status_code == 200
    assert deactivated.json()["enabled"] is False

    # A disabled rule never blocks creating a new active one at the same
    # channel/offset (partial-unique index only covers enabled=true).
    recreated = client.post(URL, json={"channel": "email", "offset_minutes": 120}, headers=headers)
    assert recreated.status_code == 200


def test_operator_read_only(client, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    read = client.get(URL, headers=dev_headers(tenancy.operator_a, tenancy.tenant_a.id))
    assert read.status_code == 200
    write = client.post(
        URL,
        json={"channel": "email", "offset_minutes": 30},
        headers=dev_headers(tenancy.operator_a, tenancy.tenant_a.id),
    )
    assert write.status_code == 403
