// MED-008 repair cycle (Codex finding): the Playwright suite was run
// live but its result was never persisted, so a review could not verify
// it had actually happened. Reads Playwright's own built-in JSON
// reporter output (never hand-parsed terminal text) and writes a
// compact, deterministic, credential-free Markdown evidence report -
// never embedding screenshots, traces, or the raw JSON itself.
//
// Usage (see package.json's "e2e:evidence" script, which chains both):
//   npx playwright test    # playwright.config.ts's own "json" reporter
//                           # always writes test-results/playwright-results.json
//   node scripts/convert-playwright-json-to-evidence.ts test-results/playwright-results.json <report-path>
//
// MED-008 repair cycle (Codex finding, later cycle): `overall_result`
// previously only failed on a raw Playwright test failure or a missing/
// incomplete OWNER lifecycle step - every OTHER required MED-008 field
// (manager_flow, operator_flow, content_editor_flow, auditor_flow,
// tenant_isolation, csrf, session_rejection, and even owner_flow itself)
// could sit at NOT_RUN while overall_result still reported PASS, so a
// focused/partial Playwright run (e.g. `npx playwright test -g OWNER`)
// could certify MED-008 acceptance evidence without the mandatory role/
// authorization/isolation/CSRF scenarios ever executing. See
// REQUIRED_FIELDS below - the single authoritative list every one of
// these fields is drawn from; overall_result is PASS only when every
// required field is exactly PASS (never NOT_RUN, never FAIL), in
// addition to the raw test-count check.
//
// MED-008 repair cycle (Codex finding, yet later cycle): `specOutcome`
// only treated `failed`/`timedOut` as failures - a Playwright result
// status of `interrupted` (or any other non-`passed`, non-`skipped`
// value, including a missing/malformed status) fell through to a
// PASS-shaped default. See `normalizePlaywrightResultStatus` below:
// FAIL is now the fail-closed default for anything that is not exactly
// `passed` or `skipped` - there is no default-PASS branch anywhere in
// this file.

import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";
import { execSync } from "node:child_process";
import { fileURLToPath } from "node:url";

export interface PlaywrightStep {
  title: string;
  error?: unknown;
}

export interface PlaywrightTestResult {
  status: string;
  steps?: PlaywrightStep[];
}

export interface PlaywrightTest {
  expectedStatus: string;
  results: PlaywrightTestResult[];
}

export interface PlaywrightSpec {
  title: string;
  file: string;
  tests: PlaywrightTest[];
}

export interface PlaywrightSuite {
  title?: string;
  file?: string;
  specs?: PlaywrightSpec[];
  suites?: PlaywrightSuite[];
}

export interface PlaywrightJsonReport {
  suites: PlaywrightSuite[];
  stats: {
    expected: number;
    unexpected: number;
    skipped: number;
    flaky: number;
  };
}

export function collectSpecs(suites: PlaywrightSuite[]): PlaywrightSpec[] {
  const specs: PlaywrightSpec[] = [];
  for (const suite of suites) {
    if (suite.specs) specs.push(...suite.specs);
    if (suite.suites) specs.push(...collectSpecs(suite.suites));
  }
  return specs;
}

// MED-008 repair cycle (Codex finding): fail-closed status normalization
// - `passed` is the ONLY status that ever maps to PASS, `skipped` is the
// only one that ever maps to NOT_RUN; every other value - `failed`,
// `timedOut`, `interrupted`, any future/unknown Playwright status
// string, a missing status, or a malformed (non-string) status - maps
// to FAIL. There is deliberately no default-PASS branch: an aborted or
// unrecognized result must never be silently treated as passing
// acceptance evidence.
export type NormalizedResultStatus = "PASS" | "FAIL" | "NOT_RUN";

export function normalizePlaywrightResultStatus(status: unknown): NormalizedResultStatus {
  if (status === "passed") return "PASS";
  if (status === "skipped") return "NOT_RUN";
  return "FAIL";
}

export function specOutcome(spec: PlaywrightSpec): "PASS" | "FAIL" | "SKIPPED" {
  // No test entries at all (e.g. filtered out of this run entirely) -
  // genuinely never scheduled, not an anomaly.
  if (spec.tests.length === 0) return "SKIPPED";
  const allResults = spec.tests.flatMap((t) => t.results);
  // Test entries exist but produced ZERO recorded result attempts -
  // this is never benign (a real Playwright run always records at
  // least one result per attempted test) and must never be treated the
  // same as "never scheduled" - e.g. a crash between test-start and
  // result-write.
  if (allResults.length === 0) return "FAIL";
  const normalized = allResults.map((r) => normalizePlaywrightResultStatus(r.status));
  if (normalized.some((n) => n === "FAIL")) return "FAIL";
  if (normalized.every((n) => n === "NOT_RUN")) return "SKIPPED";
  return "PASS";
}

export function findSpec(
  specs: PlaywrightSpec[],
  fileIncludes: string,
  titleIncludes: string,
): PlaywrightSpec | undefined {
  return specs.find((s) => s.file.includes(fileIncludes) && s.title.includes(titleIncludes));
}

export function findAllSpecs(
  specs: PlaywrightSpec[],
  fileIncludes: string,
  titleIncludes: string,
): PlaywrightSpec[] {
  return specs.filter((s) => s.file.includes(fileIncludes) && s.title.includes(titleIncludes));
}

// MED-008 repair cycle (Codex finding): more than one spec can map to
// the same required field (e.g. a retried/duplicated title match) - the
// combination rule is never "take the first one found":
//   - zero matches -> NOT_RUN (nothing to aggregate);
//   - any match FAILED -> FAIL (a single real failure always wins);
//   - every match SKIPPED -> NOT_RUN (never ran for real);
//   - every match PASS -> PASS;
//   - anything else (a PASS mixed with a SKIPPED, or an otherwise
//     ambiguous combination) -> FAIL, never silently PASS - an
//     unexplained partial result must never be presented as a clean
//     required-field PASS.
export function combineOutcomes(outcomes: Array<"PASS" | "FAIL" | "SKIPPED">): string {
  if (outcomes.length === 0) return "NOT_RUN";
  if (outcomes.some((o) => o === "FAIL")) return "FAIL";
  if (outcomes.every((o) => o === "SKIPPED")) return "NOT_RUN";
  if (outcomes.every((o) => o === "PASS")) return "PASS";
  return "FAIL";
}

export function findOutcome(specs: PlaywrightSpec[], fileIncludes: string, titleIncludes: string): string {
  const matches = findAllSpecs(specs, fileIncludes, titleIncludes);
  if (matches.length === 0) return "NOT_RUN";
  return combineOutcomes(matches.map(specOutcome));
}

// MED-008 repair cycle (Codex finding): the OWNER lifecycle scenario
// records one test.step() per required patient/appointment lifecycle
// phase (see e2e/owner-core-flow.spec.ts) - this maps those step
// titles directly to evidence fields, one PASS/FAIL/NOT_RUN per field,
// never a single hardcoded PASS for the whole flow. A step that never
// ran (missing spec, or the test aborted before reaching it) reports
// NOT_RUN, the same convention the existing per-role flow fields above
// already use.
export const OWNER_LIFECYCLE_STEP_FIELDS = [
  "owner_patient_created",
  "owner_appointment_created",
  "owner_appointment_confirmed",
  "owner_initial_reminder_found",
  "owner_appointment_rescheduled",
  "owner_old_reminder_invalidated",
  "owner_new_reminder_materialized",
  "owner_appointment_cancelled",
  "owner_cancelled_reminders_inactive",
  "owner_flow_cleanup",
] as const;

export function ownerLifecycleStepOutcomes(spec: PlaywrightSpec | undefined): Record<string, string> {
  const outcomes: Record<string, string> = {};
  for (const field of OWNER_LIFECYCLE_STEP_FIELDS) outcomes[field] = "NOT_RUN";
  if (!spec) return outcomes;
  const allSteps = spec.tests.flatMap((t) => t.results.flatMap((r) => r.steps ?? []));
  for (const field of OWNER_LIFECYCLE_STEP_FIELDS) {
    const step = allSteps.find((s) => s.title === field);
    if (step) outcomes[field] = step.error ? "FAIL" : "PASS";
  }
  return outcomes;
}

// The single authoritative required-field list (MED-008 repair cycle,
// Codex finding) - every field here MUST be exactly "PASS" for
// overall_result to ever be PASS. Never duplicated/redefined elsewhere -
// both the converter itself and any other tool checking this evidence
// (see .ai-workflow/scripts/run-review.ps1/run-acceptance-summary.ps1)
// import this same constant rather than hand-maintaining their own copy.
export const REQUIRED_FLOW_FIELDS = [
  "owner_flow",
  "manager_flow",
  "operator_flow",
  "content_editor_flow",
  "auditor_flow",
  "tenant_isolation",
  "csrf",
  "session_rejection",
] as const;

export const REQUIRED_FIELDS: readonly string[] = [
  ...REQUIRED_FLOW_FIELDS,
  ...OWNER_LIFECYCLE_STEP_FIELDS,
];

export interface EvidenceComputation {
  testsTotal: number;
  testsPassed: number;
  testsFailed: number;
  testsSkipped: number;
  fields: Record<string, string>;
  requiredFieldsTotal: number;
  requiredFieldsPassed: number;
  requiredFieldsFailed: number;
  requiredFieldsNotRun: number;
  missingRequiredFields: string[];
  failedRequiredFields: string[];
  overallResult: "PASS" | "FAIL";
  parseError: string | null;
}

/** Pure evaluation of one parsed (or unparseable) Playwright JSON report
 * into the full MED-008 evidence contract - no filesystem/git access, so
 * this is directly testable against hand-built fixtures. `report` is
 * `null` when the JSON file did not exist or failed to parse/validate;
 * `parseError`, if given, is recorded and forces overall_result to FAIL
 * regardless of anything else (a converter that cannot trust its input
 * must never guess a PASS). */
export function computeEvidence(report: PlaywrightJsonReport | null, parseError: string | null = null): EvidenceComputation {
  const fields: Record<string, string> = {};
  for (const field of REQUIRED_FIELDS) fields[field] = "NOT_RUN";

  let testsTotal = 0;
  let testsPassed = 0;
  let testsFailed = 0;
  let testsSkipped = 0;
  let effectiveParseError = parseError;

  if (report && !parseError) {
    const stats = report.stats;
    const statsValid =
      stats != null &&
      typeof stats.expected === "number" &&
      typeof stats.unexpected === "number" &&
      typeof stats.skipped === "number" &&
      typeof stats.flaky === "number";

    if (!statsValid) {
      effectiveParseError = "Playwright JSON report is missing or has an invalid 'stats' block (expected/unexpected/skipped/flaky).";
    } else {
      testsPassed = stats.expected;
      testsFailed = stats.unexpected;
      testsSkipped = stats.skipped;
      testsTotal = testsPassed + testsFailed + testsSkipped + stats.flaky;

      const specs = collectSpecs(report.suites ?? []);
      fields.owner_flow = findOutcome(specs, "owner-core-flow", "OWNER can log in");
      fields.manager_flow = findOutcome(specs, "role-restrictions", "MANAGER can perform");
      fields.operator_flow = findOutcome(specs, "role-restrictions", "OPERATOR cannot edit");
      fields.content_editor_flow = findOutcome(specs, "role-restrictions", "CONTENT_EDITOR has no patient PII access");
      fields.auditor_flow = findOutcome(specs, "role-restrictions", "AUDITOR cannot create a patient");
      const isolationSpecs = findAllSpecs(specs, "tenant-isolation", "");
      fields.tenant_isolation =
        isolationSpecs.length > 0 ? combineOutcomes(isolationSpecs.map(specOutcome)) : "NOT_RUN";
      fields.csrf = findOutcome(specs, "csrf-and-session", "CSRF token is rejected");
      fields.session_rejection = findOutcome(specs, "csrf-and-session", "unauthenticated request is rejected");

      const ownerLifecycleSpec = findSpec(specs, "owner-core-flow", "create, confirm, reschedule, and cancel");
      const ownerOutcomes = ownerLifecycleStepOutcomes(ownerLifecycleSpec);
      for (const field of OWNER_LIFECYCLE_STEP_FIELDS) fields[field] = ownerOutcomes[field];
    }
  }

  const requiredFieldsPassed = REQUIRED_FIELDS.filter((f) => fields[f] === "PASS").length;
  const requiredFieldsFailed = REQUIRED_FIELDS.filter((f) => fields[f] === "FAIL").length;
  const requiredFieldsNotRun = REQUIRED_FIELDS.length - requiredFieldsPassed - requiredFieldsFailed;
  const missingRequiredFields = REQUIRED_FIELDS.filter((f) => fields[f] === "NOT_RUN");
  const failedRequiredFields = REQUIRED_FIELDS.filter((f) => fields[f] === "FAIL");

  // Totals-consistency guard (Part C item 10): testsTotal is computed as
  // the sum of its own parts by construction above, so this can only
  // fail if one of those parts was itself NaN/negative - defense in
  // depth against a corrupt-but-type-valid stats block.
  const totalsConsistent =
    testsPassed >= 0 &&
    testsFailed >= 0 &&
    testsSkipped >= 0 &&
    testsPassed + testsFailed + testsSkipped <= testsTotal;

  const overallResult: "PASS" | "FAIL" =
    !effectiveParseError &&
    totalsConsistent &&
    testsTotal > 0 &&
    testsFailed === 0 &&
    requiredFieldsFailed === 0 &&
    requiredFieldsNotRun === 0
      ? "PASS"
      : "FAIL";

  return {
    testsTotal,
    testsPassed,
    testsFailed,
    testsSkipped,
    fields,
    requiredFieldsTotal: REQUIRED_FIELDS.length,
    requiredFieldsPassed,
    requiredFieldsFailed,
    requiredFieldsNotRun,
    missingRequiredFields,
    failedRequiredFields,
    overallResult,
    parseError: effectiveParseError,
  };
}

function main(): void {
  const [, , jsonPath, reportPath] = process.argv;
  if (!jsonPath || !reportPath) {
    console.error(
      "Usage: node scripts/convert-playwright-json-to-evidence.ts <json-path> <report-path>",
    );
    process.exit(1);
  }

  const gitCommit = execSync("git rev-parse HEAD", { cwd: process.cwd() + "/.." })
    .toString()
    .trim();
  const completedAtUtc = new Date().toISOString().replace(/\.\d+Z$/, "Z");
  const baseUrl = process.env.PLAYWRIGHT_BASE_URL ?? "http://localhost:3000";

  let report: PlaywrightJsonReport | null = null;
  let parseError: string | null = null;
  if (existsSync(jsonPath)) {
    try {
      report = JSON.parse(readFileSync(jsonPath, "utf8")) as PlaywrightJsonReport;
    } catch (err) {
      // Never leak raw JSON/file content into the evidence report -
      // only a short, generic diagnosis.
      parseError = `Playwright JSON report at ${jsonPath} could not be parsed: ${err instanceof Error ? err.name : "unknown error"}.`;
    }
  }

  const evidence = computeEvidence(report, parseError);

  const lines: string[] = [];
  lines.push("# MED-008 Playwright E2E evidence");
  lines.push("");
  lines.push("## Machine-readable summary");
  lines.push("");
  lines.push("```");
  lines.push(`evidence_type: playwright`);
  lines.push(`git_commit: ${gitCommit}`);
  lines.push(`base_url: ${baseUrl}`);
  lines.push(`browser: chromium`);
  lines.push(`tests_total: ${evidence.testsTotal}`);
  lines.push(`tests_passed: ${evidence.testsPassed}`);
  lines.push(`tests_failed: ${evidence.testsFailed}`);
  lines.push(`tests_skipped: ${evidence.testsSkipped}`);
  for (const field of REQUIRED_FIELDS) {
    lines.push(`${field}: ${evidence.fields[field]}`);
  }
  lines.push(`required_fields_total: ${evidence.requiredFieldsTotal}`);
  lines.push(`required_fields_passed: ${evidence.requiredFieldsPassed}`);
  lines.push(`required_fields_failed: ${evidence.requiredFieldsFailed}`);
  lines.push(`required_fields_not_run: ${evidence.requiredFieldsNotRun}`);
  lines.push(`missing_required_fields: ${evidence.missingRequiredFields.join(",")}`);
  lines.push(`failed_required_fields: ${evidence.failedRequiredFields.join(",")}`);
  if (evidence.parseError) {
    lines.push(`parse_error: ${evidence.parseError}`);
  }
  lines.push(`overall_result: ${evidence.overallResult}`);
  lines.push(`completed_at_utc: ${completedAtUtc}`);
  lines.push("```");
  lines.push("");
  lines.push(
    "Derived exclusively from Playwright's own JSON reporter output (never hand-parsed " +
      "terminal text). No traces, screenshots, or raw JSON are embedded above - only " +
      "per-field PASS/FAIL/NOT_RUN outcomes and aggregate counts. overall_result is PASS " +
      "only when every required field above is exactly PASS - a focused/partial Playwright " +
      "run (missing required scenarios) can never produce a passing report.",
  );

  const dir = dirname(reportPath);
  if (!existsSync(dir)) mkdirSync(dir, { recursive: true });
  const tempPath = `${reportPath}.tmp-${process.pid}`;
  writeFileSync(tempPath, lines.join("\n"), "utf8");
  renameSync(tempPath, reportPath);
  console.log(`Playwright evidence written to ${reportPath}`);

  if (evidence.overallResult !== "PASS") process.exit(1);
}

// Only runs when invoked directly (`node scripts/convert-playwright-json-to-evidence.ts`)
// - never when imported by a check script exercising the pure functions above.
if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  main();
}
