import uuid
from collections.abc import Set as AbstractSet
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import AuditEvent, AuditOutcome, emit_audit_event
from app.core.authorization import (
    CALENDAR_OVERRIDE_ROLES,
    CALENDAR_READ_ROLES,
    CALENDAR_WRITE_ROLES,
    require_role,
)
from app.core.config import Settings, get_settings
from app.core.errors import (
    CalendarConflictError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    PatientConflictError,
)
from app.core.tenant_context import TenantContext
from app.models.appointment import Appointment, AppointmentStatus
from app.models.appointment_service_type import ServiceTypeStatus
from app.models.clinic_room import ClinicRoomStatus
from app.models.membership import MembershipStatus
from app.models.notification_outbox import NotificationOutbox
from app.models.notification_settings import TenantNotificationSettings
from app.models.patient import Patient, PatientStatus
from app.models.tenant import Tenant
from app.repositories.appointment import AppointmentRepository
from app.repositories.appointment_service_type import AppointmentServiceTypeRepository
from app.repositories.clinic_room import ClinicRoomRepository
from app.repositories.membership import MembershipRepository
from app.repositories.notification_message import NotificationMessageRepository
from app.repositories.notification_outbox import NotificationOutboxRepository
from app.repositories.patient import PatientRepository
from app.repositories.tenant import TenantRepository
from app.services.availability_service import AvailabilityService
from app.services.notification_outbox_service import NotificationOutboxService
from app.services.notification_settings_service import NotificationSettingsService
from app.services.reminder_scheduling_service import ReminderSchedulingService

_RESOURCE_TYPE = "appointment"

MAX_BOOKING_HORIZON_DAYS = 365

# Human-readable message per task.md's required machine-readable `409`
# conflict code (see AvailabilityService.diagnose_unavailable_reason for
# how the code itself is chosen).
_UNAVAILABILITY_MESSAGES: dict[str, str] = {
    "appointment_conflict": "This time conflicts with another appointment.",
    "room_unavailable": "The room is inactive or blocked for the requested time.",
    "blocked_period": "The provider is blocked (leave/training/etc.) for the requested time.",
    "outside_schedule": "The provider has no schedule covering the requested time.",
    "provider_unavailable": (
        "The requested time is outside the provider's working hours or inside a break."
    ),
}


def _unavailability_error(code: str) -> CalendarConflictError:
    return CalendarConflictError(
        _UNAVAILABILITY_MESSAGES.get(code, "The requested time is not available."), code=code
    )


_PROVIDER_OVERLAP_CONSTRAINT = "ex_appointments_provider_overlap"
_ROOM_OVERLAP_CONSTRAINT = "ex_appointments_room_overlap"

_ALLOWED_TRANSITIONS: dict[AppointmentStatus, frozenset[AppointmentStatus]] = {
    AppointmentStatus.SCHEDULED: frozenset(
        {
            AppointmentStatus.CONFIRMED,
            AppointmentStatus.CANCELLED,
            AppointmentStatus.COMPLETED,
            AppointmentStatus.NO_SHOW,
        }
    ),
    AppointmentStatus.CONFIRMED: frozenset(
        {AppointmentStatus.CANCELLED, AppointmentStatus.COMPLETED, AppointmentStatus.NO_SHOW}
    ),
    AppointmentStatus.CANCELLED: frozenset(),
    AppointmentStatus.COMPLETED: frozenset(),
    AppointmentStatus.NO_SHOW: frozenset(),
}

_RESCHEDULABLE_STATUSES = frozenset({AppointmentStatus.SCHEDULED, AppointmentStatus.CONFIRMED})


def _overlap_constraint_name(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)


class AppointmentService:
    def __init__(self, db: Session, settings: Settings | None = None) -> None:
        self._db = db
        self._settings = settings or get_settings()
        self._repo = AppointmentRepository(db)
        self._service_types = AppointmentServiceTypeRepository(db)
        self._rooms = ClinicRoomRepository(db)
        self._memberships = MembershipRepository(db)
        self._tenants = TenantRepository(db)
        self._patients = PatientRepository(db)
        self._availability = AvailabilityService(db)
        # MED-007: notification-aware appointment integration. Every insert
        # made through these happens INSIDE the same DB transaction as the
        # appointment mutation, immediately before that method's own
        # `self._db.commit()` (see "Atomic outbox enqueue") - never a
        # transport call from inside this service; only an outbox row is
        # written, and the worker sends later, out-of-band.
        self._notification_settings = NotificationSettingsService(db)
        self._outbox_service = NotificationOutboxService(db, self._settings)
        self._reminder_scheduling = ReminderSchedulingService(db, self._settings)
        self._notification_outbox_repo = NotificationOutboxRepository(db)
        self._notification_message_repo = NotificationMessageRepository(db)

    # --- MED-007: notification integration helpers -----------------------

    def _resolve_notification_context(
        self, appointment: Appointment
    ) -> tuple[Tenant, TenantNotificationSettings, Patient | None, str | None, str] | None:
        tenant = self._tenants.get_by_id(appointment.tenant_id)
        if tenant is None:
            return None
        tenant_settings = self._notification_settings.get_or_create(appointment.tenant_id)
        patient: Patient | None = None
        if appointment.patient_id is not None:
            patient = self._patients.get_by_id(appointment.tenant_id, appointment.patient_id)
        room_name: str | None = None
        if appointment.room_id is not None:
            room = self._rooms.get_by_id(appointment.tenant_id, appointment.room_id)
            room_name = room.name if room is not None else None
        service_type = self._service_types.get_by_id(
            appointment.tenant_id, appointment.service_type_id
        )
        service_type_name = service_type.name if service_type is not None else ""
        return tenant, tenant_settings, patient, room_name, service_type_name

    def _notify_appointment_event(
        self,
        appointment: Appointment,
        event_type: str,
        *,
        previous_starts_at: datetime | None = None,
        cancellation_reason_category: str | None = None,
    ) -> NotificationOutbox | None:
        """Never raises: a notification-enqueue failure must never block
        or roll back the appointment mutation it's attached to (the
        outbox insert only ever fails on a genuine idempotency-constraint
        no-op, which the service already treats as a safe `None`
        return - see NotificationOutboxService). Returns the created
        outbox row (or `None`) so the caller can emit a `notification.
        queued` audit AFTER its own commit - never before, matching this
        codebase's commit-then-audit sequencing exactly."""
        resolved = self._resolve_notification_context(appointment)
        if resolved is None:
            return None
        tenant, tenant_settings, patient, room_name, service_type_name = resolved
        return self._outbox_service.enqueue_appointment_event(
            tenant=tenant,
            tenant_settings=tenant_settings,
            appointment=appointment,
            patient=patient,
            event_type=event_type,
            room_name=room_name,
            service_type_name=service_type_name,
            previous_starts_at=previous_starts_at,
            cancellation_reason_category=cancellation_reason_category,
        )

    def _materialize_reminders(self, appointment: Appointment) -> list[NotificationOutbox]:
        resolved = self._resolve_notification_context(appointment)
        if resolved is None:
            return []
        tenant, tenant_settings, patient, room_name, service_type_name = resolved
        return self._reminder_scheduling.materialize_for_appointment(
            tenant=tenant,
            tenant_settings=tenant_settings,
            appointment=appointment,
            patient=patient,
            room_name=room_name,
            service_type_name=service_type_name,
        )

    def _cancel_pending_notifications(self, appointment: Appointment) -> None:
        """Broad, aggregate-wide invalidation - used ONLY by `cancel()`
        (via `_transition`'s `CANCELLED` branch), matching task.md's own
        "an appointment.cancelled outbox row may itself be enqueued"
        policy intentionally cancelling every still-pending notification
        for an appointment that will never happen. Never used by
        reschedule/complete/no_show - see `_cancel_pending_reminders`.

        Also synchronizes the linked `NotificationMessage` rows (MED-008
        repair cycle finding: this previously cancelled only the outbox -
        the worker's own dispatch/claim record - leaving the exposed
        history/audit view, which every `GET .../notifications` caller
        actually reads, at a stale QUEUED forever after a cancellation.
        Mirrors `_cancel_pending_reminders`'s own established pattern
        exactly, via the same allowlisted, non-clobbering
        `cancel_by_outbox_ids`)."""
        cancelled_outbox_rows = self._notification_outbox_repo.cancel_pending_for_aggregate(
            appointment.tenant_id, "appointment", appointment.id
        )
        self._notification_message_repo.cancel_by_outbox_ids(
            [row.id for row in cancelled_outbox_rows]
        )

    def _cancel_pending_reminders(self, appointment: Appointment) -> None:
        """Narrow invalidation - cancels ONLY pending REMINDER-derived
        outbox rows for this appointment, based on explicit reminder
        identity (`event_type == "appointment.reminder_due"`), never
        subject/body/template text. Used by `reschedule`/`complete`/
        `no_show`: an unsent `appointment.created`/`appointment.
        confirmed`/`appointment.rescheduled`/manual-send notification
        must survive these transitions untouched (see tasks/current/
        task.md "Reminder invalidation" / "Complete/no-show"). Also
        synchronizes the linked `NotificationMessage` rows' own status -
        the outbox is the worker's claim/processing record, but the
        message is what every history/audit view actually shows, so
        leaving it at a stale QUEUED forever (never reflecting the
        cancellation) would be its own correctness gap."""
        cancelled_outbox_rows = (
            self._notification_outbox_repo.cancel_pending_reminders_for_aggregate(
                appointment.tenant_id, "appointment", appointment.id
            )
        )
        self._notification_message_repo.cancel_by_outbox_ids(
            [row.id for row in cancelled_outbox_rows]
        )

    def _audit_queued(self, context: TenantContext, rows: list[NotificationOutbox | None]) -> None:
        """`notification.queued` - fires only AFTER the caller's own
        `self._db.commit()`, one event per outbox row actually created in
        that transaction (never for a `None` - a gated-off or idempotent-
        no-op enqueue is not a state change worth auditing)."""
        for row in rows:
            if row is None:
                continue
            emit_audit_event(
                AuditEvent(
                    event_type="notification.queued",
                    actor_user_id=context.user_id,
                    target_resource_type="notification",
                    outcome=AuditOutcome.SUCCESS,
                    tenant_id=context.tenant_id,
                    target_resource_id=row.id,
                )
            )

    # --- Reads --------------------------------------------------------

    def get(self, context: TenantContext, appointment_id: uuid.UUID) -> Appointment:
        appointment = self._repo.get_by_id(context.tenant_id, appointment_id)
        if appointment is None:
            raise NotFoundError()
        if (
            context.role not in CALENDAR_READ_ROLES
            and appointment.provider_user_id != context.user_id
        ):
            raise NotFoundError()
        return appointment

    def list(
        self,
        context: TenantContext,
        *,
        range_start: datetime | None,
        range_end: datetime | None,
        provider_user_id: uuid.UUID | None,
        room_id: uuid.UUID | None,
        service_type_id: uuid.UUID | None,
        status: AppointmentStatus | None,
        limit: int,
        offset: int,
    ) -> tuple[list[Appointment], int]:
        # Any active member may see their OWN calendar; only
        # CALENDAR_READ_ROLES may see other providers' appointments -
        # enforced by silently narrowing the filter, never a 403, so a
        # provider's own "/calendar" view works regardless of role.
        effective_provider_id = provider_user_id
        if context.role not in CALENDAR_READ_ROLES:
            effective_provider_id = context.user_id
        return self._repo.list_by_tenant(
            context.tenant_id,
            range_start=range_start,
            range_end=range_end,
            provider_user_id=effective_provider_id,
            room_id=room_id,
            service_type_id=service_type_id,
            status=status,
            limit=limit,
            offset=offset,
        )

    def update_metadata(
        self,
        context: TenantContext,
        appointment_id: uuid.UUID,
        expected_version: int,
        *,
        fields_set: AbstractSet[str],
        patient_display_name: str | None = None,
        patient_phone: str | None = None,
        patient_email: str | None = None,
        notes: str | None = None,
        room_id: uuid.UUID | None = None,
    ) -> Appointment:
        """Non-status metadata only (patient contact snapshot, notes,
        room) - status transitions never go through here, only through
        the explicit action methods above (see
        app.schemas.calendar.AppointmentMetadataUpdate's docstring).

        `fields_set` (the schema's `model_fields_set`, minus
        `expected_version`) is what distinguishes "omitted, leave
        unchanged" from "explicitly `None`, clear it" for
        `patient_phone`/`patient_email`/`notes`/`room_id` - a plain
        `if value is not None` filter (the previous implementation)
        cannot tell those two cases apart, so a caller could never clear
        an already-set phone/email/notes/room. `patient_display_name`
        cannot be cleared this way (rejected at the schema layer, since
        it is not nullable on the model) but CAN be omitted.

        Deliberately NO self-scoped bypass: task.md's authorization
        matrix grants a self-scoped bypass only for `complete`/`no_show`
        (see `_transition`'s `allow_self_scoped` parameter) - being the
        appointment's own provider does not, by itself, grant the right
        to edit the patient contact snapshot, notes, or room. Every
        caller, including the provider, needs `CALENDAR_WRITE_ROLES`."""
        existing = self._repo.get_by_id(context.tenant_id, appointment_id)
        if existing is None:
            self._audit(
                context, "appointment.metadata_updated", AuditOutcome.REJECTED, appointment_id
            )
            raise NotFoundError()

        try:
            require_role(context, CALENDAR_WRITE_ROLES)

            values: dict[str, object] = {}
            if "patient_display_name" in fields_set:
                # The schema already rejects an explicit `null` here (see
                # AppointmentMetadataUpdate._reject_null_display_name) -
                # this is always a non-empty string at this point, per
                # the schema's own min_length=1, but never trust a
                # not-yet-stripped value the same way `create()` doesn't.
                if patient_display_name is None or not patient_display_name.strip():
                    raise ConflictError("patient_display_name cannot be blank.")
                values["patient_display_name"] = patient_display_name.strip()
            if "patient_phone" in fields_set:
                values["patient_phone"] = patient_phone
            if "patient_email" in fields_set:
                values["patient_email"] = patient_email
            if "notes" in fields_set:
                values["notes"] = notes
            if "room_id" in fields_set:
                if room_id is not None:
                    room = self._rooms.get_by_id(context.tenant_id, room_id)
                    if room is None:
                        raise NotFoundError("Room not found in this clinic.")
                    if room.status != ClinicRoomStatus.ACTIVE:
                        raise _unavailability_error("room_unavailable")

                    service_type = self._service_types.get_by_id(
                        context.tenant_id, existing.service_type_id
                    )
                    if service_type is None:
                        raise NotFoundError("Service type not found in this clinic.")
                    tenant = self._tenants.get_by_id(context.tenant_id)
                    if tenant is None:
                        raise NotFoundError()

                    buffer_before = timedelta(minutes=service_type.buffer_before_minutes)
                    buffer_after = timedelta(minutes=service_type.buffer_after_minutes)
                    available = self._availability.is_interval_free(
                        context.tenant_id,
                        tenant.timezone,
                        provider_user_id=existing.provider_user_id,
                        room_id=room_id,
                        starts_at=existing.starts_at,
                        ends_at=existing.ends_at,
                        buffer_before=buffer_before,
                        buffer_after=buffer_after,
                        exclude_appointment_id=existing.id,
                    )
                    if not available:
                        reason = self._availability.diagnose_unavailable_reason(
                            context.tenant_id,
                            tenant.timezone,
                            provider_user_id=existing.provider_user_id,
                            room_id=room_id,
                            starts_at=existing.starts_at,
                            ends_at=existing.ends_at,
                            buffer_before=buffer_before,
                            buffer_after=buffer_after,
                            exclude_appointment_id=existing.id,
                        )
                        raise _unavailability_error(reason)
                values["room_id"] = room_id
        except (ForbiddenError, ConflictError, NotFoundError):
            self._audit(
                context, "appointment.metadata_updated", AuditOutcome.REJECTED, appointment_id
            )
            raise

        try:
            updated = self._repo.update_with_version(
                context.tenant_id,
                appointment_id,
                expected_version,
                updated_by_user_id=context.user_id,
                values=values,
            )
        except IntegrityError as exc:
            self._db.rollback()
            constraint = _overlap_constraint_name(exc)
            if constraint not in (_PROVIDER_OVERLAP_CONSTRAINT, _ROOM_OVERLAP_CONSTRAINT):
                raise
            self._audit(
                context, "appointment.metadata_updated", AuditOutcome.REJECTED, appointment_id
            )
            raise CalendarConflictError(
                "This time conflicts with another appointment.", code="appointment_conflict"
            ) from exc

        if updated is None:
            self._audit(
                context, "appointment.metadata_updated", AuditOutcome.REJECTED, appointment_id
            )
            raise CalendarConflictError(
                "This appointment was modified by someone else. Reload and try again.",
                code="stale_version",
            )

        self._db.commit()
        self._audit(context, "appointment.metadata_updated", AuditOutcome.SUCCESS, updated.id)
        return updated

    # --- Create ---------------------------------------------------------

    def create(
        self,
        context: TenantContext,
        *,
        provider_user_id: uuid.UUID,
        room_id: uuid.UUID | None,
        service_type_id: uuid.UUID,
        starts_at: datetime,
        ends_at: datetime,
        patient_display_name: str | None,
        patient_phone: str | None,
        patient_email: str | None,
        notes: str | None,
        patient_id: uuid.UUID | None = None,
        override_availability: bool = False,
        override_reason: str | None = None,
        commit: bool = True,
        appointment_id: uuid.UUID | None = None,
    ) -> Appointment:
        """`commit=False` (internal use only - see `app.seed`'s atomic
        reconciliation transaction) flushes the new row, the notification
        outbox enqueue, and reminder materialization without committing and
        without emitting a SUCCESS audit event, leaving the caller's own
        transaction boundary in full control. An overlap `IntegrityError`
        is re-raised WITHOUT a local `self._db.rollback()` in this mode -
        the caller owns the single rollback for the whole run (a partial,
        mid-session rollback here would also discard any other
        not-yet-committed work already flushed earlier in the same
        session). Never used by any production API route, which always
        keeps the default `commit=True` (unchanged, per-request
        commit-then-audit behavior, including its own local rollback on a
        genuine overlap conflict).

        `appointment_id` (internal-only, MED-008 repair cycle: collision-
        proof seed fixture identity) lets `app.seed` insert a fixture
        under a deterministic UUIDv5 it already derived, rather than the
        random `uuid4` every normal caller gets - NEVER exposed on the
        public `AppointmentCreate` request schema/API route, which never
        passes this argument and always gets the random default."""
        try:
            require_role(context, CALENDAR_WRITE_ROLES)

            if patient_id is not None:
                # `SELECT ... FOR UPDATE` - serializes against a concurrent
                # archive of this same patient (see
                # app.repositories.patient.PatientRepository
                # .get_by_id_for_update and tasks/current/task.md
                # "Archive-vs-link race").
                patient = self._patients.get_by_id_for_update(context.tenant_id, patient_id)
                if patient is None:
                    raise NotFoundError("Patient not found in this clinic.")
                if patient.status != PatientStatus.ACTIVE:
                    raise PatientConflictError(
                        "Cannot link a new appointment to an archived patient.",
                        code="patient_archived",
                    )
                # Server-derived snapshot ALWAYS wins over any client-
                # supplied value when patient_id is present - a client
                # cannot make an appointment's snapshot say something
                # different from the linked Patient's actual data at
                # booking time (see task.md "Snapshot policy").
                patient_display_name = patient.preferred_name or (
                    f"{patient.first_name} {patient.last_name}"
                )
                patient_phone = patient.primary_phone
                patient_email = patient.email
            if override_availability:
                require_role(context, CALENDAR_OVERRIDE_ROLES)
                if not override_reason or not override_reason.strip():
                    raise ConflictError("override_reason is required when overriding availability.")

            now = datetime.now(UTC)
            if starts_at >= ends_at:
                raise ConflictError("starts_at must be before ends_at.")
            if starts_at < now:
                raise ConflictError("Cannot create an appointment in the past.")
            if starts_at > now + timedelta(days=MAX_BOOKING_HORIZON_DAYS):
                raise ConflictError(
                    f"Cannot book more than {MAX_BOOKING_HORIZON_DAYS} days in advance."
                )

            tenant = self._tenants.get_by_id(context.tenant_id)
            if tenant is None:
                raise NotFoundError()

            membership = self._memberships.get_membership(context.tenant_id, provider_user_id)
            if membership is None or membership.status != MembershipStatus.ACTIVE:
                raise NotFoundError("Provider not found or not active in this clinic.")

            service_type = self._service_types.get_by_id(context.tenant_id, service_type_id)
            if service_type is None:
                raise NotFoundError("Service type not found in this clinic.")
            if service_type.status != ServiceTypeStatus.ACTIVE:
                raise ConflictError("Service type is not active.")

            if room_id is not None:
                room = self._rooms.get_by_id(context.tenant_id, room_id)
                if room is None:
                    raise NotFoundError("Room not found in this clinic.")
                if room.status != ClinicRoomStatus.ACTIVE:
                    raise _unavailability_error("room_unavailable")

            if not override_availability:
                expected_duration = timedelta(minutes=service_type.default_duration_minutes)
                if (ends_at - starts_at) != expected_duration:
                    raise ConflictError(
                        "Appointment duration must match the service type's duration."
                    )
                buffer_before = timedelta(minutes=service_type.buffer_before_minutes)
                buffer_after = timedelta(minutes=service_type.buffer_after_minutes)
                available = self._availability.is_interval_free(
                    context.tenant_id,
                    tenant.timezone,
                    provider_user_id=provider_user_id,
                    room_id=room_id,
                    starts_at=starts_at,
                    ends_at=ends_at,
                    buffer_before=buffer_before,
                    buffer_after=buffer_after,
                )
                if not available:
                    reason = self._availability.diagnose_unavailable_reason(
                        context.tenant_id,
                        tenant.timezone,
                        provider_user_id=provider_user_id,
                        room_id=room_id,
                        starts_at=starts_at,
                        ends_at=ends_at,
                        buffer_before=buffer_before,
                        buffer_after=buffer_after,
                    )
                    raise _unavailability_error(reason)

            if not patient_display_name or not patient_display_name.strip():
                raise ConflictError("patient_display_name is required.")
        except (ForbiddenError, ConflictError, NotFoundError):
            self._audit(context, "appointment.created", AuditOutcome.REJECTED)
            raise

        # MED-007: `automatic_confirmation_enabled` may transition a
        # newly created appointment straight to CONFIRMED - still through
        # the same repository write (never bypassing `_ALLOWED_
        # TRANSITIONS`, which governs post-creation transitions only;
        # creation itself has no "from" state to validate against).
        tenant_settings = self._notification_settings.get_or_create(context.tenant_id)
        initial_status = (
            AppointmentStatus.CONFIRMED if tenant_settings.automatic_confirmation_enabled else None
        )

        try:
            appointment = self._repo.create(
                context.tenant_id,
                provider_user_id=provider_user_id,
                room_id=room_id,
                service_type_id=service_type_id,
                starts_at=starts_at,
                ends_at=ends_at,
                patient_display_name=patient_display_name.strip(),
                patient_phone=patient_phone,
                patient_email=patient_email,
                notes=notes,
                created_by_user_id=context.user_id,
                patient_id=patient_id,
                status=initial_status,
                appointment_id=appointment_id,
            )
        except IntegrityError as exc:
            constraint = _overlap_constraint_name(exc)
            if constraint not in (_PROVIDER_OVERLAP_CONSTRAINT, _ROOM_OVERLAP_CONSTRAINT):
                raise
            if not commit:
                raise CalendarConflictError(
                    "This time conflicts with another appointment.", code="appointment_conflict"
                ) from exc
            self._db.rollback()
            self._audit(context, "appointment.created", AuditOutcome.REJECTED)
            raise CalendarConflictError(
                "This time conflicts with another appointment.", code="appointment_conflict"
            ) from exc

        # Outbox enqueue + reminder materialization share THIS transaction
        # with the appointment insert above - both happen before the one
        # `self._db.commit()` below (see "Atomic outbox enqueue").
        queued_rows: list[NotificationOutbox | None] = [
            self._notify_appointment_event(appointment, "appointment.created")
        ]
        if initial_status == AppointmentStatus.CONFIRMED:
            # The trigger is the STATE TRANSITION, not the calling code
            # path - automatic confirmation fires the same notification a
            # manual confirm() would (see "Appointment workflow").
            queued_rows.append(self._notify_appointment_event(appointment, "appointment.confirmed"))
        queued_rows.extend(self._materialize_reminders(appointment))

        if not commit:
            return appointment
        self._db.commit()
        self._audit_queued(context, queued_rows)
        if override_availability:
            self._audit(context, "appointment.override_used", AuditOutcome.SUCCESS, appointment.id)
        if patient_id is not None:
            self._audit(context, "appointment.patient_linked", AuditOutcome.SUCCESS, appointment.id)
            self._audit(
                context,
                "appointment.patient_snapshot_created",
                AuditOutcome.SUCCESS,
                appointment.id,
            )
        self._audit(context, "appointment.created", AuditOutcome.SUCCESS, appointment.id)
        return appointment

    # --- Reschedule -----------------------------------------------------

    def reschedule(
        self,
        context: TenantContext,
        appointment_id: uuid.UUID,
        expected_version: int,
        *,
        starts_at: datetime,
        ends_at: datetime,
        provider_user_id: uuid.UUID | None = None,
        room_id: uuid.UUID | None = None,
        override_availability: bool = False,
        override_reason: str | None = None,
        commit: bool = True,
    ) -> Appointment:
        """`commit=False` (internal use only - see `app.seed`'s atomic
        reconciliation transaction, used to move a stale seed-managed
        fixture back into its future window) skips the commit and the
        SUCCESS audit emissions, mirroring `create`'s own `commit=False`
        contract. An overlap `IntegrityError` is re-raised WITHOUT a local
        `self._db.rollback()` in this mode, for the same reason `create`
        does - the caller owns the single rollback for the whole run.
        Never used by any production API route, which always keeps the
        default `commit=True`."""
        try:
            require_role(context, CALENDAR_WRITE_ROLES)
            if override_availability:
                require_role(context, CALENDAR_OVERRIDE_ROLES)
                if not override_reason or not override_reason.strip():
                    raise ConflictError("override_reason is required when overriding availability.")
        except ForbiddenError:
            self._audit(context, "appointment.rescheduled", AuditOutcome.REJECTED, appointment_id)
            raise

        existing = self._repo.get_by_id(context.tenant_id, appointment_id)
        if existing is None:
            self._audit(context, "appointment.rescheduled", AuditOutcome.REJECTED, appointment_id)
            raise NotFoundError()

        try:
            if existing.status not in _RESCHEDULABLE_STATUSES:
                raise CalendarConflictError(
                    f"Cannot reschedule an appointment in status '{existing.status.value}'.",
                    code="invalid_status_transition",
                )
            if starts_at >= ends_at:
                raise ConflictError("starts_at must be before ends_at.")

            now = datetime.now(UTC)
            if starts_at < now:
                raise ConflictError("Cannot reschedule an appointment into the past.")

            new_provider = provider_user_id or existing.provider_user_id
            new_room = room_id if room_id is not None else existing.room_id

            membership = self._memberships.get_membership(context.tenant_id, new_provider)
            if membership is None or membership.status != MembershipStatus.ACTIVE:
                raise NotFoundError("Provider not found or not active in this clinic.")

            service_type = self._service_types.get_by_id(
                context.tenant_id, existing.service_type_id
            )
            if service_type is None:
                raise NotFoundError("Service type not found in this clinic.")

            if new_room is not None:
                room = self._rooms.get_by_id(context.tenant_id, new_room)
                if room is None:
                    raise NotFoundError("Room not found in this clinic.")
                if room.status != ClinicRoomStatus.ACTIVE:
                    raise _unavailability_error("room_unavailable")

            tenant = self._tenants.get_by_id(context.tenant_id)
            if tenant is None:
                raise NotFoundError()

            if not override_availability:
                buffer_before = timedelta(minutes=service_type.buffer_before_minutes)
                buffer_after = timedelta(minutes=service_type.buffer_after_minutes)
                available = self._availability.is_interval_free(
                    context.tenant_id,
                    tenant.timezone,
                    provider_user_id=new_provider,
                    room_id=new_room,
                    starts_at=starts_at,
                    ends_at=ends_at,
                    buffer_before=buffer_before,
                    buffer_after=buffer_after,
                    exclude_appointment_id=existing.id,
                )
                if not available:
                    reason = self._availability.diagnose_unavailable_reason(
                        context.tenant_id,
                        tenant.timezone,
                        provider_user_id=new_provider,
                        room_id=new_room,
                        starts_at=starts_at,
                        ends_at=ends_at,
                        buffer_before=buffer_before,
                        buffer_after=buffer_after,
                        exclude_appointment_id=existing.id,
                    )
                    raise _unavailability_error(reason)
        except (ForbiddenError, ConflictError, NotFoundError):
            self._audit(context, "appointment.rescheduled", AuditOutcome.REJECTED, appointment_id)
            raise

        try:
            updated = self._repo.update_with_version(
                context.tenant_id,
                appointment_id,
                expected_version,
                updated_by_user_id=context.user_id,
                values={
                    "starts_at": starts_at,
                    "ends_at": ends_at,
                    "provider_user_id": new_provider,
                    "room_id": new_room,
                },
            )
        except IntegrityError as exc:
            constraint = _overlap_constraint_name(exc)
            if constraint not in (_PROVIDER_OVERLAP_CONSTRAINT, _ROOM_OVERLAP_CONSTRAINT):
                raise
            if not commit:
                raise CalendarConflictError(
                    "This time conflicts with another appointment.", code="appointment_conflict"
                ) from exc
            self._db.rollback()
            self._audit(context, "appointment.rescheduled", AuditOutcome.REJECTED, appointment_id)
            raise CalendarConflictError(
                "This time conflicts with another appointment.", code="appointment_conflict"
            ) from exc

        if updated is None:
            self._audit(context, "appointment.rescheduled", AuditOutcome.REJECTED, appointment_id)
            raise CalendarConflictError(
                "This appointment was modified by someone else. Reload and try again.",
                code="stale_version",
            )

        # MED-007: cancel every obsolete pending REMINDER (old starts_at/
        # version) and re-materialize against the new starts_at/version -
        # new idempotency keys naturally differ, so there is no key
        # collision (see "Reminder invalidation"). Both happen in THIS
        # transaction, before the commit below. Deliberately narrow -
        # never the broad aggregate-wide cancellation: an unsent
        # appointment.created/appointment.confirmed/manual-send
        # notification for this appointment must survive a reschedule.
        self._cancel_pending_reminders(updated)
        queued_rows: list[NotificationOutbox | None] = [
            self._notify_appointment_event(
                updated, "appointment.rescheduled", previous_starts_at=existing.starts_at
            )
        ]
        queued_rows.extend(self._materialize_reminders(updated))

        if not commit:
            return updated
        self._db.commit()
        self._audit_queued(context, queued_rows)
        if override_availability:
            self._audit(context, "appointment.override_used", AuditOutcome.SUCCESS, updated.id)
        self._audit(context, "appointment.rescheduled", AuditOutcome.SUCCESS, updated.id)
        return updated

    # --- Lifecycle actions -----------------------------------------------

    def cancel(
        self,
        context: TenantContext,
        appointment_id: uuid.UUID,
        expected_version: int,
        *,
        reason: str,
        commit: bool = True,
    ) -> Appointment:
        # Idempotent: cancelling an already-cancelled appointment returns
        # its current state rather than a 409 invalid_status_transition -
        # a caller retrying a cancel (e.g. after a lost response) must not
        # see this as an error, and this must never emit a second SUCCESS
        # audit for a mutation that didn't actually happen again.
        existing = self._repo.get_by_id(context.tenant_id, appointment_id)
        if existing is not None and existing.status == AppointmentStatus.CANCELLED:
            if existing.provider_user_id != context.user_id:
                require_role(context, CALENDAR_WRITE_ROLES)
            return existing
        return self._transition(
            context,
            appointment_id,
            expected_version,
            target_status=AppointmentStatus.CANCELLED,
            event_type="appointment.cancelled",
            extra_values={"cancellation_reason": reason, "cancelled_at": datetime.now(UTC)},
            allow_self_scoped=False,
            require_not_before_start=False,
            commit=commit,
        )

    def confirm(
        self,
        context: TenantContext,
        appointment_id: uuid.UUID,
        expected_version: int,
        *,
        commit: bool = True,
    ) -> Appointment:
        return self._transition(
            context,
            appointment_id,
            expected_version,
            target_status=AppointmentStatus.CONFIRMED,
            event_type="appointment.confirmed",
            extra_values={},
            allow_self_scoped=False,
            require_not_before_start=False,
            commit=commit,
        )

    def complete(
        self,
        context: TenantContext,
        appointment_id: uuid.UUID,
        expected_version: int,
        *,
        commit: bool = True,
    ) -> Appointment:
        return self._transition(
            context,
            appointment_id,
            expected_version,
            target_status=AppointmentStatus.COMPLETED,
            event_type="appointment.completed",
            extra_values={},
            allow_self_scoped=True,
            require_not_before_start=True,
            commit=commit,
        )

    def no_show(
        self,
        context: TenantContext,
        appointment_id: uuid.UUID,
        expected_version: int,
        *,
        commit: bool = True,
    ) -> Appointment:
        return self._transition(
            context,
            appointment_id,
            expected_version,
            target_status=AppointmentStatus.NO_SHOW,
            event_type="appointment.no_show",
            extra_values={},
            allow_self_scoped=True,
            require_not_before_start=True,
            commit=commit,
        )

    def _transition(
        self,
        context: TenantContext,
        appointment_id: uuid.UUID,
        expected_version: int,
        *,
        target_status: AppointmentStatus,
        event_type: str,
        extra_values: dict[str, object],
        allow_self_scoped: bool,
        require_not_before_start: bool,
        commit: bool = True,
    ) -> Appointment:
        """`commit=False` (internal use only - see `app.seed`) skips the
        commit and the SUCCESS audit emissions, mirroring `create`'s own
        `commit=False` contract - never used by any production API route."""
        existing = self._repo.get_by_id(context.tenant_id, appointment_id)
        if existing is None:
            self._audit(context, event_type, AuditOutcome.REJECTED, appointment_id)
            raise NotFoundError()

        is_self_scoped_actor = allow_self_scoped and existing.provider_user_id == context.user_id
        try:
            if not is_self_scoped_actor:
                require_role(context, CALENDAR_WRITE_ROLES)

            if target_status not in _ALLOWED_TRANSITIONS.get(existing.status, frozenset()):
                raise CalendarConflictError(
                    f"Cannot transition an appointment from '{existing.status.value}' to "
                    f"'{target_status.value}'.",
                    code="invalid_status_transition",
                )
            if require_not_before_start and datetime.now(UTC) < existing.starts_at:
                raise ConflictError(
                    "Cannot mark an appointment completed/no-show before its start time."
                )
        except (ForbiddenError, ConflictError, NotFoundError):
            self._audit(context, event_type, AuditOutcome.REJECTED, appointment_id)
            raise

        updated = self._repo.update_with_version(
            context.tenant_id,
            appointment_id,
            expected_version,
            updated_by_user_id=context.user_id,
            values={"status": target_status, **extra_values},
        )
        if updated is None:
            self._audit(context, event_type, AuditOutcome.REJECTED, appointment_id)
            raise CalendarConflictError(
                "This appointment was modified by someone else. Reload and try again.",
                code="stale_version",
            )

        # MED-007: shared by confirm/complete/no_show/cancel - all in
        # THIS transaction, before the commit below (see "Appointment
        # integration"). complete/no_show cancel pending REMINDERS only
        # (there is no reason to remind about an appointment that already
        # happened) - an unsent appointment.created/appointment.confirmed/
        # manual-send notification must survive; cancel() alone uses the
        # broader aggregate-wide invalidation (task.md's own documented,
        # intentionally different boundary for a cancelled appointment
        # that will never happen at all). confirm/cancel additionally
        # enqueue their own patient-facing notice (gated by tenant/
        # preference settings inside NotificationOutboxService);
        # complete/no_show never enqueue a patient-facing notice by
        # default.
        if target_status in (AppointmentStatus.COMPLETED, AppointmentStatus.NO_SHOW):
            self._cancel_pending_reminders(updated)
        elif target_status == AppointmentStatus.CANCELLED:
            self._cancel_pending_notifications(updated)
        queued_row: NotificationOutbox | None = None
        if event_type == "appointment.confirmed":
            queued_row = self._notify_appointment_event(updated, event_type)
        elif event_type == "appointment.cancelled":
            queued_row = self._notify_appointment_event(
                updated,
                event_type,
                cancellation_reason_category="по решение на клиниката",
            )

        if not commit:
            return updated
        self._db.commit()
        self._audit_queued(context, [queued_row])
        self._audit(context, event_type, AuditOutcome.SUCCESS, updated.id)
        return updated

    def _audit(
        self,
        context: TenantContext,
        event_type: str,
        outcome: AuditOutcome,
        resource_id: uuid.UUID | None = None,
    ) -> None:
        emit_audit_event(
            AuditEvent(
                event_type=event_type,
                actor_user_id=context.user_id if context is not None else None,
                target_resource_type=_RESOURCE_TYPE,
                outcome=outcome,
                tenant_id=context.tenant_id if context is not None else None,
                target_resource_id=resource_id,
            )
        )
