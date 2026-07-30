#!/usr/bin/env python3
"""MED-008 repair cycle (Codex finding): a repository-wide static scan
proving no committed runtime password fallback literal exists in any of
the internal-test-environment paths that previously had one.

Deliberately NOT a naive "block the word password everywhere" scan -
each pattern below targets the SPECIFIC dangerous shape (a
password-like environment variable read alongside a literal fallback
value, or a documented literal password value), never a bare substring
match on the word "password" itself. Isolated password-policy/hashing
unit tests (which legitimately use synthetic literal strings to exercise
`app.core.passwords`) are outside this scan's scope entirely - it only
scans the internal-test-environment paths listed below, never
`backend/tests/`.

Usage: `python scripts/check_no_committed_test_credentials.py`
Exit code is non-zero (and prints every offending file:line) if any
pattern matches; zero (with a summary) otherwise.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

SCAN_PATHS = [
    REPO_ROOT / "backend" / "app",
    REPO_ROOT / "frontend" / "e2e",
    REPO_ROOT / "frontend" / "playwright.config.ts",
    REPO_ROOT / ".ai-workflow" / "scripts" / "run-smoke-test.ps1",
    REPO_ROOT / "docker-compose.yml",
    REPO_ROOT / "docker-compose.test-env.yml",
    REPO_ROOT / "docker-compose.override.yml",
    REPO_ROOT / "docs" / "internal-testing.md",
    REPO_ROOT / "docs" / "internal-test-runbook.md",
    REPO_ROOT / ".env.test-environment.example",
]

# Explicitly allowed non-working placeholder tokens - a template file
# showing one of these is fine; anything else that LOOKS like a real
# password is not.
_ALLOWED_PLACEHOLDERS = {
    "set_me",
    "set-me",
    "change_me",
    "change-me",
    "changeme",
    "todo",
    "replace_me",
    "replace-me",
    "<set-locally>",
}

# Python: os.environ.get("...PASSWORD...", "literal") / os.getenv(same).
_PY_FALLBACK = re.compile(
    r"os\.(?:environ\.get|getenv)\(\s*[\"']([A-Za-z0-9_]*PASSWORD[A-Za-z0-9_]*)[\"']\s*,\s*[\"']([^\"']+)[\"']"
)

# PowerShell: a `*Password*` parameter/variable default assigned a
# quoted literal with no `$` (i.e. not a reference to $env:/another
# variable).
_PS_FALLBACK = re.compile(
    r"(?i)\$?\w*password\w*\s*=\s*\$?\(?\s*if[^\"]*\"([^\"$]+)\"[^)]*\)?\s*(else)?\s*\{?\s*\"([^\"$]+)\""
)
_PS_SIMPLE_DEFAULT = re.compile(r'(?i)\bpassword\b[^=\n]*=\s*"([^"$]+)"')

# JS/TS: process.env.X_PASSWORD ?? "literal" / || "literal".
_JS_FALLBACK = re.compile(
    r"process\.env\.([A-Za-z0-9_]*PASSWORD[A-Za-z0-9_]*)\s*(?:\?\?|\|\|)\s*[\"']([^\"']+)[\"']"
)

# Compose/.env: PASSWORD=<value> where <value> is not an interpolation
# (${...}) and not an allowed placeholder.
_ENV_FILE_ASSIGNMENT = re.compile(r"^([A-Za-z0-9_]*PASSWORD[A-Za-z0-9_]*)\s*[:=]\s*(.+)$")

# Documentation: a backtick-quoted value that looks like a real password
# (mixed case, contains a digit or symbol) rather than an ALL-CAPS
# environment-variable name or an allowed placeholder.
_DOC_BACKTICK_VALUE = re.compile(r"`([A-Za-z0-9!_-]{10,})`")


def _looks_like_a_real_password(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in _ALLOWED_PLACEHOLDERS:
        return False
    # A value CONTAINING a placeholder marker (e.g. this repository's own
    # established "change-me-local-only" convention for the disposable
    # local Postgres password - see .env.example) is also allowed, not
    # only an exact match.
    if any(marker in normalized for marker in _ALLOWED_PLACEHOLDERS):
        return False
    if value.isupper():  # an environment-variable-name-shaped token
        return False
    if value.startswith("-"):
        # A CLI flag (`--env-file`, `-ConfirmReset`, ...) - this
        # repository's own docs legitimately backtick-quote plenty of
        # these, and a real password is never spelled starting with a
        # dash by convention (MED-008 repair cycle: false-positive found
        # on `` `--env-file` `` in docs/internal-test-runbook.md).
        return False
    has_lower = any(c.islower() for c in value)
    has_digit_or_symbol = any(c.isdigit() or not c.isalnum() for c in value)
    return has_lower and has_digit_or_symbol


def _iter_files(path: Path):
    if path.is_file():
        yield path
    elif path.is_dir():
        yield from (p for p in path.rglob("*") if p.is_file())


def scan() -> list[str]:
    findings: list[str] = []
    for base in SCAN_PATHS:
        if not base.exists():
            continue
        for file_path in _iter_files(base):
            if file_path.suffix not in {
                ".py",
                ".ps1",
                ".ts",
                ".tsx",
                ".yml",
                ".yaml",
                ".md",
                "",
            }:
                if file_path.name != ".env.test-environment.example":
                    continue
            try:
                text = file_path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            rel = file_path.relative_to(REPO_ROOT)

            for lineno, line in enumerate(text.splitlines(), start=1):
                for match in _PY_FALLBACK.finditer(line):
                    value = match.group(2)
                    if value.strip().lower() not in _ALLOWED_PLACEHOLDERS and value != "":
                        findings.append(
                            f"{rel}:{lineno}: committed Python fallback for {match.group(1)}"
                        )
                for match in _JS_FALLBACK.finditer(line):
                    value = match.group(2)
                    if value.strip().lower() not in _ALLOWED_PLACEHOLDERS and value != "":
                        findings.append(
                            f"{rel}:{lineno}: committed JS/TS fallback for {match.group(1)}"
                        )
                if file_path.suffix == ".ps1" and re.search(r"(?i)password", line):
                    for pattern in (_PS_FALLBACK, _PS_SIMPLE_DEFAULT):
                        for match in pattern.finditer(line):
                            value = match.groups()[-1]
                            if value.strip().lower() not in _ALLOWED_PLACEHOLDERS:
                                findings.append(
                                    f"{rel}:{lineno}: committed PowerShell password default"
                                )
                if file_path.suffix in {
                    ".yml",
                    ".yaml",
                    "",
                } or file_path.name.startswith(".env"):
                    stripped = line.strip()
                    env_match = _ENV_FILE_ASSIGNMENT.match(stripped.lstrip("#- ").strip())
                    if env_match:
                        value = env_match.group(2).strip().strip('"')
                        if (
                            value
                            and not value.startswith("${")
                            and _looks_like_a_real_password(value)
                        ):
                            findings.append(f"{rel}:{lineno}: committed env-file password value")
                if file_path.suffix == ".md":
                    if re.search(r"(?i)password", line):
                        for match in _DOC_BACKTICK_VALUE.finditer(line):
                            if _looks_like_a_real_password(match.group(1)):
                                findings.append(
                                    f"{rel}:{lineno}: documentation shows a "
                                    "working-looking password value"
                                )
    return findings


def main() -> int:
    findings = scan()
    if findings:
        print("Committed test-credential scan FAILED:")
        for finding in findings:
            print(f"  - {finding}")
        return 1
    print("Committed test-credential scan PASSED - no fallback literals found.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
