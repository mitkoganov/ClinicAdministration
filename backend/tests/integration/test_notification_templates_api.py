import pytest

from tests.integration.conftest import dev_headers

pytestmark = pytest.mark.integration

URL = "/api/v1/notification-templates"


def test_create_update_and_unknown_variable_rejected(client, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    headers = dev_headers(tenancy.owner_a, tenancy.tenant_a.id)

    created = client.post(
        URL,
        json={
            "channel": "email",
            "event_type": "appointment.created",
            "locale": "bg-BG",
            "subject": "Hi {{ patient_display_name }}",
            "body": "Your appointment is on {{ appointment_date }}.",
        },
        headers=headers,
    )
    assert created.status_code == 200
    template = created.json()

    unknown_variable = client.post(
        URL,
        json={
            "channel": "email",
            "event_type": "appointment.confirmed",
            "body": "{{ patient_national_id }}",
        },
        headers=headers,
    )
    assert unknown_variable.status_code == 409

    updated = client.patch(
        f"{URL}/{template['id']}",
        json={"expected_version": template["version"], "body": "Updated: {{ service_type_name }}"},
        headers=headers,
    )
    assert updated.status_code == 200
    assert updated.json()["version"] == template["version"] + 1


def test_content_editor_can_manage_templates_but_no_history(client, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    headers = dev_headers(tenancy.content_editor_a, tenancy.tenant_a.id)
    created = client.post(
        URL,
        json={"channel": "sms", "event_type": "appointment.reminder_due", "body": "Reminder!"},
        headers=headers,
    )
    assert created.status_code == 200

    history = client.get("/api/v1/notification-settings", headers=headers)
    assert history.status_code == 403  # CONTENT_EDITOR has no settings access


def test_preview_synthetic_available_to_every_reader(client, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    for actor in (tenancy.owner_a, tenancy.auditor_a, tenancy.content_editor_a):
        response = client.post(
            f"{URL}/preview",
            json={"channel": "email", "event_type": "appointment.created", "locale": "bg-BG"},
            headers=dev_headers(actor, tenancy.tenant_a.id),
        )
        assert response.status_code == 200
        assert response.json()["body"]
