#!/usr/bin/env python3
"""MED-008 repair cycle (Codex finding): README.md's own "Internal test
environment" section showed `docker compose` commands without
`--env-file .env.test-environment`, recreating the exact operator-facing
defect an earlier repair cycle fixed everywhere else. This is a focused,
repository-wide regression guard: every FENCED CODE BLOCK line in
README.md/docs/internal-testing.md/docs/internal-test-runbook.md that
invokes `docker compose` against BOTH `docker-compose.yml` and
`docker-compose.test-env.yml` (i.e. an internal-test-environment
command) must use the canonical `--env-file .env.test-environment
-f docker-compose.yml -f docker-compose.test-env.yml` prefix - never a
bare `.env`, never a command missing `--env-file` entirely.

Deliberately scoped to CODE BLOCK lines only (between ``` fences), never
prose - these docs legitimately mention `127.0.0.1` and bare `.env` in
explanatory sentences (e.g. describing the SameSite-cookie bug this
repair fixed), which must never be flagged.

Usage: `python scripts/check_internal_test_docs_env_file_policy.py`
Exit code is non-zero (and prints every offending file:line) if any
command violates the policy; zero (with a summary) otherwise.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

DOC_FILES = [
    REPO_ROOT / "README.md",
    REPO_ROOT / "docs" / "internal-testing.md",
    REPO_ROOT / "docs" / "internal-test-runbook.md",
]

CANONICAL_PREFIX = (
    "docker compose --env-file .env.test-environment "
    "-f docker-compose.yml -f docker-compose.test-env.yml"
)


def _iter_code_block_lines(text: str):
    in_block = False
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_block = not in_block
            continue
        if in_block:
            yield lineno, line


def check_file(path: Path) -> list[str]:
    findings: list[str] = []
    text = path.read_text(encoding="utf-8")
    rel = path.relative_to(REPO_ROOT)
    for lineno, line in _iter_code_block_lines(text):
        is_internal_test_command = (
            "docker compose" in line
            and "docker-compose.test-env.yml" in line
            and "docker-compose.yml" in line
        )
        if not is_internal_test_command:
            continue
        if "--env-file" not in line:
            findings.append(
                f"{rel}:{lineno}: internal-test docker compose command is "
                "missing --env-file .env.test-environment"
            )
        elif not line.strip().startswith(CANONICAL_PREFIX):
            findings.append(
                f"{rel}:{lineno}: internal-test docker compose command does not "
                f"start with the canonical prefix ({CANONICAL_PREFIX!r})"
            )
        if "127.0.0.1:3000" in line:
            findings.append(
                f"{rel}:{lineno}: internal-test command references "
                "127.0.0.1:3000 - the canonical frontend hostname is localhost"
            )
    return findings


def main() -> int:
    findings: list[str] = []
    for path in DOC_FILES:
        if not path.exists():
            continue
        findings.extend(check_file(path))

    if findings:
        print("Internal-test docs env-file policy scan FAILED:")
        for finding in findings:
            print(f"  - {finding}")
        return 1

    print("Internal-test docs env-file policy scan PASSED - every documented command is canonical.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
