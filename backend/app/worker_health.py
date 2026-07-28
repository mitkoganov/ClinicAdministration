"""MED-008: `python -m app.worker_health` - the notification worker's
Docker `HEALTHCHECK` command. Exits 0 if the worker's heartbeat file
(see app.core.worker_heartbeat) is fresh, 1 otherwise. Prints only a
bare, safe status line - never a secret, never PII, never a stack
trace."""

import sys

from app.core.worker_heartbeat import heartbeat_age_seconds, is_heartbeat_fresh


def main() -> int:
    age = heartbeat_age_seconds()
    if age is None:
        print("worker heartbeat: missing")
        return 1
    if not is_heartbeat_fresh():
        print(f"worker heartbeat: stale ({age:.1f}s old)")
        return 1
    print(f"worker heartbeat: ok ({age:.1f}s old)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
