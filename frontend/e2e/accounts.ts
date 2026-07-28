// MED-008: seeded synthetic test-account credentials. Every password is
// read EXCLUSIVELY from the environment - there is deliberately no
// committed fallback literal of any kind (Codex repair finding, MED-008
// repair cycle: a committed "safe synthetic default" is still a
// committed credential). Set the same variables `python -m app.seed`
// itself requires before running this suite - see
// docs/internal-testing.md.

const PLACEHOLDER_MARKERS = new Set([
  "set_me",
  "set-me",
  "change_me",
  "change-me",
  "changeme",
  "todo",
  "replace_me",
  "replace-me",
]);

/** Reads a required password from `process.env` - throws a deterministic,
 * safe error (naming only the variable, never a value) if it is missing,
 * empty/whitespace-only, or an obvious placeholder marker. Called at
 * module load time so a misconfigured environment fails immediately,
 * before any test/browser/trace is created. */
export function requirePassword(envVar: string): string {
  const raw = process.env[envVar];
  if (!raw || !raw.trim()) {
    throw new Error(
      `${envVar} is not set. Set it to the seeded account's password before running the E2E suite (see docs/internal-testing.md).`,
    );
  }
  const value = raw.trim();
  if (PLACEHOLDER_MARKERS.has(value.toLowerCase())) {
    throw new Error(`${envVar} is still set to a placeholder value - set a real synthetic password.`);
  }
  return value;
}

// "localhost", never "127.0.0.1" - must match playwright.config.ts's
// baseURL hostname exactly (see its own comment for why: a browser
// treats them as different SITES for SameSite cookie purposes).
export const BACKEND_URL = process.env.PLAYWRIGHT_BACKEND_URL ?? "http://localhost:8000";

export const ACCOUNTS = {
  owner: {
    email: "owner@internal-test.example.test",
    password: requirePassword("SEED_OWNER_PASSWORD"),
  },
  manager: {
    email: "manager@internal-test.example.test",
    password: requirePassword("SEED_MANAGER_PASSWORD"),
  },
  operator: {
    email: "operator@internal-test.example.test",
    password: requirePassword("SEED_OPERATOR_PASSWORD"),
  },
  contentEditor: {
    email: "content-editor@internal-test.example.test",
    password: requirePassword("SEED_CONTENT_EDITOR_PASSWORD"),
  },
  auditor: {
    email: "auditor@internal-test.example.test",
    password: requirePassword("SEED_AUDITOR_PASSWORD"),
  },
  isolationOwner: {
    email: "isolation-owner@internal-test.example.test",
    password: requirePassword("SEED_ISOLATION_OWNER_PASSWORD"),
  },
} as const;
