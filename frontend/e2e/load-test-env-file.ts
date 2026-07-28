// MED-008 repair cycle (Codex tooling finding): docs told operators to
// copy `.env.test-environment.example` to `.env.test-environment`, but
// nothing ever actually read that file for the Playwright process - it
// only reads real environment variables via `process.env`. This loader
// fills in whatever is missing from the file, called once from
// playwright.config.ts before any test file (and therefore before
// e2e/accounts.ts's own eager `requirePassword` validation) runs.
//
// Deliberately minimal and safe:
//   - no `eval`, no shelling out, no interpreting the file as code;
//   - never logs a value - only a count, if the caller chooses to log
//     anything at all;
//   - never overwrites a variable already present in `process.env` - an
//     already-exported shell value always wins over the file, so a
//     shell-export-only workflow keeps working exactly as before;
//   - a missing file is a silent no-op (the existing per-variable
//     `requirePassword` checks in e2e/accounts.ts are what enforce safe
//     failure if something required truly ends up unset).

import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";

// Deliberately NOT `import.meta.url`/`__dirname` - this file is loaded
// both as CommonJS (Playwright transpiles playwright.config.ts that way)
// and as native ESM (the `check:*` script that imports it directly), and
// `import.meta` is a syntax error when parsed as CommonJS. Every real
// invocation (documented as `cd frontend` first - see docs/internal-
// testing.md) runs with the CURRENT WORKING DIRECTORY at `frontend/`, so
// resolving the repository root from `process.cwd()` is equivalent and
// works in both module systems.

function parseDotEnv(content: string): Map<string, string> {
  const parsed = new Map<string, string>();
  const lines = content.split(/\r?\n/);
  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (line.length === 0 || line.startsWith("#")) {
      continue;
    }
    const eqIndex = line.indexOf("=");
    if (eqIndex < 1) {
      continue;
    }
    const key = line.slice(0, eqIndex).trim();
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(key)) {
      continue;
    }
    let value = line.slice(eqIndex + 1).trim();
    if (
      value.length >= 2 &&
      ((value.startsWith('"') && value.endsWith('"')) ||
        (value.startsWith("'") && value.endsWith("'")))
    ) {
      value = value.slice(1, -1);
    }
    // Deterministic duplicate-key policy: last occurrence in the file
    // wins - a plain Map assignment already does this.
    parsed.set(key, value);
  }
  return parsed;
}

/** Loads `.env.test-environment` from the repository root (if present)
 * into `process.env`, filling in only variables not already set. Returns
 * the number of variables actually loaded (never their values). */
export function loadTestEnvFileIfPresent(path?: string): number {
  const resolvedPath = path ?? join(process.cwd(), "..", ".env.test-environment");
  if (!existsSync(resolvedPath)) {
    return 0;
  }
  const parsed = parseDotEnv(readFileSync(resolvedPath, "utf8"));
  let loadedCount = 0;
  for (const [key, value] of parsed) {
    if (process.env[key] !== undefined) {
      continue;
    }
    process.env[key] = value;
    loadedCount += 1;
  }
  return loadedCount;
}
