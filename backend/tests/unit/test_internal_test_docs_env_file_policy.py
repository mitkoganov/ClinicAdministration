"""MED-008 repair cycle (Codex finding): README.md's own internal-test
Compose commands lacked --env-file .env.test-environment, recreating the
env-file defect an earlier repair cycle fixed everywhere else. Runs the
repository-wide docs scan
(scripts/check_internal_test_docs_env_file_policy.py) as part of the
normal backend test suite, so a regression is caught by `pytest`, not
only by a separately-invoked script."""

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SCANNER = REPO_ROOT / "scripts" / "check_internal_test_docs_env_file_policy.py"


def test_internal_test_docs_env_file_policy_scan_passes():
    result = subprocess.run(
        [sys.executable, str(SCANNER)],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    assert result.returncode == 0, (
        f"Internal-test docs env-file policy scan failed:\n{result.stdout}\n{result.stderr}"
    )
