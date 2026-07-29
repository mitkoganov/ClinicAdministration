// Focused executable check (MED-008 repair cycle, Codex finding) - same
// dependency-free assertion-script approach as every other
// scripts/check-*.ts in this repository, run via
// `npm run check:playwright-evidence-conversion`.
//
// Exercises the pure mapping logic in
// convert-playwright-json-to-evidence.ts (collectSpecs/specOutcome/
// findOutcome) against hand-built Playwright-JSON-shaped fixtures -
// never a live Playwright run - so a regression in how a raw JSON
// report gets turned into PASS/FAIL/NOT_RUN evidence is caught without
// needing browsers installed.

import {
  collectSpecs,
  findOutcome,
  findSpec,
  ownerLifecycleStepOutcomes,
  OWNER_LIFECYCLE_STEP_FIELDS,
  specOutcome,
  type PlaywrightSpec,
  type PlaywrightStep,
  type PlaywrightSuite,
} from "./convert-playwright-json-to-evidence.ts";

function assertEqual(actual: unknown, expected: unknown, message: string): void {
  if (actual !== expected) {
    throw new Error(`${message}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
  }
}

function makeSpec(file: string, title: string, status: string): PlaywrightSpec {
  return {
    file,
    title,
    tests: [{ expectedStatus: "passed", results: [{ status }] }],
  };
}

function testSpecOutcomePassed(): void {
  assertEqual(specOutcome(makeSpec("a.spec.ts", "t", "passed")), "PASS", "a passed result is PASS");
}

function testSpecOutcomeFailed(): void {
  assertEqual(specOutcome(makeSpec("a.spec.ts", "t", "failed")), "FAIL", "a failed result is FAIL");
}

function testSpecOutcomeTimedOutIsFail(): void {
  assertEqual(specOutcome(makeSpec("a.spec.ts", "t", "timedOut")), "FAIL", "a timedOut result is FAIL");
}

function testSpecOutcomeSkipped(): void {
  assertEqual(specOutcome(makeSpec("a.spec.ts", "t", "skipped")), "SKIPPED", "a skipped result is SKIPPED");
}

function testSpecOutcomeNoResultsIsSkipped(): void {
  const spec: PlaywrightSpec = { file: "a.spec.ts", title: "t", tests: [] };
  assertEqual(specOutcome(spec), "SKIPPED", "a spec with zero results is SKIPPED");
}

function testCollectSpecsFlattensNestedSuites(): void {
  const suites: PlaywrightSuite[] = [
    {
      title: "outer",
      specs: [makeSpec("a.spec.ts", "top-level", "passed")],
      suites: [
        {
          title: "inner describe block",
          specs: [makeSpec("a.spec.ts", "nested", "passed")],
        },
      ],
    },
  ];
  const specs = collectSpecs(suites);
  assertEqual(specs.length, 2, "collectSpecs must flatten both the outer and nested spec");
  assertEqual(
    specs.some((s) => s.title === "nested"),
    true,
    "the nested describe block's spec must be present",
  );
}

function testFindOutcomeMatchesByFileAndTitle(): void {
  const specs = [
    makeSpec("e2e/owner-core-flow.spec.ts", "OWNER can log in, browse patients", "passed"),
    makeSpec("e2e/role-restrictions.spec.ts", "MANAGER can perform operational administration", "passed"),
  ];
  assertEqual(
    findOutcome(specs, "owner-core-flow", "OWNER can log in"),
    "PASS",
    "owner flow must resolve to PASS",
  );
  assertEqual(
    findOutcome(specs, "role-restrictions", "MANAGER can perform"),
    "PASS",
    "manager flow must resolve to PASS",
  );
}

function testFindOutcomeReturnsNotRunWhenAbsent(): void {
  const specs = [makeSpec("e2e/owner-core-flow.spec.ts", "OWNER can log in", "passed")];
  assertEqual(
    findOutcome(specs, "role-restrictions", "AUDITOR cannot create a patient"),
    "NOT_RUN",
    "a flow with no matching spec must be NOT_RUN, never a fabricated PASS",
  );
}

function testFindOutcomePropagatesFailure(): void {
  const specs = [makeSpec("e2e/owner-core-flow.spec.ts", "OWNER can log in", "failed")];
  assertEqual(
    findOutcome(specs, "owner-core-flow", "OWNER can log in"),
    "FAIL",
    "a failed matching spec must resolve to FAIL, never silently PASS",
  );
}

function makeSpecWithSteps(file: string, title: string, steps: PlaywrightStep[]): PlaywrightSpec {
  return {
    file,
    title,
    tests: [{ expectedStatus: "passed", results: [{ status: "passed", steps }] }],
  };
}

// MED-008 repair cycle (Codex finding): the OWNER lifecycle spec's
// test.step() titles map directly to evidence fields - these checks
// pin that mapping down without needing a live Playwright/browser run.

function testOwnerLifecycleOutcomesAllPassWhenEveryStepRanCleanly(): void {
  const steps: PlaywrightStep[] = OWNER_LIFECYCLE_STEP_FIELDS.map((title) => ({ title }));
  const spec = makeSpecWithSteps("e2e/owner-core-flow.spec.ts", "create, confirm, reschedule, and cancel", steps);
  const outcomes = ownerLifecycleStepOutcomes(spec);
  for (const field of OWNER_LIFECYCLE_STEP_FIELDS) {
    assertEqual(outcomes[field], "PASS", `${field} must be PASS when its step ran with no error`);
  }
}

function testOwnerLifecycleOutcomesReportFailForAnErroredStep(): void {
  const steps: PlaywrightStep[] = OWNER_LIFECYCLE_STEP_FIELDS.map((title) =>
    title === "owner_appointment_rescheduled" ? { title, error: { message: "boom" } } : { title },
  );
  const spec = makeSpecWithSteps("e2e/owner-core-flow.spec.ts", "create, confirm, reschedule, and cancel", steps);
  const outcomes = ownerLifecycleStepOutcomes(spec);
  assertEqual(outcomes.owner_appointment_rescheduled, "FAIL", "an errored step must report FAIL, never PASS");
  assertEqual(outcomes.owner_appointment_confirmed, "PASS", "an unrelated step's outcome must be unaffected");
}

function testOwnerLifecycleOutcomesReportNotRunForAMissingStep(): void {
  // The test aborted before reaching the cancellation phase - only the
  // steps that actually executed are present in Playwright's own step
  // list.
  const ranFields = OWNER_LIFECYCLE_STEP_FIELDS.slice(0, 4);
  const steps: PlaywrightStep[] = ranFields.map((title) => ({ title }));
  const spec = makeSpecWithSteps("e2e/owner-core-flow.spec.ts", "create, confirm, reschedule, and cancel", steps);
  const outcomes = ownerLifecycleStepOutcomes(spec);
  for (const field of ranFields) {
    assertEqual(outcomes[field], "PASS", `${field} ran and must be PASS`);
  }
  for (const field of OWNER_LIFECYCLE_STEP_FIELDS.slice(4)) {
    assertEqual(outcomes[field], "NOT_RUN", `${field} never ran and must be NOT_RUN, never a fabricated PASS`);
  }
}

function testOwnerLifecycleOutcomesAllNotRunWhenSpecMissing(): void {
  const outcomes = ownerLifecycleStepOutcomes(undefined);
  for (const field of OWNER_LIFECYCLE_STEP_FIELDS) {
    assertEqual(outcomes[field], "NOT_RUN", `${field} must be NOT_RUN when the owner lifecycle spec did not run at all`);
  }
}

function testFindSpecMatchesByFileAndTitleSubstring(): void {
  const specs = [
    makeSpec("e2e/owner-core-flow.spec.ts", "create, confirm, reschedule, and cancel an appointment end to end", "passed"),
  ];
  const spec = findSpec(specs, "owner-core-flow", "create, confirm, reschedule, and cancel");
  assertEqual(spec !== undefined, true, "findSpec must locate the owner lifecycle spec by file+title substring");
}

const checks: Array<() => void> = [
  testSpecOutcomePassed,
  testSpecOutcomeFailed,
  testSpecOutcomeTimedOutIsFail,
  testSpecOutcomeSkipped,
  testSpecOutcomeNoResultsIsSkipped,
  testCollectSpecsFlattensNestedSuites,
  testFindOutcomeMatchesByFileAndTitle,
  testFindOutcomeReturnsNotRunWhenAbsent,
  testFindOutcomePropagatesFailure,
  testOwnerLifecycleOutcomesAllPassWhenEveryStepRanCleanly,
  testOwnerLifecycleOutcomesReportFailForAnErroredStep,
  testOwnerLifecycleOutcomesReportNotRunForAMissingStep,
  testOwnerLifecycleOutcomesAllNotRunWhenSpecMissing,
  testFindSpecMatchesByFileAndTitleSubstring,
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
