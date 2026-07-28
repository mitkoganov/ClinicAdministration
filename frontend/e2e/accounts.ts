// MED-008: seeded synthetic test-account credentials, mirroring
// backend/app/seed.py's own defaults exactly. Every password here is a
// documented, safe, synthetic placeholder for the internal test
// environment only - never a real secret, never used outside it.
// Override via the same env vars app.seed itself reads, if a tester
// rotated them.

export const BACKEND_URL = process.env.PLAYWRIGHT_BACKEND_URL ?? "http://127.0.0.1:8000";

export const ACCOUNTS = {
  owner: {
    email: "owner@internal-test.example.test",
    password: process.env.SEED_OWNER_PASSWORD ?? "InternalTest-Owner-2026!",
  },
  manager: {
    email: "manager@internal-test.example.test",
    password: process.env.SEED_MANAGER_PASSWORD ?? "InternalTest-Manager-2026!",
  },
  operator: {
    email: "operator@internal-test.example.test",
    password: process.env.SEED_OPERATOR_PASSWORD ?? "InternalTest-Operator-2026!",
  },
  contentEditor: {
    email: "content-editor@internal-test.example.test",
    password: process.env.SEED_CONTENT_EDITOR_PASSWORD ?? "InternalTest-ContentEditor-2026!",
  },
  auditor: {
    email: "auditor@internal-test.example.test",
    password: process.env.SEED_AUDITOR_PASSWORD ?? "InternalTest-Auditor-2026!",
  },
  isolationOwner: {
    email: "isolation-owner@internal-test.example.test",
    password: process.env.SEED_ISOLATION_OWNER_PASSWORD ?? "InternalTest-IsolationOwner-2026!",
  },
} as const;
