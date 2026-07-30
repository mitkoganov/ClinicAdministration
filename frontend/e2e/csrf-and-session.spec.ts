// MED-008: CSRF/session high-value scenarios (see tasks/current/
// task.md "Session/CSRF/stale-version E2E").

import { expect, test } from "@playwright/test";
import { ACCOUNTS } from "./accounts";
import { apiLogin, selectFirstClinic } from "./api-helpers";
import { BACKEND_URL } from "./accounts";

test("a mutating request with a missing/invalid CSRF token is rejected, never a raw 500", async ({
  playwright,
}) => {
  const request = await playwright.request.newContext();
  await apiLogin(request, ACCOUNTS.owner);
  await selectFirstClinic(request);

  const response = await request.patch(`${BACKEND_URL}/api/v1/notification-settings`, {
    data: { notifications_enabled: false },
    headers: { "X-CSRF-Token": "not-the-real-token" },
  });
  expect(response.status()).toBe(403);
  await request.dispose();
});

test("an unauthenticated request is rejected with a controlled 401, never a blank/raw error", async ({
  playwright,
}) => {
  const request = await playwright.request.newContext();
  const response = await request.get(`${BACKEND_URL}/api/v1/patients`);
  expect(response.status()).toBe(401);
  await request.dispose();
});
