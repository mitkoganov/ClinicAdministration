// MED-008 repair cycle (Codex finding): pure, framework-agnostic helpers
// backing the OWNER Playwright lifecycle scenario (see
// e2e/appointment-lifecycle-helpers.ts, which re-exports these) - kept
// here, outside e2e/, specifically so a plain `node scripts/check-*.ts`
// run (no Playwright/browser dependency, see scripts/check-calendar-
// time.ts for the established pattern) can exercise them directly. Never
// imports @playwright/test or anything else that only resolves inside
// Playwright's own bundler.

/** A short, collision-resistant suffix for a Playwright run's synthetic
 * fixtures - timestamp + random fragment, never a fixed literal that
 * could collide across concurrent/repeated runs against a persistent
 * environment. */
export function uniqueRunId(): string {
  return `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
}

/** `Intl.DateTimeFormat`'s "en-CA" locale formats as YYYY-MM-DD directly
 * - the same trick this app's own calendar-time.ts relies on for the
 * reverse direction - so "today"/"+N days" is computed in the CLINIC's
 * own timezone, never the machine-local or UTC calendar day (which can
 * silently disagree with the tenant's day near a midnight boundary). */
export function localDateOffsetInTimezone(timezone: string, dayOffset: number, nowMs: number = Date.now()): string {
  const instant = new Date(nowMs + dayOffset * 24 * 60 * 60 * 1000);
  return new Intl.DateTimeFormat("en-CA", { timeZone: timezone }).format(instant);
}

// Mirrors app/lib/notifications-api.ts's MessageStatus - a notification
// in one of these statuses is still "live" (could still be sent/
// retried) and must never remain after a cancellation.
const ACTIVE_NOTIFICATION_STATUSES = new Set(["queued", "sending", "retry_scheduled"]);

export function isActiveNotificationStatus(status: string): boolean {
  return ACTIVE_NOTIFICATION_STATUSES.has(status);
}
