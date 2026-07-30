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
  combineOutcomes,
  computeEvidence,
  derivePhaseAndSafeErrorCode,
  evaluateJsonFreshness,
  findOutcome,
  findSpec,
  normalizePlaywrightResultStatus,
  ownerLifecycleStepOutcomes,
  OWNER_LIFECYCLE_STEP_FIELDS,
  REQUIRED_FIELDS,
  REQUIRED_FLOW_FIELDS,
  specOutcome,
  type PlaywrightJsonReport,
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

// --- MED-008 repair cycle (Codex finding): overall_result must be
// mandatory-field-gated - a focused/partial Playwright run (e.g. an
// OWNER-only or role-only filtered execution) must never produce a
// passing evidence report, even when every test that DID run passed.
// These fixtures model the real 10-test suite (see e2e/*.spec.ts) so a
// regression in the required-field contract is caught without needing
// browsers installed.

function ownerLifecycleSpec(steps: PlaywrightStep[] = OWNER_LIFECYCLE_STEP_FIELDS.map((title) => ({ title }))): PlaywrightSpec {
  return makeSpecWithSteps(
    "e2e/owner-core-flow.spec.ts",
    "OWNER can create, confirm, reschedule, and cancel an appointment end to end",
    steps,
  );
}

function fullSuiteSpecs(): PlaywrightSpec[] {
  return [
    makeSpec("e2e/owner-core-flow.spec.ts", "OWNER can log in, browse the patient registry, and view appointment notifications", "passed"),
    ownerLifecycleSpec(),
    makeSpec("e2e/role-restrictions.spec.ts", "MANAGER can perform operational administration (settings read succeeds)", "passed"),
    makeSpec("e2e/role-restrictions.spec.ts", "OPERATOR cannot edit notification settings (write role excludes OPERATOR)", "passed"),
    makeSpec("e2e/role-restrictions.spec.ts", "CONTENT_EDITOR has no patient PII access (backend rejects the list read)", "passed"),
    makeSpec("e2e/role-restrictions.spec.ts", "AUDITOR cannot create a patient (read-only enforced by the backend)", "passed"),
    makeSpec("e2e/tenant-isolation.spec.ts", "isolation tenant owner cannot read the primary tenant's patient by ID", "passed"),
    makeSpec("e2e/tenant-isolation.spec.ts", "isolation tenant owner's own patient list never contains the primary tenant's data", "passed"),
    makeSpec("e2e/csrf-and-session.spec.ts", "a mutating request with a missing/invalid CSRF token is rejected, never a raw 500", "passed"),
    makeSpec("e2e/csrf-and-session.spec.ts", "an unauthenticated request is rejected with a controlled 401, never a blank/raw error", "passed"),
  ];
}

function reportFromSpecs(specs: PlaywrightSpec[], overrides: Partial<PlaywrightJsonReport["stats"]> = {}): PlaywrightJsonReport {
  const flat = specs.flatMap((s) => s.tests.flatMap((t) => t.results));
  const unexpected = flat.filter((r) => r.status === "failed" || r.status === "timedOut").length;
  const skipped = flat.filter((r) => r.status === "skipped").length;
  const expected = flat.length - unexpected - skipped;
  return {
    suites: [{ specs }],
    stats: { expected, unexpected, skipped, flaky: 0, ...overrides },
  };
}

function assertTruthy(actual: unknown, message: string): void {
  if (!actual) throw new Error(message);
}

// 1: all required flows PASS -> overall PASS.
function testFullSuiteAllFieldsPassYieldsOverallPass(): void {
  const evidence = computeEvidence(reportFromSpecs(fullSuiteSpecs()));
  assertEqual(evidence.overallResult, "PASS", "a genuinely complete suite must yield overall PASS");
  assertEqual(evidence.requiredFieldsNotRun, 0, "a complete suite must have zero required fields NOT_RUN");
  assertEqual(evidence.requiredFieldsFailed, 0, "a complete suite must have zero required fields FAILED");
  assertEqual(evidence.missingRequiredFields.length, 0, "a complete suite must have no missing required fields");
}

// 2/3: manager_flow missing/NOT_RUN -> FAIL (removing its spec covers both - a spec that never ran is indistinguishable from one that was never present).
function testManagerFlowMissingYieldsOverallFail(): void {
  const specs = fullSuiteSpecs().filter((s) => !s.title.includes("MANAGER can perform"));
  const evidence = computeEvidence(reportFromSpecs(specs));
  assertEqual(evidence.fields.manager_flow, "NOT_RUN", "manager_flow must be NOT_RUN when its spec never ran");
  assertEqual(evidence.overallResult, "FAIL", "a missing manager_flow must fail the whole suite, never PASS");
  assertTruthy(evidence.missingRequiredFields.includes("manager_flow"), "manager_flow must be listed in missing_required_fields");
}

// 4: operator_flow skipped -> FAIL.
function testOperatorFlowSkippedYieldsOverallFail(): void {
  const specs = fullSuiteSpecs().map((s) =>
    s.title.includes("OPERATOR cannot edit") ? makeSpec(s.file, s.title, "skipped") : s,
  );
  const evidence = computeEvidence(reportFromSpecs(specs));
  assertEqual(evidence.fields.operator_flow, "NOT_RUN", "a fully-skipped spec must resolve to NOT_RUN, not a fabricated PASS");
  assertEqual(evidence.overallResult, "FAIL", "a skipped required scenario must fail the whole suite");
}

// 5: content_editor_flow missing -> FAIL.
function testContentEditorFlowMissingYieldsOverallFail(): void {
  const specs = fullSuiteSpecs().filter((s) => !s.title.includes("CONTENT_EDITOR"));
  const evidence = computeEvidence(reportFromSpecs(specs));
  assertEqual(evidence.overallResult, "FAIL", "a missing content_editor_flow must fail the whole suite");
  assertTruthy(evidence.missingRequiredFields.includes("content_editor_flow"), "content_editor_flow must be listed as missing");
}

// 6: auditor_flow failed -> FAIL.
function testAuditorFlowFailedYieldsOverallFail(): void {
  const specs = fullSuiteSpecs().map((s) =>
    s.title.includes("AUDITOR cannot create") ? makeSpec(s.file, s.title, "failed") : s,
  );
  const report = reportFromSpecs(specs);
  const evidence = computeEvidence(report);
  assertEqual(evidence.fields.auditor_flow, "FAIL", "auditor_flow must reflect the real failure");
  assertEqual(evidence.overallResult, "FAIL", "overall must be FAIL when a required flow genuinely failed");
  assertTruthy(evidence.failedRequiredFields.includes("auditor_flow"), "auditor_flow must be listed in failed_required_fields");
}

// 7: tenant_isolation missing -> FAIL.
function testTenantIsolationMissingYieldsOverallFail(): void {
  const specs = fullSuiteSpecs().filter((s) => !s.file.includes("tenant-isolation"));
  const evidence = computeEvidence(reportFromSpecs(specs));
  assertEqual(evidence.fields.tenant_isolation, "NOT_RUN", "tenant_isolation must be NOT_RUN when no isolation spec ran");
  assertEqual(evidence.overallResult, "FAIL", "a missing tenant_isolation coverage must fail the whole suite");
}

// 8: csrf NOT_RUN -> FAIL.
function testCsrfNotRunYieldsOverallFail(): void {
  const specs = fullSuiteSpecs().filter((s) => !s.title.includes("CSRF token is rejected"));
  const evidence = computeEvidence(reportFromSpecs(specs));
  assertEqual(evidence.fields.csrf, "NOT_RUN", "csrf must be NOT_RUN when its spec never ran");
  assertEqual(evidence.overallResult, "FAIL", "a missing CSRF scenario must fail the whole suite");
}

// 9: session_rejection skipped -> FAIL.
function testSessionRejectionSkippedYieldsOverallFail(): void {
  const specs = fullSuiteSpecs().map((s) =>
    s.title.includes("unauthenticated request is rejected") ? makeSpec(s.file, s.title, "skipped") : s,
  );
  const evidence = computeEvidence(reportFromSpecs(specs));
  assertEqual(evidence.fields.session_rejection, "NOT_RUN", "a skipped session-rejection spec must resolve to NOT_RUN");
  assertEqual(evidence.overallResult, "FAIL", "a skipped required session-rejection scenario must fail the whole suite");
}

// 10: OWNER lifecycle test PASS overall, one required step missing -> FAIL.
function testOwnerLifecycleMissingStepYieldsOverallFail(): void {
  const partialSteps = OWNER_LIFECYCLE_STEP_FIELDS.slice(0, 6).map((title) => ({ title }));
  const specs = fullSuiteSpecs().map((s) =>
    s.title.includes("create, confirm, reschedule") ? ownerLifecycleSpec(partialSteps) : s,
  );
  const evidence = computeEvidence(reportFromSpecs(specs));
  assertEqual(evidence.fields.owner_cancelled_reminders_inactive, "NOT_RUN", "an unreached step must be NOT_RUN");
  assertEqual(evidence.overallResult, "FAIL", "a missing OWNER lifecycle step must fail the whole suite even though the test itself passed");
}

// 11: OWNER lifecycle step failed -> FAIL.
function testOwnerLifecycleFailedStepYieldsOverallFail(): void {
  const steps = OWNER_LIFECYCLE_STEP_FIELDS.map((title) =>
    title === "owner_old_reminder_invalidated" ? { title, error: { message: "boom" } } : { title },
  );
  const specs = fullSuiteSpecs().map((s) =>
    s.title.includes("create, confirm, reschedule") ? ownerLifecycleSpec(steps) : s,
  );
  const evidence = computeEvidence(reportFromSpecs(specs));
  assertEqual(evidence.fields.owner_old_reminder_invalidated, "FAIL", "an errored step must be reported as FAIL");
  assertEqual(evidence.overallResult, "FAIL", "a failed OWNER lifecycle step must fail the whole suite");
}

// 12: raw test failure with all fields otherwise PASS -> FAIL.
function testRawTestFailureYieldsOverallFailEvenWithAllFieldsPass(): void {
  const specs = fullSuiteSpecs();
  const report = reportFromSpecs(specs);
  // Simulate an unrelated flaky/failed test outside the required set -
  // stats.unexpected > 0 even though every required field's own spec
  // still independently resolves PASS.
  report.stats.unexpected = 1;
  const evidence = computeEvidence(report);
  assertEqual(evidence.requiredFieldsFailed, 0, "no required field itself failed in this scenario");
  assertEqual(evidence.overallResult, "FAIL", "any raw unexpected test failure must fail the whole suite");
}

// 13: malformed JSON (unparseable) -> FAIL.
function testMalformedJsonYieldsOverallFail(): void {
  const evidence = computeEvidence(null, "Playwright JSON report at test-results/x.json could not be parsed: SyntaxError.");
  assertEqual(evidence.overallResult, "FAIL", "an unparseable report must never yield PASS");
  assertEqual(evidence.requiredFieldsNotRun, REQUIRED_FIELDS.length, "every required field must be NOT_RUN when the report could not be parsed");
}

// 14: zero tests -> FAIL.
function testZeroTestsYieldsOverallFail(): void {
  const evidence = computeEvidence({ suites: [], stats: { expected: 0, unexpected: 0, skipped: 0, flaky: 0 } });
  assertEqual(evidence.overallResult, "FAIL", "zero total tests must never yield PASS");
}

// 15: inconsistent totals (invalid stats block) -> FAIL.
function testInvalidStatsBlockYieldsOverallFail(): void {
  const badReport = { suites: [{ specs: fullSuiteSpecs() }], stats: { expected: "10", unexpected: 0, skipped: 0, flaky: 0 } } as unknown as PlaywrightJsonReport;
  const evidence = computeEvidence(badReport);
  assertEqual(evidence.overallResult, "FAIL", "a malformed/non-numeric stats block must never yield PASS");
  assertTruthy(evidence.parseError !== null, "an invalid stats block must be recorded as a parse error");
}

// 16: duplicate mapping with conflicting outcomes -> FAIL.
function testDuplicateMappingConflictingOutcomesYieldsFail(): void {
  const specs = [
    makeSpec("e2e/role-restrictions.spec.ts", "MANAGER can perform operational administration (settings read succeeds)", "passed"),
    makeSpec("e2e/role-restrictions.spec.ts", "MANAGER can perform operational administration (settings read succeeds)", "failed"),
  ];
  assertEqual(findOutcome(specs, "role-restrictions", "MANAGER can perform"), "FAIL", "a conflicting PASS+FAIL duplicate mapping must resolve to FAIL, never PASS");
}

function testCombineOutcomesRules(): void {
  assertEqual(combineOutcomes([]), "NOT_RUN", "zero outcomes must combine to NOT_RUN");
  assertEqual(combineOutcomes(["PASS", "PASS"]), "PASS", "all-PASS must combine to PASS");
  assertEqual(combineOutcomes(["SKIPPED", "SKIPPED"]), "NOT_RUN", "all-SKIPPED must combine to NOT_RUN, never PASS");
  assertEqual(combineOutcomes(["PASS", "FAIL"]), "FAIL", "any FAIL must dominate");
  assertEqual(combineOutcomes(["PASS", "SKIPPED"]), "FAIL", "an ambiguous PASS+SKIPPED mix must never silently resolve to PASS");
}

// 17: all mandatory fields PASS and an optional/unrelated extra test missing -> PASS.
function testExtraUnrelatedTestAbsentDoesNotAffectPass(): void {
  // The full suite fixture already represents exactly the 10 required
  // specs with nothing extra - this asserts adding one more UNRELATED
  // passing spec (not mapped to any required field) has no effect on
  // the PASS outcome either way.
  const specs = [...fullSuiteSpecs(), makeSpec("e2e/some-other.spec.ts", "an unrelated diagnostic check", "passed")];
  const evidence = computeEvidence(reportFromSpecs(specs));
  assertEqual(evidence.overallResult, "PASS", "an extra unrelated passing test must not affect a genuine PASS");
}

// 18: stale PASS replaced by FAIL - modeled at the pure-function level:
// re-computing evidence for a now-broken run must never be influenced
// by a previous PASS computation (computeEvidence is a pure function
// with no memoized/carried-over state).
function testRecomputingEvidenceNeverCarriesOverAPriorPass(): void {
  const passing = computeEvidence(reportFromSpecs(fullSuiteSpecs()));
  assertEqual(passing.overallResult, "PASS", "sanity: the full suite fixture is genuinely PASS");
  const broken = fullSuiteSpecs().filter((s) => !s.title.includes("MANAGER can perform"));
  const failing = computeEvidence(reportFromSpecs(broken));
  assertEqual(failing.overallResult, "FAIL", "a fresh computation for a broken run must be FAIL regardless of any prior PASS computation");
}

// 19: report contains missing/failed field names explicitly.
function testMissingAndFailedFieldNamesAreReportedExplicitly(): void {
  const specs = fullSuiteSpecs()
    .filter((s) => !s.title.includes("CONTENT_EDITOR"))
    .map((s) => (s.title.includes("AUDITOR cannot create") ? makeSpec(s.file, s.title, "failed") : s));
  const evidence = computeEvidence(reportFromSpecs(specs));
  assertEqual(JSON.stringify(evidence.missingRequiredFields), JSON.stringify(["content_editor_flow"]), "missing_required_fields must name exactly the NOT_RUN required field(s)");
  assertEqual(JSON.stringify(evidence.failedRequiredFields), JSON.stringify(["auditor_flow"]), "failed_required_fields must name exactly the FAILED required field(s)");
}

// 20: no hardcoded PASS fallback - every required field defaults to
// NOT_RUN before any spec is examined (verified structurally: an empty
// report's fields are ALL NOT_RUN, never PASS).
function testNoHardcodedPassFallback(): void {
  const evidence = computeEvidence({ suites: [], stats: { expected: 0, unexpected: 0, skipped: 0, flaky: 0 } });
  for (const field of REQUIRED_FIELDS) {
    assertEqual(evidence.fields[field], "NOT_RUN", `${field} must default to NOT_RUN, never PASS, absent any evidence`);
  }
}

// Part D item 14: OWNER-only / role-only / filtered-run partial-suite
// fixtures - a focused Playwright execution must never produce PASS
// evidence for the full MED-008 acceptance contract.

function testOwnerOnlyRunYieldsOverallFail(): void {
  const specs = fullSuiteSpecs().filter((s) => s.file.includes("owner-core-flow"));
  const evidence = computeEvidence(reportFromSpecs(specs));
  assertEqual(evidence.overallResult, "FAIL", "an OWNER-only focused run must never certify full MED-008 acceptance");
  for (const field of REQUIRED_FLOW_FIELDS) {
    if (field === "owner_flow") continue;
    assertEqual(evidence.fields[field], "NOT_RUN", `${field} must be NOT_RUN in an OWNER-only run`);
  }
}

function testRoleOnlyRunYieldsOverallFail(): void {
  const specs = fullSuiteSpecs().filter((s) => s.file.includes("role-restrictions"));
  const evidence = computeEvidence(reportFromSpecs(specs));
  assertEqual(evidence.overallResult, "FAIL", "a role-only focused run must never certify full MED-008 acceptance");
  for (const field of OWNER_LIFECYCLE_STEP_FIELDS) {
    assertEqual(evidence.fields[field], "NOT_RUN", `${field} must be NOT_RUN when the OWNER lifecycle spec never ran`);
  }
}

function testFilteredSingleTestRunYieldsOverallFail(): void {
  const specs = fullSuiteSpecs().filter((s) => s.title.includes("MANAGER can perform"));
  const evidence = computeEvidence(reportFromSpecs(specs));
  assertEqual(evidence.fields.manager_flow, "PASS", "the one test that did run must still resolve correctly");
  assertEqual(evidence.overallResult, "FAIL", "a single-test filtered run can never certify full MED-008 acceptance");
  assertTruthy(evidence.missingRequiredFields.length >= REQUIRED_FIELDS.length - 1, "every other required field must be reported missing");
}

// --- MED-008 repair cycle (Codex finding): fail-closed terminal-status
// classification - `interrupted` (and any other non-`passed`/`skipped`
// status) must never fall through to a PASS-shaped default.

function testNormalizeStatusPassed(): void {
  assertEqual(normalizePlaywrightResultStatus("passed"), "PASS", "'passed' must normalize to PASS");
}
function testNormalizeStatusSkipped(): void {
  assertEqual(normalizePlaywrightResultStatus("skipped"), "NOT_RUN", "'skipped' must normalize to NOT_RUN");
}
function testNormalizeStatusFailed(): void {
  assertEqual(normalizePlaywrightResultStatus("failed"), "FAIL", "'failed' must normalize to FAIL");
}
function testNormalizeStatusTimedOut(): void {
  assertEqual(normalizePlaywrightResultStatus("timedOut"), "FAIL", "'timedOut' must normalize to FAIL");
}
function testNormalizeStatusInterrupted(): void {
  assertEqual(normalizePlaywrightResultStatus("interrupted"), "FAIL", "'interrupted' must normalize to FAIL, never fall through to PASS");
}
function testNormalizeStatusUnknownString(): void {
  assertEqual(normalizePlaywrightResultStatus("some-future-status"), "FAIL", "an unrecognized status string must fail closed, never default to PASS");
}
function testNormalizeStatusMissing(): void {
  assertEqual(normalizePlaywrightResultStatus(undefined), "FAIL", "a missing status must fail closed");
  assertEqual(normalizePlaywrightResultStatus(null), "FAIL", "a null status must fail closed");
}
function testNormalizeStatusMalformed(): void {
  assertEqual(normalizePlaywrightResultStatus(42), "FAIL", "a non-string status must fail closed");
  assertEqual(normalizePlaywrightResultStatus({}), "FAIL", "an object status must fail closed");
}

function testSpecOutcomeInterruptedIsFail(): void {
  assertEqual(specOutcome(makeSpec("a.spec.ts", "t", "interrupted")), "FAIL", "an interrupted result is FAIL");
}
function testSpecOutcomeUnknownStatusIsFail(): void {
  assertEqual(specOutcome(makeSpec("a.spec.ts", "t", "weird-status")), "FAIL", "an unrecognized status is FAIL, never PASS");
}
function testSpecOutcomeEmptyResultsArrayIsFail(): void {
  // A test ENTRY exists (Playwright scheduled it) but produced zero
  // recorded result attempts - never treated the same as "never
  // scheduled at all" (spec.tests === []), which stays SKIPPED.
  const spec: PlaywrightSpec = { file: "a.spec.ts", title: "t", tests: [{ expectedStatus: "passed", results: [] }] };
  assertEqual(specOutcome(spec), "FAIL", "a test entry with zero recorded results must be FAIL, never a silent skip");
}
function testSpecOutcomePassedPlusInterruptedDuplicateIsFail(): void {
  const spec: PlaywrightSpec = {
    file: "a.spec.ts",
    title: "t",
    tests: [{ expectedStatus: "passed", results: [{ status: "passed" }, { status: "interrupted" }] }],
  };
  assertEqual(specOutcome(spec), "FAIL", "a passed+interrupted combination must be FAIL - any FAIL-classified result always dominates");
}
function testSpecOutcomeInterruptedPlusSkippedIsFail(): void {
  const spec: PlaywrightSpec = {
    file: "a.spec.ts",
    title: "t",
    tests: [{ expectedStatus: "passed", results: [{ status: "interrupted" }, { status: "skipped" }] }],
  };
  assertEqual(specOutcome(spec), "FAIL", "interrupted+skipped must be FAIL, not NOT_RUN");
}

function testFindOutcomeInterruptedRequiredFieldYieldsFail(): void {
  const specs = [makeSpec("e2e/role-restrictions.spec.ts", "MANAGER can perform operational administration (settings read succeeds)", "interrupted")];
  assertEqual(findOutcome(specs, "role-restrictions", "MANAGER can perform"), "FAIL", "an interrupted required scenario must resolve to FAIL");
}

function testInterruptedRequiredFieldFailsOverallEvidence(): void {
  const specs = fullSuiteSpecs().map((s) => (s.title.includes("MANAGER can perform") ? makeSpec(s.file, s.title, "interrupted") : s));
  const evidence = computeEvidence(reportFromSpecs(specs));
  assertEqual(evidence.fields.manager_flow, "FAIL", "manager_flow must reflect the interrupted result as FAIL");
  assertEqual(evidence.overallResult, "FAIL", "an interrupted required field must fail the whole suite");
  assertTruthy(evidence.failedRequiredFields.includes("manager_flow"), "manager_flow must be listed in failed_required_fields");
}

// Review scenario 56: an `interrupted` result OUTSIDE the required-field
// set is never counted by Playwright's own `stats.unexpected` (it only
// counts `failed`/`timedOut`) - every required field can still resolve
// PASS/NOT_RUN cleanly while an interrupted test elsewhere in the suite
// silently drops. `tests_interrupted` is an independent, whole-suite
// scan that must catch this and force overall_result FAIL regardless of
// the required-field gate.
function testUnrelatedInterruptedTestOutsideRequiredFieldsFailsOverall(): void {
  const specs = [...fullSuiteSpecs(), makeSpec("e2e/some-other.spec.ts", "an unrelated diagnostic check", "interrupted")];
  const evidence = computeEvidence(reportFromSpecs(specs));
  assertEqual(evidence.requiredFieldsFailed, 0, "no required field itself is affected by the unrelated interrupted test");
  assertEqual(evidence.requiredFieldsNotRun, 0, "no required field is left NOT_RUN either");
  assertEqual(evidence.testsInterrupted, 1, "tests_interrupted must count the interrupted result even outside the required-field set");
  assertEqual(evidence.overallResult, "FAIL", "an interrupted result anywhere in the suite must fail overall_result, even with every required field otherwise PASS");
}

function testNoInterruptedTestsYieldsZeroCount(): void {
  const evidence = computeEvidence(reportFromSpecs(fullSuiteSpecs()));
  assertEqual(evidence.testsInterrupted, 0, "a clean full-suite run must report tests_interrupted: 0");
}

// --- MED-008 repair cycle (Codex finding): stale/missing Playwright
// JSON prevention - evaluateJsonFreshness must never trust a missing,
// empty, or older-than-this-run JSON file.

function testJsonFreshnessMissingFileIsFail(): void {
  const result = evaluateJsonFreshness({ exists: false, sizeBytes: 0, modifiedAtMs: null, startedAtMs: null });
  assertEqual(result.result, "FAIL", "a missing JSON file must fail freshness validation");
  assertEqual(result.reason, "playwright_results_missing", "the reason must identify the missing file");
}
function testJsonFreshnessZeroByteFileIsFail(): void {
  const result = evaluateJsonFreshness({ exists: true, sizeBytes: 0, modifiedAtMs: 1000, startedAtMs: 500 });
  assertEqual(result.result, "FAIL", "a zero-byte JSON file must fail freshness validation");
  assertEqual(result.reason, "playwright_results_empty", "the reason must identify the empty file");
}
function testJsonFreshnessStaleFileIsFail(): void {
  // Modified well BEFORE this run started - a leftover from a prior run.
  const result = evaluateJsonFreshness({ exists: true, sizeBytes: 100, modifiedAtMs: 1_000, startedAtMs: 100_000 });
  assertEqual(result.result, "FAIL", "a JSON file older than this run's start time must fail freshness validation");
  assertEqual(result.reason, "playwright_results_stale", "the reason must identify the stale file");
}
function testJsonFreshnessFreshFileIsPass(): void {
  const result = evaluateJsonFreshness({ exists: true, sizeBytes: 100, modifiedAtMs: 100_500, startedAtMs: 100_000 });
  assertEqual(result.result, "PASS", "a JSON file modified after this run started must pass freshness validation");
}
function testJsonFreshnessWithinClockSkewToleranceIsPass(): void {
  // Modified 2s "before" the recorded start time - within the tolerance
  // for filesystem/clock skew, not treated as stale.
  const result = evaluateJsonFreshness({ exists: true, sizeBytes: 100, modifiedAtMs: 98_500, startedAtMs: 100_000 });
  assertEqual(result.result, "PASS", "a small clock-skew difference must not be treated as stale");
}
function testJsonFreshnessWithoutStartedAtSkipsStalenessCheck(): void {
  const result = evaluateJsonFreshness({ exists: true, sizeBytes: 100, modifiedAtMs: 1, startedAtMs: null });
  assertEqual(result.result, "PASS", "a caller that never supplied a start time must not trigger a staleness failure by itself");
}

// --- MED-008 repair cycle (Codex finding): phase/safe_error_code must
// name the exact stage/reason a run never got past, matching the
// established run-smoke-test.ps1 evidence convention.

function testDerivePhaseMissingJsonYieldsPlaywrightResultMissing(): void {
  const { phase, safeErrorCode } = derivePhaseAndSafeErrorCode("FAIL", "playwright_results_missing", false, null);
  assertEqual(phase, "playwright_execution", "a missing JSON file must report the playwright_execution phase");
  assertEqual(safeErrorCode, "PLAYWRIGHT_RESULT_MISSING", "a missing JSON file must report PLAYWRIGHT_RESULT_MISSING");
}
function testDerivePhaseEmptyJsonYieldsPlaywrightResultEmpty(): void {
  const { safeErrorCode } = derivePhaseAndSafeErrorCode("FAIL", "playwright_results_empty", false, null);
  assertEqual(safeErrorCode, "PLAYWRIGHT_RESULT_EMPTY", "an empty JSON file must report PLAYWRIGHT_RESULT_EMPTY");
}
function testDerivePhaseStaleJsonYieldsPlaywrightResultStale(): void {
  const { safeErrorCode } = derivePhaseAndSafeErrorCode("FAIL", "playwright_results_stale", false, null);
  assertEqual(safeErrorCode, "PLAYWRIGHT_RESULT_STALE", "a stale JSON file must report PLAYWRIGHT_RESULT_STALE");
}
function testDerivePhaseUnparseableJsonYieldsPlaywrightResultUnparseable(): void {
  const { phase, safeErrorCode } = derivePhaseAndSafeErrorCode("PASS", null, true, null);
  assertEqual(phase, "playwright_execution", "an unparseable JSON file must report the playwright_execution phase");
  assertEqual(safeErrorCode, "PLAYWRIGHT_RESULT_UNPARSEABLE", "an unparseable JSON file must report PLAYWRIGHT_RESULT_UNPARSEABLE");
}
function testDerivePhaseInvalidEvidenceYieldsPlaywrightResultInvalid(): void {
  const { phase, safeErrorCode } = derivePhaseAndSafeErrorCode("PASS", null, false, "invalid stats block");
  assertEqual(phase, "playwright_execution", "an invalid parsed report must report the playwright_execution phase");
  assertEqual(safeErrorCode, "PLAYWRIGHT_RESULT_INVALID", "an invalid parsed report must report PLAYWRIGHT_RESULT_INVALID");
}
function testDerivePhaseCleanRunYieldsEvidenceEvaluationNone(): void {
  const { phase, safeErrorCode } = derivePhaseAndSafeErrorCode("PASS", null, false, null);
  assertEqual(phase, "evidence_evaluation", "a genuinely fresh, parseable, structurally valid report must report the evidence_evaluation phase");
  assertEqual(safeErrorCode, "none", "a genuinely fresh, parseable, structurally valid report must report safe_error_code none");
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
  testFullSuiteAllFieldsPassYieldsOverallPass,
  testManagerFlowMissingYieldsOverallFail,
  testOperatorFlowSkippedYieldsOverallFail,
  testContentEditorFlowMissingYieldsOverallFail,
  testAuditorFlowFailedYieldsOverallFail,
  testTenantIsolationMissingYieldsOverallFail,
  testCsrfNotRunYieldsOverallFail,
  testSessionRejectionSkippedYieldsOverallFail,
  testOwnerLifecycleMissingStepYieldsOverallFail,
  testOwnerLifecycleFailedStepYieldsOverallFail,
  testRawTestFailureYieldsOverallFailEvenWithAllFieldsPass,
  testMalformedJsonYieldsOverallFail,
  testZeroTestsYieldsOverallFail,
  testInvalidStatsBlockYieldsOverallFail,
  testDuplicateMappingConflictingOutcomesYieldsFail,
  testCombineOutcomesRules,
  testExtraUnrelatedTestAbsentDoesNotAffectPass,
  testRecomputingEvidenceNeverCarriesOverAPriorPass,
  testMissingAndFailedFieldNamesAreReportedExplicitly,
  testNoHardcodedPassFallback,
  testOwnerOnlyRunYieldsOverallFail,
  testRoleOnlyRunYieldsOverallFail,
  testFilteredSingleTestRunYieldsOverallFail,
  testNormalizeStatusPassed,
  testNormalizeStatusSkipped,
  testNormalizeStatusFailed,
  testNormalizeStatusTimedOut,
  testNormalizeStatusInterrupted,
  testNormalizeStatusUnknownString,
  testNormalizeStatusMissing,
  testNormalizeStatusMalformed,
  testSpecOutcomeInterruptedIsFail,
  testSpecOutcomeUnknownStatusIsFail,
  testSpecOutcomeEmptyResultsArrayIsFail,
  testSpecOutcomePassedPlusInterruptedDuplicateIsFail,
  testSpecOutcomeInterruptedPlusSkippedIsFail,
  testFindOutcomeInterruptedRequiredFieldYieldsFail,
  testInterruptedRequiredFieldFailsOverallEvidence,
  testUnrelatedInterruptedTestOutsideRequiredFieldsFailsOverall,
  testNoInterruptedTestsYieldsZeroCount,
  testJsonFreshnessMissingFileIsFail,
  testJsonFreshnessZeroByteFileIsFail,
  testJsonFreshnessStaleFileIsFail,
  testJsonFreshnessFreshFileIsPass,
  testJsonFreshnessWithinClockSkewToleranceIsPass,
  testJsonFreshnessWithoutStartedAtSkipsStalenessCheck,
  testDerivePhaseMissingJsonYieldsPlaywrightResultMissing,
  testDerivePhaseEmptyJsonYieldsPlaywrightResultEmpty,
  testDerivePhaseStaleJsonYieldsPlaywrightResultStale,
  testDerivePhaseUnparseableJsonYieldsPlaywrightResultUnparseable,
  testDerivePhaseInvalidEvidenceYieldsPlaywrightResultInvalid,
  testDerivePhaseCleanRunYieldsEvidenceEvaluationNone,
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
