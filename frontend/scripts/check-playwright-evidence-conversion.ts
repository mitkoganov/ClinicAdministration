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
  specOutcome,
  type PlaywrightSpec,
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
