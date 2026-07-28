import { defineConfig } from "@playwright/test";

// MED-008: runs against the ALREADY-RUNNING internal test compose stack
// (see docs/internal-testing.md) - never starts/mocks the backend
// itself, and never against a hypothetical production target (no
// `webServer` entry here is deliberate: this suite assumes the tester
// already ran `docker compose ... up`). Artifacts (traces/screenshots)
// are gitignored (see .gitignore) and only captured on failure/retry -
// never containing secrets, since the seeded test accounts are
// synthetic and their passwords are documented placeholders.
export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  retries: 0,
  reporter: [["list"]],
  use: {
    baseURL: process.env.PLAYWRIGHT_BASE_URL ?? "http://127.0.0.1:3000",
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
