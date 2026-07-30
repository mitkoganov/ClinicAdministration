import { defineConfig } from "@playwright/test";
import { loadTestEnvFileIfPresent } from "./e2e/load-test-env-file";

// MED-008: runs against the ALREADY-RUNNING internal test compose stack
// (see docs/internal-testing.md) - never starts/mocks the backend
// itself, and never against a hypothetical production target (no
// `webServer` entry here is deliberate: this suite assumes the tester
// already ran `docker compose ... up`). Artifacts (traces/screenshots)
// are gitignored (see .gitignore) and only captured on failure/retry -
// never containing secrets: every seeded test account's password comes
// exclusively from the environment (see e2e/accounts.ts), never a
// documented/committed placeholder value.
//
// Loaded BEFORE defineConfig runs (MED-008 repair cycle, Codex tooling
// finding) so `.env.test-environment` - if the tester created one, per
// docs/internal-testing.md - fills in SEED_*_PASSWORD and friends before
// e2e/accounts.ts's own eager per-variable validation runs. A no-op if
// the file does not exist; never overwrites an already-exported shell
// variable.
loadTestEnvFileIfPresent();

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  retries: 0,
  // "json" always runs alongside "list" (MED-008 repair cycle, Codex
  // finding: results were only ever visible in terminal output, never
  // persisted) - a small, gitignored (test-results/) byproduct of every
  // run, converted into compact Markdown evidence by
  // scripts/convert-playwright-json-to-evidence.ts (see "e2e:evidence").
  reporter: [["list"], ["json", { outputFile: "test-results/playwright-results.json" }]],
  use: {
    // "localhost", never "127.0.0.1" (MED-008 repair cycle, Codex
    // finding): the backend is reached at NEXT_PUBLIC_API_BASE_URL,
    // itself "http://localhost:8000" (see .env.test-environment.example)
    // - a browser treats "localhost" and "127.0.0.1" as different SITES
    // for SameSite cookie purposes, so a session cookie set while
    // logging in against one is silently NOT sent on a subsequent
    // same-origin-looking request made from the other. Keep this in
    // lockstep with the backend's own CORS_ALLOWED_ORIGINS default (see
    // docker-compose.test-env.yml) - never a wildcard origin.
    baseURL: process.env.PLAYWRIGHT_BASE_URL ?? "http://localhost:3000",
    trace: "on-first-retry",
    screenshot: "only-on-failure",
  },
  projects: [
    {
      name: "chromium",
      use: { browserName: "chromium" },
    },
  ],
});
