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

export function specOutcome(spec: PlaywrightSpec): "PASS" | "FAIL" | "SKIPPED" {
  const allResults = spec.tests.flatMap((t) => t.results);
  if (allResults.length === 0) return "SKIPPED";
  if (allResults.some((r) => r.status === "failed" || r.status === "timedOut")) return "FAIL";
  if (allResults.every((r) => r.status === "skipped")) return "SKIPPED";
  return "PASS";
}

export function findSpec(
  specs: PlaywrightSpec[],
  fileIncludes: string,
  titleIncludes: string,
): PlaywrightSpec | undefined {
  return specs.find((s) => s.file.includes(fileIncludes) && s.title.includes(titleIncludes));
}

export function findOutcome(specs: PlaywrightSpec[], fileIncludes: string, titleIncludes: string): string {
  const match = findSpec(specs, fileIncludes, titleIncludes);
  return match ? specOutcome(match) : "NOT_RUN";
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

  let overallResult = "FAIL";
  let testsTotal = 0;
  let testsPassed = 0;
  let testsFailed = 0;
  let testsSkipped = 0;
  const flows: Record<string, string> = {
    owner_flow: "NOT_RUN",
    manager_flow: "NOT_RUN",
    operator_flow: "NOT_RUN",
    content_editor_flow: "NOT_RUN",
    auditor_flow: "NOT_RUN",
    tenant_isolation: "NOT_RUN",
    csrf: "NOT_RUN",
    session_rejection: "NOT_RUN",
  };
  const baseUrl = process.env.PLAYWRIGHT_BASE_URL ?? "http://localhost:3000";
  let ownerLifecycleOutcomes: Record<string, string> = Object.fromEntries(
    OWNER_LIFECYCLE_STEP_FIELDS.map((f) => [f, "NOT_RUN"]),
  );

  if (existsSync(jsonPath)) {
    const report: PlaywrightJsonReport = JSON.parse(readFileSync(jsonPath, "utf8"));
    testsPassed = report.stats.expected;
    testsFailed = report.stats.unexpected;
    testsSkipped = report.stats.skipped;
    testsTotal = testsPassed + testsFailed + testsSkipped + report.stats.flaky;
    overallResult = testsFailed === 0 && testsTotal > 0 ? "PASS" : "FAIL";

    const specs = collectSpecs(report.suites);
    flows.owner_flow = findOutcome(specs, "owner-core-flow", "OWNER can log in");
    flows.manager_flow = findOutcome(specs, "role-restrictions", "MANAGER can perform");
    flows.operator_flow = findOutcome(specs, "role-restrictions", "OPERATOR cannot edit");
    flows.content_editor_flow = findOutcome(specs, "role-restrictions", "CONTENT_EDITOR has no patient PII access");
    flows.auditor_flow = findOutcome(specs, "role-restrictions", "AUDITOR cannot create a patient");
    const isolationSpecs = specs.filter((s) => s.file.includes("tenant-isolation"));
    flows.tenant_isolation =
      isolationSpecs.length > 0
        ? isolationSpecs.every((s) => specOutcome(s) === "PASS")
          ? "PASS"
          : "FAIL"
        : "NOT_RUN";
    flows.csrf = findOutcome(specs, "csrf-and-session", "CSRF token is rejected");
    flows.session_rejection = findOutcome(specs, "csrf-and-session", "unauthenticated request is rejected");

    const ownerLifecycleSpec = findSpec(
      specs,
      "owner-core-flow",
      "create, confirm, reschedule, and cancel",
    );
    ownerLifecycleOutcomes = ownerLifecycleStepOutcomes(ownerLifecycleSpec);
    // The whole-suite PASS is never true unless the owner lifecycle
    // ACTUALLY ran and every one of its steps passed - a suite where
    // every OTHER test passes but this spec is missing/incomplete must
    // never be reported as a clean PASS (the exact gap this repair
    // cycle exists to close).
    if (Object.values(ownerLifecycleOutcomes).some((v) => v !== "PASS")) {
      overallResult = "FAIL";
    }
  }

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
  lines.push(`tests_total: ${testsTotal}`);
  lines.push(`tests_passed: ${testsPassed}`);
  lines.push(`tests_failed: ${testsFailed}`);
  lines.push(`tests_skipped: ${testsSkipped}`);
  for (const [key, value] of Object.entries(flows)) {
    lines.push(`${key}: ${value}`);
  }
  for (const field of OWNER_LIFECYCLE_STEP_FIELDS) {
    lines.push(`${field}: ${ownerLifecycleOutcomes[field]}`);
  }
  lines.push(`overall_result: ${overallResult}`);
  lines.push(`completed_at_utc: ${completedAtUtc}`);
  lines.push("```");
  lines.push("");
  lines.push(
    "Derived exclusively from Playwright's own JSON reporter output (never hand-parsed " +
      "terminal text). No traces, screenshots, or raw JSON are embedded above - only " +
      "per-flow PASS/FAIL/NOT_RUN outcomes and aggregate counts.",
  );

  const dir = dirname(reportPath);
  if (!existsSync(dir)) mkdirSync(dir, { recursive: true });
  const tempPath = `${reportPath}.tmp-${process.pid}`;
  writeFileSync(tempPath, lines.join("\n"), "utf8");
  renameSync(tempPath, reportPath);
  console.log(`Playwright evidence written to ${reportPath}`);

  if (overallResult !== "PASS") process.exit(1);
}

// Only runs when invoked directly (`node scripts/convert-playwright-json-to-evidence.ts`)
// - never when imported by a check script exercising the pure functions above.
if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  main();
}
