// MED-008: the core OWNER acceptance scenario (see tasks/current/
// task.md "Core E2E scenario") - login, tenant context, patient
// registry, appointment notification history, logout - run against the
// seeded internal test environment's real UI, never a mocked backend.

import { expect, test } from "@playwright/test";
import { localDateString } from "../app/lib/calendar-time";
import { ACCOUNTS, BACKEND_URL } from "./accounts";
import {
  appointmentCard,
  assertPatientVisibleAfterRefresh,
  cancelAppointmentThroughUi,
  confirmAppointmentThroughUi,
  createAppointmentThroughUi,
  createSyntheticPatientThroughUi,
  getAllAppointmentNotifications,
  getAppointmentReminders,
  getOwnUserId,
  goToCalendarDay,
  isActiveNotificationStatus,
  localDateOffsetInTimezone,
  rescheduleAppointmentThroughUi,
  uniqueRunId,
  waitForReminderState,
  type ReminderRow,
  type SyntheticPatient,
} from "./appointment-lifecycle-helpers";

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

// MED-008 repair cycle (Codex finding): the scenario above only ever
// browses PRE-SEEDED data - it never proves the actual patient/
// appointment lifecycle (create, confirm, reschedule, cancel) or the
// MED-007 reminder invalidation/materialization contract work through
// the real UI. This scenario drives its own freshly-created, uniquely-
// named synthetic patient and appointment end to end, using the
// step names below as this run's structured Playwright evidence (see
// scripts/convert-playwright-json-to-evidence.ts, which maps each
// test.step title directly to an owner_* evidence field).
test("OWNER can create, confirm, reschedule, and cancel an appointment end to end", async ({ page }) => {
  const runId = uniqueRunId();

  await page.goto("/login");
  await page.getByLabel("Email").fill(ACCOUNTS.owner.email);
  await page.getByLabel("Password").fill(ACCOUNTS.owner.password);
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page.getByRole("heading", { name: "Clinic administration" })).toBeVisible({
    timeout: 15_000,
  });

  const clinicResponse = await page.request.get(`${BACKEND_URL}/api/v1/clinic`);
  expect(clinicResponse.ok()).toBeTruthy();
  const clinic = (await clinicResponse.json()) as { timezone: string };
  const providerUserId = await getOwnUserId(page);

  let patient!: SyntheticPatient;
  await test.step("owner_patient_created", async () => {
    patient = await createSyntheticPatientThroughUi(page, runId);
    expect(patient.id).toBeTruthy();
  });

  await test.step("owner_patient_visible_after_refresh", async () => {
    await assertPatientVisibleAfterRefresh(page, patient);
  });

  // Booked well past the 60-minute reminder offset (see
  // reminder_scheduling_service.py's seeded rule) and well within the
  // 365-day booking horizon - never an arbitrary `Date.now() + N`
  // offset chosen without regard to availability: the real slot comes
  // back from the availability engine itself.
  const initialDate = localDateOffsetInTimezone(clinic.timezone, 1);
  let appointmentId = "";
  let initialStartsAt = "";
  await test.step("owner_appointment_created", async () => {
    const created = await createAppointmentThroughUi(page, {
      patient,
      providerUserId,
      dateStr: initialDate,
    });
    appointmentId = created.id;
    initialStartsAt = created.starts_at;
    expect(created.status).toBe("scheduled");
  });

  await test.step("owner_appointment_confirmed", async () => {
    await confirmAppointmentThroughUi(page, appointmentId);
  });

  let initialReminders: ReminderRow[] = [];
  await test.step("owner_initial_reminder_found", async () => {
    initialReminders = await waitForReminderState(
      () => getAppointmentReminders(page, appointmentId),
      (rows) => rows.length > 0,
      "expected at least one materialized reminder for the newly created/confirmed appointment",
    );
    expect(initialReminders.length).toBeGreaterThan(0);
    for (const row of initialReminders) {
      expect(row.status).not.toBe("cancelled");
    }
  });
  const initialReminderIds = new Set(initialReminders.map((r) => r.id));

  const rescheduleDate = localDateOffsetInTimezone(clinic.timezone, 2);
  await test.step("owner_appointment_rescheduled", async () => {
    const { startsAt } = await rescheduleAppointmentThroughUi(page, appointmentId, rescheduleDate);
    expect(startsAt).not.toBe(initialStartsAt);
  });

  await test.step("owner_old_reminder_invalidated", async () => {
    await waitForReminderState(
      () => getAppointmentReminders(page, appointmentId),
      (rows) => {
        const oldRows = rows.filter((r) => initialReminderIds.has(r.id));
        return (
          oldRows.length === initialReminders.length &&
          oldRows.every((r) => r.status === "cancelled" && r.cancelled_at !== null)
        );
      },
      "expected every pre-reschedule reminder row to become cancelled with a cancelled_at timestamp",
    );
  });

  await test.step("owner_new_reminder_materialized", async () => {
    const rows = await waitForReminderState(
      () => getAppointmentReminders(page, appointmentId),
      (all) => all.some((r) => !initialReminderIds.has(r.id) && r.status !== "cancelled"),
      "expected at least one new, non-cancelled reminder row distinct from the pre-reschedule set",
    );
    const newRows = rows.filter((r) => !initialReminderIds.has(r.id));
    expect(newRows.length).toBeGreaterThan(0);
  });

  await test.step("calendar reflects the rescheduled appointment", async () => {
    await goToCalendarDay(page, rescheduleDate);
    await expect(appointmentCard(page, appointmentId)).toBeVisible({ timeout: 10_000 });
    await goToCalendarDay(page, initialDate);
    await expect(appointmentCard(page, appointmentId)).toHaveCount(0);
  });

  await test.step("owner_appointment_cancelled", async () => {
    await goToCalendarDay(page, rescheduleDate);
    await cancelAppointmentThroughUi(page, appointmentId, `E2E cancellation ${runId}`);
  });

  await test.step("owner_cancelled_reminders_inactive", async () => {
    await waitForReminderState(
      () => getAllAppointmentNotifications(page, appointmentId),
      (rows) => rows.every((r) => !isActiveNotificationStatus(r.status)),
      "expected no queued/sending/retry_scheduled notification rows after cancellation",
    );
  });

  await test.step("owner_flow_cleanup", async () => {
    // No destructive DB cleanup - the synthetic patient/appointment stay
    // in their final CANCELLED state under this run's unique namespace
    // (see uniqueRunId), so a persistent, repeatedly-run environment
    // never accumulates colliding fixtures across runs.
    await expect(appointmentCard(page, appointmentId).getByTestId("appointment-status")).toHaveText(
      "cancelled",
    );
  });

  await page.getByRole("button", { name: "Log out" }).click();
  await expect(page).toHaveURL(/\/login/, { timeout: 10_000 });
});
