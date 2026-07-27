import pytest

from tests.integration.conftest import dev_headers

pytestmark = pytest.mark.integration

URL = "/api/v1/notification-settings"


def test_get_returns_defaults(client, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    response = client.get(URL, headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id))
    assert response.status_code == 200
    body = response.json()
    assert body["notifications_enabled"] is True
    assert body["sms_enabled"] is False
    assert body["automatic_confirmation_enabled"] is False
    assert body["default_locale"] == "bg-BG"
    assert body["version"] == 1


def test_operator_can_view_but_not_edit(client, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    read = client.get(URL, headers=dev_headers(tenancy.operator_a, tenancy.tenant_a.id))
    assert read.status_code == 200

    update = client.patch(
        URL,
        json={"expected_version": 1, "sms_enabled": True},
        headers=dev_headers(tenancy.operator_a, tenancy.tenant_a.id),
    )
    assert update.status_code == 403


def test_content_editor_cannot_view_settings(client, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    response = client.get(URL, headers=dev_headers(tenancy.content_editor_a, tenancy.tenant_a.id))
    assert response.status_code == 403


def test_owner_can_update_with_optimistic_locking(client, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    headers = dev_headers(tenancy.owner_a, tenancy.tenant_a.id)
    read = client.get(URL, headers=headers).json()

    updated = client.patch(
        URL,
        json={
            "expected_version": read["version"],
            "sms_enabled": True,
            "sender_display_name": "Clinic",
        },
        headers=headers,
    )
    assert updated.status_code == 200
    body = updated.json()
    assert body["sms_enabled"] is True
    assert body["sender_display_name"] == "Clinic"
    assert body["version"] == read["version"] + 1

    # Stale version is rejected.
    stale = client.patch(
        URL,
        json={"expected_version": read["version"], "sms_enabled": False},
        headers=headers,
    )
    assert stale.status_code == 409


def test_cross_tenant_isolation(client, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    headers_a = dev_headers(tenancy.owner_a, tenancy.tenant_a.id)
    headers_b = dev_headers(tenancy.owner_b, tenancy.tenant_b.id)

    client.patch(
        URL,
        json={"expected_version": 1, "sms_enabled": True},
        headers=headers_a,
    )
    tenant_b_settings = client.get(URL, headers=headers_b).json()
    assert tenant_b_settings["sms_enabled"] is False  # tenant B unaffected
