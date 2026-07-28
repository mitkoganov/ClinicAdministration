import pytest

from tests.integration.conftest import dev_headers
from tests.integration.test_appointments_api import _create

pytestmark = pytest.mark.integration


def test_appointment_history_masks_body_for_auditor(client, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=30).json()

    owner_history = client.get(
        f"/api/v1/appointments/{created['id']}/notifications",
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert owner_history.status_code == 200
    owner_body = owner_history.json()
    assert owner_body["total"] == 1
    owner_item = owner_body["items"][0]
    assert "body_rendered" in owner_item
    assert owner_item["body_rendered"]

    auditor_history = client.get(
        f"/api/v1/appointments/{created['id']}/notifications",
        headers=dev_headers(tenancy.auditor_a, tenancy.tenant_a.id),
    )
    assert auditor_history.status_code == 200
    auditor_item = auditor_history.json()["items"][0]
    assert "body_rendered" not in auditor_item
    assert "destination_masked" in auditor_item


def test_content_editor_has_no_history_access(client, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=35).json()
    response = client.get(
        f"/api/v1/appointments/{created['id']}/notifications",
        headers=dev_headers(tenancy.content_editor_a, tenancy.tenant_a.id),
    )
    assert response.status_code == 403


def test_notification_detail_and_cross_tenant_404(client, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=40).json()
    history = client.get(
        f"/api/v1/appointments/{created['id']}/notifications",
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    ).json()
    notification_id = history["items"][0]["id"]

    detail = client.get(
        f"/api/v1/notifications/{notification_id}",
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert detail.status_code == 200

    cross_tenant = client.get(
        f"/api/v1/notifications/{notification_id}",
        headers=dev_headers(tenancy.owner_b, tenancy.tenant_b.id),
    )
    # Cross-tenant existence never leaks as 403 - indistinguishable from missing.
    assert cross_tenant.status_code == 404


def test_cancel_queued_notification(client, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=45).json()
    history = client.get(
        f"/api/v1/appointments/{created['id']}/notifications",
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    ).json()
    notification_id = history["items"][0]["id"]

    cancelled = client.post(
        f"/api/v1/notifications/{notification_id}/cancel",
        headers=dev_headers(tenancy.owner_a, tenancy.tenant_a.id),
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
