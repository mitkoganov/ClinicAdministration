// Focused executable check for app/lib/notifications-policy.ts (MED-007).
// There is no frontend test framework in this repository - see
// check-patients-policy.ts for the established pattern this follows.
// Run via `npm run check:notifications-policy`.

import {
  canEditCommunicationPreferences,
  canEditNotificationSettings,
  canEditReminderRules,
  canEditTemplates,
  canPreviewRealAppointment,
  canSendOrResend,
  canViewNotificationHistory,
  canViewNotificationSettings,
  canViewRenderedBody,
  canViewReminderRules,
  canViewTemplates,
  type MembershipRole,
} from "../app/lib/notifications-policy.ts";

function assertEqual(actual: unknown, expected: unknown, message: string): void {
  if (actual !== expected) {
    throw new Error(`${message}: expected ${String(expected)}, got ${String(actual)}`);
  }
}

const ALL_ROLES: MembershipRole[] = ["owner", "manager", "operator", "content_editor", "auditor"];

const ALL_CHECKS = [
  canViewNotificationSettings,
  canEditNotificationSettings,
  canViewReminderRules,
  canEditReminderRules,
  canViewTemplates,
  canEditTemplates,
  canPreviewRealAppointment,
  canViewNotificationHistory,
  canSendOrResend,
  canViewRenderedBody,
  canEditCommunicationPreferences,
];

function testContentEditorOnlyHasTemplateAccess(): void {
  assertEqual(canViewTemplates("content_editor"), true, "content_editor must be able to view templates");
  assertEqual(canEditTemplates("content_editor"), true, "content_editor must be able to edit templates");
  for (const check of [
    canViewNotificationSettings,
    canEditNotificationSettings,
    canViewReminderRules,
    canEditReminderRules,
    canPreviewRealAppointment,
    canViewNotificationHistory,
    canSendOrResend,
    canViewRenderedBody,
    canEditCommunicationPreferences,
  ]) {
    assertEqual(check("content_editor"), false, "content_editor must have zero PII/history/send access");
  }
}

function testAuditorSeesHistoryMaskedNeverBody(): void {
  assertEqual(canViewNotificationSettings("auditor"), true, "auditor must be able to view settings");
  assertEqual(canEditNotificationSettings("auditor"), false, "auditor must never edit settings");
  assertEqual(canViewReminderRules("auditor"), true, "auditor must be able to view reminder rules");
  assertEqual(canEditReminderRules("auditor"), false, "auditor must never edit reminder rules");
  assertEqual(canViewTemplates("auditor"), true, "auditor must be able to view templates");
  assertEqual(canEditTemplates("auditor"), false, "auditor must never edit templates");
  assertEqual(canViewNotificationHistory("auditor"), true, "auditor must be able to view history");
  assertEqual(canViewRenderedBody("auditor"), false, "auditor must never see the rendered body");
  assertEqual(canSendOrResend("auditor"), false, "auditor must never send/resend");
  assertEqual(
    canPreviewRealAppointment("auditor"),
    false,
    "auditor must never preview against a real appointment",
  );
  assertEqual(
    canEditCommunicationPreferences("auditor"),
    false,
    "auditor must never edit communication preferences",
  );
}

function testOperatorCanSendAndViewButNotConfigure(): void {
  assertEqual(canSendOrResend("operator"), true, "operator must be able to send/resend");
  assertEqual(canViewRenderedBody("operator"), true, "operator must be able to see the rendered body");
  assertEqual(canPreviewRealAppointment("operator"), true, "operator must be able to preview real context");
  assertEqual(canEditNotificationSettings("operator"), false, "operator must never edit settings");
  assertEqual(canEditReminderRules("operator"), false, "operator must never edit reminder rules");
  assertEqual(canEditTemplates("operator"), false, "operator must never edit templates");
  assertEqual(
    canEditCommunicationPreferences("operator"),
    true,
    "operator must be able to edit communication preferences",
  );
}

function testOwnerAndManagerHaveFullAccess(): void {
  for (const role of ["owner", "manager"] as const) {
    for (const check of ALL_CHECKS) {
      assertEqual(check(role), true, `${role} must have full notification access`);
    }
  }
}

function testEveryRoleIsCoveredExhaustively(): void {
  for (const role of ALL_ROLES) {
    for (const check of ALL_CHECKS) {
      // Must never throw for any real role - a missing branch would be a bug.
      check(role);
    }
  }
}

const checks: Array<[string, () => void]> = [
  ["content_editor has template-only access", testContentEditorOnlyHasTemplateAccess],
  ["auditor sees masked/redacted history, never the rendered body", testAuditorSeesHistoryMaskedNeverBody],
  ["operator can send/view but not configure", testOperatorCanSendAndViewButNotConfigure],
  ["owner and manager have full access", testOwnerAndManagerHaveFullAccess],
  ["every real role is covered without throwing", testEveryRoleIsCoveredExhaustively],
];

let failures = 0;
for (const [name, check] of checks) {
  try {
    check();
    console.log(`ok - ${name}`);
  } catch (error) {
    failures += 1;
    console.error(`FAIL - ${name}: ${error instanceof Error ? error.message : String(error)}`);
  }
}

if (failures > 0) {
  console.error(`${failures} check(s) failed`);
  process.exit(1);
}
console.log(`${checks.length} check(s) passed`);
