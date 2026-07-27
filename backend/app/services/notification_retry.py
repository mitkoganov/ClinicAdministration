"""Pure retry-backoff math - framework-free, independently unit-testable
(see tasks/current/task.md "Retry policy")."""

import random
from datetime import UTC, datetime, timedelta

from app.models.notification_outbox import MAX_RETRY_BACKOFF_SECONDS

# A small, nice-to-have jitter fraction - NOT a correctness requirement
# (documented explicitly in task.md). Kept as a module constant so tests
# can assert the exact bound.
JITTER_FRACTION = 0.1


def compute_backoff_seconds(base_seconds: int, attempt_count: int, *, jitter: bool = True) -> int:
    """`base_seconds * (2 ** (attempt_count - 1))`, capped at
    `MAX_RETRY_BACKOFF_SECONDS`, with an optional +/-`JITTER_FRACTION`
    randomization to avoid thundering-herd retries across many
    simultaneously-failing messages."""
    if attempt_count < 1:
        raise ValueError("attempt_count must be >= 1.")
    raw = base_seconds * (2 ** (attempt_count - 1))
    capped: int = min(raw, MAX_RETRY_BACKOFF_SECONDS)
    if not jitter:
        return capped
    spread = capped * JITTER_FRACTION
    jittered = capped + random.uniform(-spread, spread)
    return int(max(1, int(jittered)))


def compute_next_available_at(
    base_seconds: int, attempt_count: int, *, jitter: bool = True
) -> datetime:
    return datetime.now(UTC) + timedelta(
        seconds=compute_backoff_seconds(base_seconds, attempt_count, jitter=jitter)
    )


def is_retry_exhausted(attempt_count: int, max_attempts: int) -> bool:
    return attempt_count >= max_attempts
