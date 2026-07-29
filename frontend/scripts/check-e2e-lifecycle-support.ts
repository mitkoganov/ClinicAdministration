// Focused executable check (MED-008 repair cycle, Codex finding: the
// OWNER Playwright scenario never exercised the real patient/appointment
// lifecycle) - exercises the pure helpers behind the OWNER lifecycle
// E2E (app/lib/e2e-support.ts, re-exported by
// e2e/appointment-lifecycle-helpers.ts) without needing Playwright or a
// browser. Run via `npm run check:e2e-lifecycle-support`.

import { isActiveNotificationStatus, localDateOffsetInTimezone, uniqueRunId } from "../app/lib/e2e-support.ts";

function assertEqual(actual: unknown, expected: unknown, message: string): void {
  if (actual !== expected) {
    throw new Error(`${message}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
  }
}

function testUniqueRunIdIsNonEmpty(): void {
  const id = uniqueRunId();
  assertEqual(typeof id === "string" && id.length > 0, true, "uniqueRunId must return a non-empty string");
}

function testUniqueRunIdDoesNotCollideAcrossManyCalls(): void {
  const ids = new Set<string>();
  for (let i = 0; i < 200; i += 1) {
    ids.add(uniqueRunId());
  }
  assertEqual(ids.size, 200, "200 consecutive uniqueRunId() calls must never collide");
}

function testUniqueRunIdIsUrlAndSelectorSafe(): void {
  const id = uniqueRunId();
  assertEqual(/^[a-z0-9]+$/.test(id), true, "uniqueRunId must only contain lowercase alphanumerics (safe in URLs/selectors/patient names)");
}

function testLocalDateOffsetZeroIsTodayInTimezone(): void {
  // A fixed instant just after UTC midnight - 2026-01-05T00:30:00Z is
  // still 2026-01-04 in America/Los_Angeles (UTC-8 in January).
  const fixedNow = Date.parse("2026-01-05T00:30:00Z");
  assertEqual(
    localDateOffsetInTimezone("America/Los_Angeles", 0, fixedNow),
    "2026-01-04",
    "offset 0 must reflect the TARGET timezone's calendar day, not UTC's",
  );
  assertEqual(
    localDateOffsetInTimezone("UTC", 0, fixedNow),
    "2026-01-05",
    "the same instant in UTC itself must be the UTC calendar day",
  );
}

function testLocalDateOffsetAddsWholeDays(): void {
  // Europe/Sofia is UTC+2 in January - 2026-01-30T09:00:00Z is
  // 2026-01-30T11:00 local; +1 day lands on 2026-01-31T11:00 local.
  const fixedNow = Date.parse("2026-01-30T09:00:00Z");
  assertEqual(localDateOffsetInTimezone("Europe/Sofia", 1, fixedNow), "2026-01-31", "+1 day must advance exactly one local calendar day");
}

function testLocalDateOffsetCrossesMonthBoundary(): void {
  const fixedNow = Date.parse("2026-01-31T09:00:00Z");
  assertEqual(
    localDateOffsetInTimezone("Europe/Sofia", 2, fixedNow),
    "2026-02-02",
    "+2 days from Jan 31 must roll over into February",
  );
}

function testLocalDateOffsetDistinctDatesForInitialAndReschedule(): void {
  const fixedNow = Date.parse("2026-03-01T09:00:00Z");
  const initial = localDateOffsetInTimezone("Europe/Sofia", 1, fixedNow);
  const rescheduled = localDateOffsetInTimezone("Europe/Sofia", 2, fixedNow);
  assertEqual(initial === rescheduled, false, "the initial and reschedule target dates must never be the same day");
}

function testIsActiveNotificationStatusRecognizesActiveStates(): void {
  for (const status of ["queued", "sending", "retry_scheduled"]) {
    assertEqual(isActiveNotificationStatus(status), true, `${status} must be considered active`);
  }
}

function testIsActiveNotificationStatusRejectsTerminalStates(): void {
  for (const status of ["sent", "delivered", "failed", "cancelled", "skipped"]) {
    assertEqual(isActiveNotificationStatus(status), false, `${status} must NOT be considered active`);
  }
}

const checks: Array<() => void> = [
  testUniqueRunIdIsNonEmpty,
  testUniqueRunIdDoesNotCollideAcrossManyCalls,
  testUniqueRunIdIsUrlAndSelectorSafe,
  testLocalDateOffsetZeroIsTodayInTimezone,
  testLocalDateOffsetAddsWholeDays,
  testLocalDateOffsetCrossesMonthBoundary,
  testLocalDateOffsetDistinctDatesForInitialAndReschedule,
  testIsActiveNotificationStatusRecognizesActiveStates,
  testIsActiveNotificationStatusRejectsTerminalStates,
];

let failures = 0;
for (const check of checks) {
  try {
    check();
    console.log(`PASS ${check.name}`);
  } catch (err) {
    failures += 1;
    console.error(`FAIL ${check.name}: ${err instanceof Error ? err.message : err}`);
  }
}

if (failures > 0) {
  console.error(`${failures} check(s) failed.`);
  process.exit(1);
}
console.log(`All ${checks.length} checks passed.`);
