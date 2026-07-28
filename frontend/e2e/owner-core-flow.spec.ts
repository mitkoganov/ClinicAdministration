// MED-008: the core OWNER acceptance scenario (see tasks/current/
// task.md "Core E2E scenario") - login, tenant context, patient
// registry, appointment notification history, logout - run against the
// seeded internal test environment's real UI, never a mocked backend.

import { expect, test } from "@playwright/test";
import { ACCOUNTS } from "./accounts";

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

  await page.goto("/calendar");
  await expect(page.getByRole("heading", { name: "Calendar", exact: true })).toBeVisible();

  // Switch to Week view and jump the date picker directly to the
  // seeded confirmed appointment's own date (patient "Boyan Sample",
  // seeded ~5 days ahead of when the seed ran - see backend/app/seed.py)
  // rather than blindly paging "Next week" some fixed number of times,
  // which is fragile relative to which day of the week "today" falls on.
  await page.getByRole("tab", { name: "Week", exact: true }).click();
  const targetDate = new Date(Date.now() + 5 * 24 * 60 * 60 * 1000);
  const isoDate = targetDate.toISOString().slice(0, 10);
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
