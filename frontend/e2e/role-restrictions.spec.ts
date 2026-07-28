// MED-008: role-boundary E2E scenarios (see tasks/current/task.md
// "Role E2E scenarios") - each assertion calls the backend API
// DIRECTLY, proving the restriction is BACKEND-enforced, never merely a
// hidden UI button.

import { expect, test } from "@playwright/test";
import { ACCOUNTS } from "./accounts";
import { apiLogin, authedGet, authedPatch, authedPost, selectFirstClinic } from "./api-helpers";

test("AUDITOR cannot create a patient (read-only enforced by the backend)", async ({
  playwright,
}) => {
  const request = await playwright.request.newContext();
  await apiLogin(request, ACCOUNTS.auditor);
  await selectFirstClinic(request);

  const response = await authedPost(request, "/api/v1/patients", {
    first_name: "Should",
    last_name: "Never Exist",
    middle_name: null,
    preferred_name: null,
    date_of_birth: null,
    administrative_sex: null,
    primary_phone: "+000000000",
    secondary_phone: null,
    email: null,
    address_line1: null,
    address_line2: null,
    city: null,
    postal_code: null,
    country_code: null,
    notes: null,
    duplicate_override: false,
    override_reason: null,
  });
  expect(response.status()).toBe(403);
  await request.dispose();
});

test("CONTENT_EDITOR has no patient PII access (backend rejects the list read)", async ({
  playwright,
}) => {
  const request = await playwright.request.newContext();
  await apiLogin(request, ACCOUNTS.contentEditor);
  await selectFirstClinic(request);

  const response = await authedGet(request, "/api/v1/patients");
  expect(response.status()).toBe(403);
  await request.dispose();
});

test("OPERATOR cannot edit notification settings (write role excludes OPERATOR)", async ({
  playwright,
}) => {
  const request = await playwright.request.newContext();
  await apiLogin(request, ACCOUNTS.operator);
  await selectFirstClinic(request);

  const response = await authedPatch(request, "/api/v1/notification-settings", {
    expected_version: 1,
    notifications_enabled: false,
  });
  expect(response.status()).toBe(403);
  await request.dispose();
});

test("MANAGER can perform operational administration (settings read succeeds)", async ({
  playwright,
}) => {
  const request = await playwright.request.newContext();
  await apiLogin(request, ACCOUNTS.manager);
  await selectFirstClinic(request);

  const response = await authedGet(request, "/api/v1/notification-settings");
  expect(response.ok()).toBe(true);
  await request.dispose();
});
