// MED-008: tenant-isolation E2E scenario (see tasks/current/task.md
// "Tenant isolation E2E") - the isolation tenant's OWNER must never be
// able to read the primary tenant's data, even by guessing a real ID
// directly against the API. A cross-tenant lookup must return a
// tenant-safe 404, never a 403 (the established IDOR-prevention
// convention proven throughout MED-002-MED-007).

import { expect, test } from "@playwright/test";
import { ACCOUNTS } from "./accounts";
import { apiLogin, authedGet, selectFirstClinic } from "./api-helpers";

test("isolation tenant owner cannot read the primary tenant's patient by ID", async ({
  playwright,
}) => {
  const primaryRequest = await playwright.request.newContext();
  await apiLogin(primaryRequest, ACCOUNTS.owner);
  await selectFirstClinic(primaryRequest);
  const patientsResponse = await authedGet(primaryRequest, "/api/v1/patients?limit=1");
  expect(patientsResponse.ok()).toBe(true);
  const patients = (await patientsResponse.json()) as { items: Array<{ id: string }> };
  expect(patients.items.length).toBeGreaterThan(0);
  const primaryPatientId = patients.items[0].id;
  await primaryRequest.dispose();

  const isolationRequest = await playwright.request.newContext();
  await apiLogin(isolationRequest, ACCOUNTS.isolationOwner);
  await selectFirstClinic(isolationRequest);

  const crossTenantResponse = await authedGet(
    isolationRequest,
    `/api/v1/patients/${primaryPatientId}`,
  );
  expect(crossTenantResponse.status()).toBe(404);
  await isolationRequest.dispose();
});

test("isolation tenant owner's own patient list never contains the primary tenant's data", async ({
  playwright,
}) => {
  const isolationRequest = await playwright.request.newContext();
  await apiLogin(isolationRequest, ACCOUNTS.isolationOwner);
  await selectFirstClinic(isolationRequest);

  const response = await authedGet(isolationRequest, "/api/v1/patients");
  expect(response.ok()).toBe(true);
  const body = (await response.json()) as { items: Array<{ first_name: string }> };
  // The isolation-tenant patient is deterministically named in
  // backend/app/seed.py - none of the primary tenant's synthetic
  // patients (Ana/Boyan/Vesela/Georgi/Dara) may ever appear here.
  const names = body.items.map((p) => p.first_name);
  expect(names).not.toContain("Ana");
  expect(names).not.toContain("Boyan");
  await isolationRequest.dispose();
});
