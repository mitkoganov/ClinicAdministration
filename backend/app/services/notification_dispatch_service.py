"""The worker's core loop body: claim -> re-check eligibility -> render
(already rendered at enqueue time; this stage never re-renders) ->
decrypt -> send via transport -> record attempt -> update message/outbox
state -> schedule retry or terminal. See tasks/current/task.md "Worker
foundation" / "Due-time races" / "Retry policy" / "Crash safety"."""

import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.core.audit import AuditEvent, AuditOutcome, emit_audit_event
from app.core.config import Settings, resolve_notification_destination_keys
from app.core.errors import NotificationDestinationUnavailableError
from app.core.identifier_encryption import IdentifierDecryptionError, decrypt_identifier
from app.models.appointment import Appointment, AppointmentStatus
from app.models.notification_delivery_attempt import DeliveryOutcome, NotificationDeliveryAttempt
from app.models.notification_message import MessageStatus, NotificationMessage
from app.models.notification_outbox import NotificationOutbox
from app.repositories.appointment import AppointmentRepository
from app.repositories.notification_delivery_attempt import NotificationDeliveryAttemptRepository
from app.repositories.notification_message import NotificationMessageRepository
from app.repositories.notification_outbox import NotificationOutboxRepository
from app.services.notification_retry import compute_next_available_at, is_retry_exhausted
from app.services.notification_settings_service import NotificationSettingsService
from app.services.notification_transport import NotificationTransport

logger = logging.getLogger("notifications")

# Reminders become moot once the appointment is no longer in one of
# these statuses - see "Due-time races".
_REMINDER_ELIGIBLE_STATUSES = frozenset({AppointmentStatus.SCHEDULED, AppointmentStatus.CONFIRMED})


def _aad(tenant_id: uuid.UUID, channel: object) -> bytes:
    channel_value = getattr(channel, "value", channel)
    return f"notification-destination|{tenant_id}|{channel_value}".encode()


def _parse_reminder_start_snapshot(payload: dict[str, object]) -> datetime | None:
    """Parses and validates the `appointment_starts_at` reminder dispatch
    snapshot - a strict, never-permissive parse for the fail-closed
    compatibility policy below. Returns a genuine timezone-aware UTC
    `datetime` only when the snapshot is unambiguously valid. Every other
    case - the key missing entirely, `None`, a non-string value (number/
    dict/list), an empty/whitespace-only string, an unparseable string,
    or a NAIVE ISO datetime with no UTC offset at all - returns `None`.
    This never raises the underlying `ValueError`/`TypeError` to the
    caller, and never logs the raw payload value (it could, in a future
    channel, end up carrying more than the allowlisted reference fields
    - treat it as untrusted input on principle)."""
    raw = payload.get("appointment_starts_at")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def _reminder_is_stale(appointment: Appointment, payload: dict[str, object]) -> bool:
    """Compares the appointment's CURRENT `starts_at` (normalized to UTC)
    against the source snapshot captured on the outbox payload when this
    specific reminder was materialized (at `AppointmentService.create`/
    `reschedule` - see `NotificationOutboxService.enqueue_appointment_
    event`). Two representations of the same instant with different UTC
    offsets compare equal (both sides are normalized before comparing) -
    never a raw string/offset comparison.

    FAIL-CLOSED compatibility policy: a missing, `None`, non-string,
    malformed, or naive (no-timezone) snapshot is treated as STALE, never
    as "nothing to compare against, so assume eligible". This matters for
    any reminder row enqueued before this snapshot field existed (or any
    row whose payload is otherwise malformed) - such a row has no
    authoritative record of the appointment state it was materialized
    against, so its eligibility can never be proven, and it must not be
    allowed to send. It resolves to `SKIPPED`, exactly like a genuinely
    stale (rescheduled) reminder - never a fallback to "assume the
    current appointment state is still correct". A tenant that needs
    that reminder redelivered gets a fresh, correctly-snapshotted row via
    this codebase's normal reconciliation/materialization path, never an
    automatic replacement enqueued from inside this eligibility check.

    Deliberately does NOT gate on raw `appointment.version` equality:
    `version` is bumped by every mutation (`confirm()`, a metadata
    update, ...), not only `reschedule()`, so a claimed reminder for an
    appointment that was simply confirmed after materialization (no
    change to `starts_at`) must still be eligible to send - version
    alone would false-positive there. `starts_at` is the one field that
    actually determines reminder correctness; the payload's own
    `appointment_version` snapshot is retained for observability/audit
    only, never as an eligibility gate."""
    source_dt = _parse_reminder_start_snapshot(payload)
    if source_dt is None:
        return True
    current_dt = appointment.starts_at
    if current_dt.tzinfo is None:
        # DB column is `DateTime(timezone=True)` - always tz-aware in
        # practice; this is defensive normalization only, never a
        # silently-assumed-UTC guess about untrusted input.
        current_dt = current_dt.replace(tzinfo=UTC)
    return current_dt.astimezone(UTC) != source_dt


class NotificationDispatchService:
    def __init__(self, db: Session, settings: Settings, transport: NotificationTransport) -> None:
        self._db = db
        self._settings = settings
        self._transport = transport
        self._outbox = NotificationOutboxRepository(db)
        self._messages = NotificationMessageRepository(db)
        self._attempts = NotificationDeliveryAttemptRepository(db)
        self._appointments = AppointmentRepository(db)
        self._notification_settings = NotificationSettingsService(db)

    def _keys(self) -> tuple[bytes, int, bytes]:
        try:
            return resolve_notification_destination_keys(self._settings)
        except Exception as exc:
            raise NotificationDestinationUnavailableError() from exc

    def _is_still_eligible(self, outbox: NotificationOutbox) -> bool:
        """Re-checks the appointment's CURRENT status immediately before
        any transport call - if the appointment has since been
        cancelled, or (for a reminder) is no longer in an eligible
        status, this returns False and the caller marks the message
        SKIPPED without ever calling the transport.

        For a reminder specifically, a claimed row can also be made
        STALE without any status change at all: the bulk reschedule/
        complete/no_show invalidation deliberately never touches a
        `PROCESSING`/`SENDING` in-flight row (see
        `NotificationOutboxRepository
        .cancel_pending_reminders_for_aggregate`), so a reminder claimed
        just before a reschedule commits must be caught HERE instead -
        by comparing the appointment's CURRENT version/`starts_at`
        against the source snapshot recorded on the outbox payload at
        materialization time (see `NotificationOutboxService
        .enqueue_appointment_event`). A mismatch means this specific
        reminder instance is for an appointment state that no longer
        exists - it is stale even though the appointment itself may
        still be SCHEDULED/CONFIRMED."""
        if outbox.aggregate_type != "appointment":
            return True
        appointment: Appointment | None = self._appointments.get_by_id(
            outbox.tenant_id, outbox.aggregate_id
        )
        if appointment is None:
            return False
        if appointment.status == AppointmentStatus.CANCELLED:
            return False
        if outbox.event_type == "appointment.reminder_due":
            if appointment.status not in _REMINDER_ELIGIBLE_STATUSES:
                return False
            return not _reminder_is_stale(appointment, outbox.payload)
        return True

    def process_claimed_row(self, outbox: NotificationOutbox, *, commit: bool = True) -> None:
        """Processes exactly one already-`PROCESSING` outbox row (claimed
        by the caller via `NotificationOutboxRepository.claim_batch`).
        Commits its own outcome - the caller does not need to (and must
        not) wrap this in a further transaction, since each row's
        outcome is independent and should not roll back a sibling row's
        already-persisted result.

        `commit=False` (internal use only - see `app.seed`'s atomic
        reconciliation transaction) skips every commit/SUCCESS-audit
        below, leaving the caller's own transaction boundary in full
        control - this is the ONLY safe way to call this method from
        within a session that ALSO has other not-yet-committed work
        pending in the SAME transaction (any of this method's internal
        commits would otherwise prematurely commit that other work too).
        Never used by the real worker loop, which always keeps the
        default `commit=True` (unchanged, per-row independent-commit
        behavior described above)."""
        message = self._messages.get_by_outbox_id(outbox.tenant_id, outbox.id)
        if message is None:
            # Should be unreachable (message is created atomically with
            # the outbox row) - defensive terminal handling only.
            self._outbox.mark_failed(outbox.id, error_code="message_missing")
            if commit:
                self._db.commit()
            return

        if not self._is_still_eligible(outbox):
            self._messages.update_status(message.id, status=MessageStatus.SKIPPED)
            self._outbox.mark_processed(outbox.id)
            if not commit:
                return
            self._db.commit()
            self._audit_safe("notification.cancelled", outbox, message, AuditOutcome.SUCCESS)
            return

        # Capture the attempt number BEFORE incrementing - `increment_
        # attempt_count`'s ORM-enabled `UPDATE` statement can synchronize
        # (SQLAlchemy's "evaluate" strategy) the in-memory `outbox`
        # instance's `attempt_count` attribute as a side effect of the
        # `attempt_count + 1` expression, so reading it AFTER the
        # increment would silently double-count (a genuine, pre-existing
        # off-by-one - discovered while adding real backoff-precision
        # tests for the tenant-configured retry base fix).
        attempt_number = outbox.attempt_count + 1
        self._outbox.increment_attempt_count(outbox.id)

        encryption_key, _key_id, _hmac_key = self._keys()

        def _resolver(_key_id_arg: int) -> bytes:
            return encryption_key

        try:
            destination_plaintext = decrypt_identifier(
                message.destination_ciphertext,
                key_resolver=_resolver,
                aad=_aad(message.tenant_id, message.channel),
            )
        except IdentifierDecryptionError:
            self._record_terminal_failure(
                outbox,
                message,
                attempt_number,
                error_code="destination_decryption_failed",
                commit=commit,
            )
            return

        self._messages.update_status(message.id, status=MessageStatus.SENDING)
        started_at = datetime.now(UTC)
        result = self._transport.send(message, destination_plaintext=destination_plaintext)
        completed_at = datetime.now(UTC)

        transport_name = result.sanitized_metadata.get("transport")
        self._attempts.create(
            NotificationDeliveryAttempt(
                tenant_id=message.tenant_id,
                message_id=message.id,
                attempt_number=attempt_number,
                transport=transport_name if isinstance(transport_name, str) else "unknown",
                provider_message_id=result.provider_message_id,
                started_at=started_at,
                completed_at=completed_at,
                outcome=(
                    DeliveryOutcome.SUCCESS
                    if result.success
                    else (
                        DeliveryOutcome.RETRYABLE_FAILURE
                        if result.retryable
                        else DeliveryOutcome.PERMANENT_FAILURE
                    )
                ),
                retryable=result.retryable,
                error_code=result.error_code,
                sanitized_error=(
                    None if result.success else f"transport reported {result.error_code}"
                ),
                response_metadata=result.sanitized_metadata or None,
            )
        )

        if result.success:
            self._messages.update_status(
                message.id, status=MessageStatus.SENT, sent_at=completed_at
            )
            self._outbox.mark_processed(outbox.id)
            if not commit:
                return
            self._db.commit()
            self._audit_safe("notification.sent", outbox, message, AuditOutcome.SUCCESS)
            return

        if not result.retryable:
            self._record_terminal_failure(
                outbox, message, attempt_number, error_code=result.error_code, commit=commit
            )
            return

        if is_retry_exhausted(attempt_number, outbox.max_attempts):
            self._record_terminal_failure(
                outbox, message, attempt_number, error_code=result.error_code, commit=commit
            )
            return

        next_available_at = compute_next_available_at(
            self._resolve_backoff_base_seconds(outbox.tenant_id), attempt_number
        )
        self._outbox.mark_retry(
            outbox.id, available_at=next_available_at, error_code=result.error_code
        )
        self._messages.update_status(message.id, status=MessageStatus.RETRY_SCHEDULED)
        if not commit:
            return
        self._db.commit()
        self._audit_safe("notification.retry_scheduled", outbox, message, AuditOutcome.SUCCESS)

    def _resolve_backoff_base_seconds(self, tenant_id: uuid.UUID) -> int:
        """Resolves the ACTUAL tenant-configured
        `TenantNotificationSettings.retry_backoff_base_seconds` - via the
        same idempotent get-or-create contract every other notification-
        settings read in this codebase uses (see
        NotificationSettingsService.get_or_create), so a tenant that has
        never touched notification settings still gets a real row (whose
        `retry_backoff_base_seconds` defaults to 60 at the model level -
        see app.models.notification_settings), never a silently-different
        hardcoded value here. Unlike `max_attempts` (copied onto the
        outbox row once, at enqueue time, so a later settings change
        never retroactively alters an in-flight row's contract), the
        backoff BASE is deliberately re-resolved at each retry-scheduling
        decision - task.md draws that line only around `max_attempts`."""
        settings_row = self._notification_settings.get_or_create(tenant_id)
        return settings_row.retry_backoff_base_seconds

    def _record_terminal_failure(
        self,
        outbox: NotificationOutbox,
        message: NotificationMessage,
        attempt_number: int,
        *,
        error_code: str | None,
        commit: bool = True,
    ) -> None:
        self._messages.update_status(
            message.id, status=MessageStatus.FAILED, failed_at=datetime.now(UTC)
        )
        self._outbox.mark_failed(outbox.id, error_code=error_code)
        if not commit:
            return
        self._db.commit()
        self._audit_safe("notification.delivery_failed", outbox, message, AuditOutcome.SUCCESS)

    def _audit_safe(
        self,
        event_type: str,
        outbox: NotificationOutbox,
        message: NotificationMessage,
        outcome: AuditOutcome,
    ) -> None:
        """Safe metadata only - never destination plaintext, rendered
        body, patient name, phone, email, or provider response body (see
        "Audit requirements")."""
        emit_audit_event(
            AuditEvent(
                event_type=event_type,
                actor_user_id=None,
                target_resource_type="notification",
                outcome=outcome,
                tenant_id=outbox.tenant_id,
                target_resource_id=message.id,
            )
        )
