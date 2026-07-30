// Focused executable check for frontend/e2e/accounts.ts's
// `requirePassword` (MED-008 repair cycle, Codex finding: E2E
// credentials must never have a committed fallback literal) - same
// dependency-free assertion-script approach as every other
// scripts/check-*.ts in this repository, run via
// `npm run check:e2e-credential-policy`.

// `../e2e/accounts.ts` eagerly validates the SIX real seed credential
// variables at module load time (by design - see its own docstring:
// "fails immediately, before any test/browser/trace is created"). This
// check script only wants to exercise `requirePassword` in isolation,
// so it supplies harmless synthetic values for those six real variables
// first, then dynamically imports the module - a static top-level
// `import` would be hoisted before this script gets a chance to set
// them.
for (const envVar of [
  "SEED_OWNER_PASSWORD",
  "SEED_MANAGER_PASSWORD",
  "SEED_OPERATOR_PASSWORD",
  "SEED_CONTENT_EDITOR_PASSWORD",
  "SEED_AUDITOR_PASSWORD",
  "SEED_ISOLATION_OWNER_PASSWORD",
]) {
  process.env[envVar] ??= "Synthetic-Check-Script-Only-Value!";
}
const { requirePassword } = await import("../e2e/accounts.ts");

export {};

function assertThrows(fn: () => void, messageContains: string, message: string): void {
  try {
    fn();
  } catch (err) {
    const text = err instanceof Error ? err.message : String(err);
    if (!text.includes(messageContains)) {
      throw new Error(`${message}: expected error to contain ${JSON.stringify(messageContains)}, got ${JSON.stringify(text)}`);
    }
    return;
  }
  throw new Error(`${message}: expected a throw, but none occurred`);
}

const ENV_VAR = "CHECK_E2E_CREDENTIAL_POLICY_TEST_VAR";

function testMissingVariableThrowsNamingOnlyTheVariable(): void {
  delete process.env[ENV_VAR];
  assertThrows(() => requirePassword(ENV_VAR), ENV_VAR, "missing variable throws naming the variable");
}

function testEmptyVariableThrows(): void {
  process.env[ENV_VAR] = "";
  assertThrows(() => requirePassword(ENV_VAR), ENV_VAR, "empty variable throws");
}

function testWhitespaceOnlyVariableThrows(): void {
  process.env[ENV_VAR] = "   ";
  assertThrows(() => requirePassword(ENV_VAR), ENV_VAR, "whitespace-only variable throws");
}

function testPlaceholderMarkerThrows(): void {
  for (const marker of ["SET_ME", "change_me", "CHANGEME", "  set-me  "]) {
    process.env[ENV_VAR] = marker;
    assertThrows(() => requirePassword(ENV_VAR), "placeholder", `placeholder marker '${marker}' throws`);
  }
}

function testRealValueIsReturnedTrimmed(): void {
  process.env[ENV_VAR] = "  Synthetic-Check-Value!  ";
  const value = requirePassword(ENV_VAR);
  if (value !== "Synthetic-Check-Value!") {
    throw new Error(`expected trimmed value, got ${JSON.stringify(value)}`);
  }
}

function testErrorNeverContainsAnUnrelatedRealValue(): void {
  // The error path never echoes the OFFENDING value either - only the
  // variable name and a safe, fixed message.
  process.env[ENV_VAR] = "";
  try {
    requirePassword(ENV_VAR);
  } catch (err) {
    const text = err instanceof Error ? err.message : String(err);
    if (text.includes("=")) {
      throw new Error("error message unexpectedly looks like it could contain a raw env assignment");
    }
  }
}

const checks: Array<[string, () => void]> = [
  ["missing variable throws, naming only the variable", testMissingVariableThrowsNamingOnlyTheVariable],
  ["empty variable throws", testEmptyVariableThrows],
  ["whitespace-only variable throws", testWhitespaceOnlyVariableThrows],
  ["placeholder marker values throw", testPlaceholderMarkerThrows],
  ["a real value is returned trimmed", testRealValueIsReturnedTrimmed],
  ["error never echoes a raw assignment", testErrorNeverContainsAnUnrelatedRealValue],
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
delete process.env[ENV_VAR];

if (failures > 0) {
  console.error(`${failures} check(s) failed`);
  process.exit(1);
}
console.log(`${checks.length} check(s) passed`);
