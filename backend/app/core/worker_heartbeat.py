"""MED-008: a lightweight, no-schema-change worker liveness signal - a
single timestamp file the worker touches once per claim cycle (whether
or not it claimed any rows), and a Docker `HEALTHCHECK` reads back (see
`app.worker_health`). Deliberately NOT a persisted database row: a
structured-log/file heartbeat is sufficient to prove "the process is
alive, its loop is executing, and it can reach the filesystem" without a
new Alembic migration (see tasks/current/task.md "Migration policy" -
a persisted heartbeat table is explicit follow-up scope, only if this
proves insufficient). No secrets or PII are ever written here - only a
bare timestamp."""

import os
import time
from pathlib import Path

DEFAULT_HEARTBEAT_PATH = "/tmp/notification-worker-heartbeat"
# Generous relative to the worker's own default 1-second poll interval -
# a missed heartbeat this stale means the loop has genuinely stalled, not
# merely that it is between two ordinary poll cycles.
DEFAULT_MAX_AGE_SECONDS = 30.0


def heartbeat_path() -> Path:
    return Path(os.environ.get("WORKER_HEARTBEAT_PATH", DEFAULT_HEARTBEAT_PATH))


def write_heartbeat(path: Path | None = None) -> None:
    """Called once per claim cycle by the worker's own main loop. Writes
    only a bare Unix timestamp - never a secret, never PII."""
    target = path or heartbeat_path()
    target.write_text(str(time.time()))


def heartbeat_age_seconds(path: Path | None = None) -> float | None:
    """Returns how many seconds old the heartbeat file's own recorded
    timestamp is, or `None` if the file is missing/unreadable (a worker
    that has never completed a single cycle yet, or has crashed before
    ever writing one)."""
    target = path or heartbeat_path()
    try:
        recorded = float(target.read_text().strip())
    except (OSError, ValueError):
        return None
    return time.time() - recorded


def is_heartbeat_fresh(
    path: Path | None = None, max_age_seconds: float = DEFAULT_MAX_AGE_SECONDS
) -> bool:
    age = heartbeat_age_seconds(path)
    return age is not None and age <= max_age_seconds
