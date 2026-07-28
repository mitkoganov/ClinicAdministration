"""Transport abstraction (see tasks/current/task.md "Transport
abstraction" / "Development transports"). Provider-specific exceptions
are caught and translated at THIS boundary - a `NotificationDispatchService`
calling a transport never handles a raw provider SDK exception type
directly. No real SMTP/SMS client, no network call of any kind, in any
environment this task configures by default."""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol

from app.models.notification_message import NotificationMessage


@dataclass(frozen=True)
class TransportResult:
    success: bool
    provider_message_id: str | None
    retryable: bool
    error_code: str | None
    # Only safe, non-PII fields - never the destination, never credentials,
    # never a raw provider response body.
    sanitized_metadata: dict[str, object] = field(default_factory=dict)


class NotificationTransport(Protocol):
    def send(
        self, message: NotificationMessage, *, destination_plaintext: str
    ) -> TransportResult: ...


class CaptureNotificationTransport:
    """Default development/test transport - records a
    `SentTestNotification`-style entry in an IN-MEMORY structure the
    worker/tests can assert against. Never writes to stdout/stderr, never
    a network call. Deterministic: every call succeeds unless the caller
    pre-registers a forced outcome for a specific message id (used by
    tests to exercise the retryable/permanent-failure paths without any
    real provider)."""

    def __init__(self) -> None:
        self.sent: list[dict[str, object]] = []
        self._forced_outcomes: dict[uuid.UUID, TransportResult] = {}

    def force_outcome(self, message_id: uuid.UUID, result: TransportResult) -> None:
        """Test-only hook - lets a concurrency/worker test deterministically
        exercise a retryable or permanent-failure path without any real
        provider."""
        self._forced_outcomes[message_id] = result

    def send(self, message: NotificationMessage, *, destination_plaintext: str) -> TransportResult:
        forced = self._forced_outcomes.get(message.id)
        if forced is not None:
            result = forced
        else:
            result = TransportResult(
                success=True,
                provider_message_id=f"capture-{uuid.uuid4()}",
                retryable=False,
                error_code=None,
                sanitized_metadata={"transport": "development_capture"},
            )
        # Deliberately never logs/records `destination_plaintext` or
        # `body_rendered` - only non-PII bookkeeping fields (message id,
        # channel, event type, timestamp, outcome).
        self.sent.append(
            {
                "message_id": message.id,
                "channel": message.channel.value,
                "event_type": message.event_type,
                "outcome": "success" if result.success else "failure",
                "captured_at": datetime.now(UTC),
            }
        )
        return result
