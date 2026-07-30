// Focused executable check for app/lib/internal-test-environment.ts
// (MED-008) - same dependency-free assertion-script approach as every
// other scripts/check-*.ts in this repository (no frontend test
// framework exists), run via
// `npm run check:internal-test-environment-policy`.

import {
  INTERNAL_TEST_ENVIRONMENT_NAME,
  isInternalTestEnvironment,
} from "../app/lib/internal-test-environment.ts";

function assertEqual(actual: unknown, expected: unknown, message: string): void {
  if (actual !== expected) {
    throw new Error(`${message}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
  }
}

function testInternalTestEnvironmentNameIsTest(): void {
  // The banner/warning must key off exactly "test" - never inferred
  // from NODE_ENV, since the frontend's PRODUCTION build is used ON
  // PURPOSE in the internal test environment.
  assertEqual(INTERNAL_TEST_ENVIRONMENT_NAME, "test", "the configured environment name is 'test'");
}

function testUndefinedEnvironmentIsNeverInternalTest(): void {
  // A hypothetical real deployment target never sets
  // NEXT_PUBLIC_ENVIRONMENT_NAME - the banner/warning must stay hidden.
  assertEqual(
    isInternalTestEnvironment(undefined),
    false,
    "undefined environment name -> never internal test",
  );
}

function testEmptyStringIsNeverInternalTest(): void {
  assertEqual(isInternalTestEnvironment(""), false, "empty environment name -> never internal test");
}

function testProductionIsNeverInternalTest(): void {
  assertEqual(
    isInternalTestEnvironment("production"),
    false,
    "'production' -> never internal test",
  );
}

function testDevelopmentIsNeverInternalTest(): void {
  // Local development must not show the banner either - it is scoped
  // strictly to the internal test environment's own value.
  assertEqual(
    isInternalTestEnvironment("development"),
    false,
    "'development' -> never internal test",
  );
}

function testTestEnvironmentNameIsInternalTest(): void {
  assertEqual(isInternalTestEnvironment("test"), true, "'test' -> internal test environment");
}

function testCaseSensitive(): void {
  // No permissive/case-insensitive matching - an exact, deliberate
  // signal only.
  assertEqual(isInternalTestEnvironment("TEST"), false, "'TEST' (wrong case) -> never internal test");
}

const checks: Array<() => void> = [
  testInternalTestEnvironmentNameIsTest,
  testUndefinedEnvironmentIsNeverInternalTest,
  testEmptyStringIsNeverInternalTest,
  testProductionIsNeverInternalTest,
  testDevelopmentIsNeverInternalTest,
  testTestEnvironmentNameIsInternalTest,
  testCaseSensitive,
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
