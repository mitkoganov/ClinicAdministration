// MED-008: the core OWNER acceptance scenario (see tasks/current/
// task.md "Core E2E scenario") - login, tenant context, patient
// registry, appointment notification history, logout - run against the
// seeded internal test environment's real UI, never a mocked backend.

import { expect, test } from "@playwright/test";
import { localDateString } from "../app/lib/calendar-time";
import { ACCOUNTS, BACKEND_URL } from "./accounts";

// The seeded tenant's timezone (see backend/app/core/timezone.py's
// DEFAULT_TENANT_TIMEZONE, and backend/app/seed.py, which never
// overrides it) - the same convention already used by
// frontend/scripts/check-calendar-time.ts's own DST-boundary tests.
const TENANT_TIMEZONE = "Europe/Sofia";

test("OWNER can log in, browse the patient registry, and view appointment notifications", async ({
  page,
}) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ACCOUNTS.owner.email);
  await page.getByLabel("Password").fill(ACCOUNTS.owner.password);
  await page.getByRole("button", { name: "Log in" }).click();

  // A single-clinic account auto-selects and lands on the clinic
  // administration area - tenant context resolved end-to-end.
  await expect(page.getByRole("heading", { name: "Clinic administration" })).toBeVisible({
    timeout: 15_000,
  });

  await page.goto("/patients");
  await expect(page.getByRole("heading", { name: "Patient registry" })).toBeVisible();

  // The seed's deterministic patient (see backend/app/seed.py) must be
  // findable - proves the patient registry list/search actually reads
  // real seeded data, not an empty/mocked state.
  await page.getByPlaceholder("Search by name (min 2 characters)…").fill("Testova");
  const patientRow = page.locator("tr", { hasText: "Testova" });
  await expect(patientRow).toBeVisible({ timeout: 10_000 });
  await patientRow.getByRole("link", { name: /P-\d+/ }).click();

  await expect(page.getByRole("heading", { name: "Appointment history" })).toBeVisible();

  // Discover Boyan Sample's ACTUAL seeded appointment date through the
  // same authenticated session's API, never a hardcoded relative offset
  // from the current wall clock (Codex repair finding, MED-008 repair
  // cycle 7): on a persistent, non-destructively-reseeded environment,
  // the seed's own temporal reconciliation may have moved this
  // appointment to a different day than "N days from whenever this test
  // happens to run" - `Date.now() + 5 days` drifts away from the real
  // fixture as soon as the environment is more than a few days old, so
  // this scenario must always look the real date up, never assume it.
  const patientsResponse = await page.request.get(`${BACKEND_URL}/api/v1/patients?query=Sample`);
  expect(patientsResponse.ok()).toBeTruthy();
  const patientsBody = (await patientsResponse.json()) as { items: Array<{ id: string }> };
  expect(patientsBody.items.length).toBeGreaterThan(0);
  const boyanId = patientsBody.items[0].id;

  const appointmentsResponse = await page.request.get(
    `${BACKEND_URL}/api/v1/patients/${boyanId}/appointments`,
  );
  expect(appointmentsResponse.ok()).toBeTruthy();
  const appointmentsBody = (await appointmentsResponse.json()) as {
    items: Array<{ starts_at: string; status: string }>;
  };
  const confirmedAppointment = appointmentsBody.items.find((item) => item.status === "confirmed");
  expect(confirmedAppointment).toBeTruthy();
  // Converted via the tenant's own timezone (the SAME conversion the
  // calendar UI itself applies - see app/lib/calendar-time.ts), never a
  // bare UTC date slice, so the picker lands on the day the appointment
  // actually renders under, even near a local midnight boundary.
  const isoDate = localDateString(confirmedAppointment!.starts_at, TENANT_TIMEZONE);

  await page.goto("/calendar");
  await expect(page.getByRole("heading", { name: "Calendar", exact: true })).toBeVisible();

  // Switch to Week view and jump the date picker directly to the real
  // seeded date, rather than blindly paging "Next week" some fixed
  // number of times, which is fragile relative to which day of the week
  // "today" falls on.
  await page.getByRole("tab", { name: "Week", exact: true }).click();
  await page.locator('input[type="date"]').first().fill(isoDate);
  await expect(page.getByText("Sample").first()).toBeVisible({ timeout: 10_000 });

  // Reveal the real notification-history panel for that appointment -
  // proves capture-notification visibility works through the UI, not a
  // raw DB query (see tasks/current/task.md "Capture inspection
  // workflow").
  const appointmentCard = page.locator("li", { has: page.getByText("Sample") }).first();
  await appointmentCard.getByRole("button", { name: "Notifications" }).click();
  await expect(appointmentCard.getByRole("heading", { name: "Notifications", level: 4 })).toBeVisible();

  await page.getByRole("button", { name: "Log out" }).click();
  await expect(page).toHaveURL(/\/login/, { timeout: 10_000 });
});
