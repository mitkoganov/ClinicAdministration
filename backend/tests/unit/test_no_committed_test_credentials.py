"""MED-008 repair cycle (Codex finding): runs the repository-wide static
credential scan (scripts/check_no_committed_test_credentials.py) as part
of the normal backend test suite, so a regression is caught by
`pytest`, not only by a separately-invoked script."""

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SCANNER = REPO_ROOT / "scripts" / "check_no_committed_test_credentials.py"


def test_no_committed_test_credentials_scan_passes():
    result = subprocess.run(
        [sys.executable, str(SCANNER)],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    assert result.returncode == 0, (
        f"Committed test-credential scan failed:\n{result.stdout}\n{result.stderr}"
    )
