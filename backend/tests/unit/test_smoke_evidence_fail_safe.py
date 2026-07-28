"""MED-008 repair cycle (Codex finding): run-smoke-test.ps1 promised to
write an evidence report on both PASS and FAIL, but an early preflight
failure (e.g. missing SEED_OWNER_PASSWORD) used to `exit` before the
report-writing block ever ran - the exact failure most relevant to
review/diagnostics produced no persisted evidence at all. These tests
invoke the REAL script (never a mock of PowerShell) with a deliberately
broken environment and assert a FAIL report is always written."""

import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SMOKE_SCRIPT = REPO_ROOT / ".ai-workflow" / "scripts" / "run-smoke-test.ps1"

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="pwsh/Windows-only tooling script")


def _parse_summary_block(content: str) -> dict[str, str]:
    match = re.search(r"```[^\n]*\n(?P<body>.*?)\n```", content, re.DOTALL)
    assert match is not None, "no '## Machine-readable summary' fenced block found"
    fields: dict[str, str] = {}
    for line in match.group("body").splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        fields[key.strip()] = value.strip()
    return fields


def _run_smoke_script(
    report_path: Path, *, env_overrides: dict[str, str | None]
) -> subprocess.CompletedProcess:
    import os

    env = os.environ.copy()
    for key, value in env_overrides.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return subprocess.run(
        [
            "pwsh",
            "-NoProfile",
            "-File",
            str(SMOKE_SCRIPT),
            "-EnvFile",
            str(REPO_ROOT / ".env.test-environment.nonexistent-for-test"),
            "-ReportPath",
            str(report_path.relative_to(REPO_ROOT)),
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_missing_owner_password_writes_fail_report(tmp_path):
    report_path = (
        REPO_ROOT
        / "reports"
        / "feature-med-008-internal-test-environment-e2e-stabilization"
        / (f"_pytest_smoke_fail_test_{tmp_path.name}.md")
    )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.unlink(missing_ok=True)
    try:
        result = _run_smoke_script(report_path, env_overrides={"SEED_OWNER_PASSWORD": None})

        assert result.returncode != 0, (
            "missing SEED_OWNER_PASSWORD must produce a non-zero exit code"
        )
        assert report_path.exists(), "a FAIL report must still be written on preflight failure"

        content = report_path.read_text(encoding="utf-8")
        fields = _parse_summary_block(content)

        assert fields["overall_result"] == "FAIL"
        assert fields["phase"] == "preflight"
        assert fields["steps_total"] == "0", "no HTTP call may happen before the preflight check"
        assert (
            "SEED_OWNER_PASSWORD" in fields["failed_step"]
            or "seed_owner_password" in fields["safe_error_code"]
        )

        # Never the value, never the raw exception message, never env-file
        # contents, never a stack trace.
        assert "password" not in content.lower() or "seed_owner_password" in content.lower()
        assert "$env:" not in content
        assert "Exception" not in content

        # completed_at_utc must be a real, parseable UTC timestamp.
        datetime.strptime(fields["completed_at_utc"], "%Y-%m-%dT%H:%M:%SZ")

        # git_commit must be the actual current HEAD, not a placeholder.
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()
        assert fields["git_commit"] == head
    finally:
        report_path.unlink(missing_ok=True)


def test_missing_owner_password_replaces_a_stale_pass_report(tmp_path):
    report_path = (
        REPO_ROOT
        / "reports"
        / "feature-med-008-internal-test-environment-e2e-stabilization"
        / (f"_pytest_smoke_stale_test_{tmp_path.name}.md")
    )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        report_path.write_text(
            "# stale\n\n## Machine-readable summary\n\n```\noverall_result: PASS\n```\n",
            encoding="utf-8",
        )
        _run_smoke_script(report_path, env_overrides={"SEED_OWNER_PASSWORD": None})

        content = report_path.read_text(encoding="utf-8")
        fields = _parse_summary_block(content)
        assert fields["overall_result"] == "FAIL", (
            "a fresh FAIL run must replace a stale PASS report, never leave it in place"
        )
    finally:
        report_path.unlink(missing_ok=True)
