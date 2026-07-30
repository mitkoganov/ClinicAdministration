// MED-008 repair cycle (Codex finding): the OWNER Playwright coverage
// previously never exercised the actual patient/appointment lifecycle
// (create, confirm, reschedule, cancel) or the reminder invalidation/
// materialization contract it drives - these helpers isolate that real
// UI-driven flow so owner-core-flow.spec.ts's test body reads as a
// sequence of named lifecycle steps, not a wall of raw locators.
//
// Every helper drives the REAL UI for the action itself (click/fill/
// submit) - a page.request call is only ever used for read-back
// verification afterward (exactly the same convention api-helpers.ts
// already documents for its own authedGet/authedPost), never as a
// substitute for the UI action.

import type { Page } from "@playwright/test";
import { expect } from "@playwright/test";
import { BACKEND_URL } from "./accounts";
import { isActiveNotificationStatus, localDateOffsetInTimezone, uniqueRunId } from "../app/lib/e2e-support";

// Re-exported so callers only ever need this one module for the full
// OWNER lifecycle flow - the underlying pure logic lives in
// app/lib/e2e-support.ts specifically so it can be exercised by a plain
// `node scripts/check-*.ts` run with no Playwright dependency (see
// scripts/check-e2e-lifecycle-support.ts).
export { isActiveNotificationStatus, localDateOffsetInTimezone, uniqueRunId };

export type SyntheticPatient = {
  id: string;
  firstName: string;
  lastName: string;
  displayName: string;
};

/** Creates a uniquely-named synthetic patient through the real UI (New
 * patient form on /patients) - never a direct API POST substituting for
 * the UI action. Only `first_name`/`last_name` are required by the
 * product; email/phone are filled with clearly-synthetic, non-routable
 * values so this never resembles real PII. */
export async function createSyntheticPatientThroughUi(
  page: Page,
  runId: string,
): Promise<SyntheticPatient> {
  const firstName = "E2E";
  const lastName = `OwnerPatient${runId}`;
  const displayName = `${firstName} ${lastName}`;

  await page.goto("/patients");
  await expect(page.getByRole("heading", { name: "Patient registry" })).toBeVisible();
  await page.getByTestId("patient-create-button").click();
  await page.getByTestId("patient-form-first-name").fill(firstName);
  await page.getByTestId("patient-form-last-name").fill(lastName);
  await page.getByTestId("patient-form-email").fill(`e2e.owner.${runId}@example.test`);
  await page.getByTestId("patient-form-phone").fill("+10000000000");
  await page.getByTestId("patient-submit").click();

  // CreatePatientForm's onCreated does a full `window.location.assign`
  // navigation to /patients/{id} - wait for the real destination, not a
  // client-side route change.
  await page.waitForURL(/\/patients\/[0-9a-f-]{36}$/);
  await expect(page.getByRole("heading", { name: "Appointment history" })).toBeVisible();
  const patientId = page.url().split("/patients/")[1];

  return { id: patientId, firstName, lastName, displayName };
}

/** Confirms the synthetic patient survives a hard refresh - proves the
 * create actually persisted server-side, not just optimistic UI state. */
export async function assertPatientVisibleAfterRefresh(page: Page, patient: SyntheticPatient): Promise<void> {
  await page.reload();
  await expect(page.getByRole("heading", { name: "Appointment history" })).toBeVisible();
  await expect(page.locator("main")).toContainText(patient.displayName);
}

/** Fetches the caller's own user id via the authenticated session (used
 * as a valid provider_user_id - any active clinic membership qualifies,
 * see appointment_service.py's membership check, so the logged-in OWNER
 * is always a valid provider for this synthetic appointment). */
export async function getOwnUserId(page: Page): Promise<string> {
  const response = await page.request.get(`${BACKEND_URL}/api/v1/auth/me`);
  expect(response.ok()).toBeTruthy();
  const body = (await response.json()) as { user_id: string };
  return body.user_id;
}

type AppointmentApiRow = {
  id: string;
  starts_at: string;
  ends_at: string;
  status: string;
  version: number;
};

/** Reads back the patient's appointments via the authenticated API
 * (never a UI scrape) to find the exact appointment this run just
 * created/rescheduled, matched by its precise starts_at - never "the
 * first/only appointment", so this stays correct even against a
 * persistent environment where the synthetic patient could
 * (in principle) already have other rows. */
async function findAppointmentByStartsAt(
  page: Page,
  patientId: string,
  startsAt: string,
): Promise<AppointmentApiRow> {
  const response = await page.request.get(`${BACKEND_URL}/api/v1/patients/${patientId}/appointments`);
  expect(response.ok()).toBeTruthy();
  const body = (await response.json()) as { items: AppointmentApiRow[] };
  const match = body.items.find((item) => item.starts_at === startsAt);
  if (!match) {
    throw new Error(
      `No appointment with starts_at=${startsAt} found for patient ${patientId} (${body.items.length} appointment(s) present).`,
    );
  }
  return match;
}

/** Locates the appointment's card on whatever day/week view is currently
 * loaded, by its stable data-appointment-id - never by time-range text
 * (which is exactly the kind of fragile, wall-clock-shaped assumption
 * this repair cycle's sibling fix already removed from the date-lookup
 * path). */
export function appointmentCard(page: Page, appointmentId: string) {
  return page.locator(`[data-testid="appointment-card"][data-appointment-id="${appointmentId}"]`);
}

/** Navigates the calendar's day view to `dateStr` (in the clinic's own
 * timezone) - the single top-level `input[type="date"]` outside any
 * appointment card. */
export async function goToCalendarDay(page: Page, dateStr: string): Promise<void> {
  await page.goto("/calendar");
  await expect(page.getByRole("heading", { name: "Calendar", exact: true })).toBeVisible();
  await page.locator('input[type="date"]').first().fill(dateStr);
}

/** Creates an appointment through the real UI: opens the create form,
 * fills provider/service, searches and selects the synthetic patient,
 * fetches a real available slot for `dateStr` and picks the first one,
 * submits, then reads the created appointment back via the API (see
 * findAppointmentByStartsAt) to obtain its stable id/version - never a
 * hardcoded relative wall-clock offset, always a slot the availability
 * engine itself reported as free. */
export async function createAppointmentThroughUi(
  page: Page,
  params: { patient: SyntheticPatient; providerUserId: string; dateStr: string },
): Promise<AppointmentApiRow> {
  const { patient, providerUserId, dateStr } = params;
  await goToCalendarDay(page, dateStr);
  await page.getByTestId("appointment-create-button").click();

  const form = page.locator("form").filter({ has: page.getByRole("heading", { name: "New appointment", level: 3 }) });
  await form.getByTestId("appointment-provider-select").fill(providerUserId);
  // First real service type option - whichever the tenant has seeded,
  // never a hardcoded service-type id.
  const serviceSelect = form.getByTestId("appointment-service-select");
  const firstServiceValue = await serviceSelect.locator("option").first().getAttribute("value");
  if (!firstServiceValue) {
    throw new Error("No service types available to select in the create-appointment form.");
  }
  await serviceSelect.selectOption(firstServiceValue);

  await form.getByTestId("appointment-patient-select").fill(patient.displayName);
  await expect(form.getByTestId("appointment-patient-result").first()).toBeVisible();
  await form.getByTestId("appointment-patient-result").first().click();

  await form.getByRole("button", { name: "Find available slots" }).click();
  const slot = form.getByTestId("appointment-slot").first();
  await expect(slot).toBeVisible({ timeout: 10_000 });
  const startsAt = await slot.getAttribute("data-slot-starts-at");
  if (!startsAt) {
    throw new Error("Available slot button is missing its data-slot-starts-at attribute.");
  }
  await slot.click();

  await form.getByTestId("appointment-submit").click();
  await expect(form).toHaveCount(0);

  const created = await findAppointmentByStartsAt(page, patient.id, startsAt);
  await expect(appointmentCard(page, created.id)).toBeVisible({ timeout: 10_000 });
  return created;
}

/** Confirms the appointment through its card's real "Confirm" button -
 * never a direct POST to /confirm. */
export async function confirmAppointmentThroughUi(page: Page, appointmentId: string): Promise<void> {
  const card = appointmentCard(page, appointmentId);
  await card.getByTestId("appointment-confirm").click();
  await expect(card.getByTestId("appointment-status")).toHaveText("confirmed", { timeout: 10_000 });
}

export type ReminderRow = {
  id: string;
  event_type: string;
  status: string;
  channel: string;
  created_at: string;
  cancelled_at: string | null;
};

/** Reads every notification row for this appointment via the
 * authenticated API (the same read-only convention as
 * api-helpers.ts's authedGet) and returns only the reminder rows
 * (event_type "appointment.reminder_due") - never insert/mutate
 * anything, this is verification-only. */
export async function getAppointmentReminders(page: Page, appointmentId: string): Promise<ReminderRow[]> {
  const response = await page.request.get(`${BACKEND_URL}/api/v1/appointments/${appointmentId}/notifications?limit=50`);
  expect(response.ok()).toBeTruthy();
  const body = (await response.json()) as { items: ReminderRow[] };
  return body.items.filter((item) => item.event_type === "appointment.reminder_due");
}

/** Reads every notification row for this appointment (not just
 * reminders) - used for the post-cancellation "nothing still
 * active/pending" assertion. */
export async function getAllAppointmentNotifications(page: Page, appointmentId: string): Promise<ReminderRow[]> {
  const response = await page.request.get(`${BACKEND_URL}/api/v1/appointments/${appointmentId}/notifications?limit=50`);
  expect(response.ok()).toBeTruthy();
  const body = (await response.json()) as { items: ReminderRow[] };
  return body.items;
}

/** Bounded polling helper (Playwright's own `expect.poll`, never an
 * arbitrary fixed sleep) - waits until `check()` returns a truthy
 * result, or fails with a clear timeout error. Used for reminder
 * materialization/invalidation, which happens inside the SAME
 * synchronous request/DB-transaction as the UI action that triggered it
 * (reschedule/cancel), so in practice this resolves on the first poll -
 * the bound exists only as a safety margin, never a hidden required
 * delay. */
export async function waitForReminderState<T>(
  check: () => Promise<T>,
  predicate: (value: T) => boolean,
  description: string,
): Promise<T> {
  let last: T | undefined;
  await expect
    .poll(
      async () => {
        last = await check();
        return predicate(last) ? "met" : "not-met";
      },
      { message: description, timeout: 15_000 },
    )
    .toBe("met");
  return last as T;
}

/** Reschedules the appointment through its card's real inline
 * reschedule form (date input + "Find available slots" + a slot button
 * that submits immediately, per RescheduleForm) - the target date must
 * differ from the appointment's current date so the new slot is
 * genuinely a different time, never accidentally the same one. */
export async function rescheduleAppointmentThroughUi(
  page: Page,
  appointmentId: string,
  newDateStr: string,
): Promise<{ startsAt: string }> {
  const card = appointmentCard(page, appointmentId);
  await card.getByTestId("appointment-reschedule").click();
  await card.locator('input[type="date"]').fill(newDateStr);
  await card.getByRole("button", { name: "Find available slots" }).click();
  const slot = card.getByTestId("appointment-slot").first();
  await expect(slot).toBeVisible({ timeout: 10_000 });
  const startsAt = await slot.getAttribute("data-slot-starts-at");
  if (!startsAt) {
    throw new Error("Reschedule slot button is missing its data-slot-starts-at attribute.");
  }
  await slot.click();
  // RescheduleForm's onDone collapses the form and reloads the
  // CURRENTLY SELECTED day's range - since the new date differs from
  // the page's currently selected day by design (see this helper's own
  // doc comment), the card for this appointment disappears from the
  // current view entirely once that reload lands, rather than staying
  // put with an updated "Reschedule" toggle. Poll the authenticated API
  // (never the now-unmounted card) for the new starts_at to confirm the
  // reschedule actually completed server-side.
  await waitForReminderState(
    async () => {
      const response = await page.request.get(`${BACKEND_URL}/api/v1/appointments/${appointmentId}`);
      expect(response.ok()).toBeTruthy();
      return (await response.json()) as { starts_at: string; version: number };
    },
    (row) => row.starts_at === startsAt,
    `expected appointment ${appointmentId} to be rescheduled to ${startsAt}`,
  );
  return { startsAt };
}

/** Cancels the appointment through its card's real "Cancel" button,
 * accepting the native `window.prompt` reason dialog the product uses
 * (see AppointmentCard's handleCancel) - never a direct POST to
 * /cancel. */
export async function cancelAppointmentThroughUi(page: Page, appointmentId: string, reason: string): Promise<void> {
  const card = appointmentCard(page, appointmentId);
  page.once("dialog", (dialog) => {
    void dialog.accept(reason);
  });
  await card.getByTestId("appointment-cancel").click();
  await expect(card.getByTestId("appointment-status")).toHaveText("cancelled", { timeout: 10_000 });
}
