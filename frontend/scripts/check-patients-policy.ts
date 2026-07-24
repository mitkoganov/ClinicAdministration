// Focused executable check for app/lib/patients-policy.ts (MED-006).
// There is no frontend test framework in this repository - see
// check-clinic-selection.ts for the established pattern this follows.
// Run via `npm run check:patients-policy`.

import {
  canArchivePatient,
  canCreatePatient,
  canEditPatient,
  canReadPatients,
  canReplaceIdentifier,
  type MembershipRole,
} from "../app/lib/patients-policy.ts";

function assertEqual(actual: unknown, expected: unknown, message: string): void {
  if (actual !== expected) {
    throw new Error(`${message}: expected ${String(expected)}, got ${String(actual)}`);
  }
}

const ALL_ROLES: MembershipRole[] = ["owner", "manager", "operator", "content_editor", "auditor"];

function testContentEditorHasNoPatientAccessAtAll(): void {
  for (const check of [canCreatePatient, canEditPatient, canArchivePatient, canReplaceIdentifier, canReadPatients]) {
    assertEqual(check("content_editor"), false, "content_editor must never have patient access");
  }
}

function testAuditorCanReadButNotWrite(): void {
  assertEqual(canReadPatients("auditor"), true, "auditor must be able to read patients (masked)");
  assertEqual(canCreatePatient("auditor"), false, "auditor must never create a patient");
  assertEqual(canEditPatient("auditor"), false, "auditor must never edit a patient");
  assertEqual(canArchivePatient("auditor"), false, "auditor must never archive a patient");
}

function testOperatorCanCreateAndEditButNotArchiveOrReplaceIdentifier(): void {
  assertEqual(canCreatePatient("operator"), true, "operator must be able to create a patient");
  assertEqual(canEditPatient("operator"), true, "operator must be able to edit a patient");
  assertEqual(canArchivePatient("operator"), false, "operator must never archive a patient");
  assertEqual(canReplaceIdentifier("operator"), false, "operator must never replace an identifier");
}

function testOwnerAndManagerHaveFullAccess(): void {
  for (const role of ["owner", "manager"] as const) {
    assertEqual(canCreatePatient(role), true, `${role} must be able to create a patient`);
    assertEqual(canEditPatient(role), true, `${role} must be able to edit a patient`);
    assertEqual(canArchivePatient(role), true, `${role} must be able to archive a patient`);
    assertEqual(canReplaceIdentifier(role), true, `${role} must be able to replace an identifier`);
    assertEqual(canReadPatients(role), true, `${role} must be able to read patients`);
  }
}

function testEveryRoleIsCoveredExhaustively(): void {
  for (const role of ALL_ROLES) {
    // Must never throw for any real role - a missing branch would be a bug.
    canCreatePatient(role);
    canEditPatient(role);
    canArchivePatient(role);
    canReplaceIdentifier(role);
    canReadPatients(role);
  }
}

const checks: Array<[string, () => void]> = [
  ["content_editor has zero patient access", testContentEditorHasNoPatientAccessAtAll],
  ["auditor can read but not write", testAuditorCanReadButNotWrite],
  ["operator can create/edit but not archive or replace identifier", testOperatorCanCreateAndEditButNotArchiveOrReplaceIdentifier],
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
