import uuid
from collections.abc import Set as AbstractSet
from datetime import UTC, date, datetime

from sqlalchemy.orm import Session

from app.core.audit import AuditEvent, AuditOutcome, emit_audit_event
from app.core.authorization import (
    PATIENT_DUPLICATE_OVERRIDE_ROLES,
    PATIENT_LIFECYCLE_ROLES,
    PATIENT_READ_ROLES,
    PATIENT_WRITE_ROLES,
    require_role,
)
from app.core.errors import ConflictError, ForbiddenError, NotFoundError, PatientConflictError
from app.core.patient_normalization import (
    FutureDateOfBirthError,
    normalize_country_code,
    normalize_display_text,
    normalize_search_text,
    validate_date_of_birth_not_future,
)
from app.core.tenant_context import TenantContext
from app.core.timezone import resolve_timezone
from app.models.appointment import Appointment
from app.models.patient import Patient, PatientAdministrativeSex, PatientStatus
from app.repositories.appointment import AppointmentRepository
from app.repositories.patient import PatientRepository
from app.repositories.patient_number_counter import (
    PatientNumberCounterRepository,
    format_patient_number,
)
from app.repositories.tenant import TenantRepository
from app.services.patient_duplicate_service import (
    STRONG_THRESHOLD,
    DuplicateCandidate,
    PatientDuplicateService,
)

_RESOURCE_TYPE = "patient"

MAX_ARCHIVE_REASON_LENGTH = 300

# Duplicate detection must re-run on update whenever one of these changes -
# never on address/notes/unrelated metadata (see tasks/current/task.md
# repair round, Codex finding 1). `preferred_name` is deliberately excluded:
# `_search_name` (and thus duplicate name-matching) is built from
# first_name/last_name only, never preferred_name.
_DUPLICATE_RELEVANT_FIELDS = frozenset(
    {"first_name", "last_name", "date_of_birth", "primary_phone", "secondary_phone", "email"}
)


def _search_name(first_name: str, last_name: str) -> str:
    return normalize_search_text(f"{first_name} {last_name}")


class PatientService:
    def __init__(self, db: Session) -> None:
        self._db = db
        self._repo = PatientRepository(db)
        self._counters = PatientNumberCounterRepository(db)
        self._duplicates = PatientDuplicateService(db)
        self._appointments = AppointmentRepository(db)
        self._tenants = TenantRepository(db)

    def _tenant_local_today(self, tenant_id: uuid.UUID) -> date:
        tenant = self._tenants.get_by_id(tenant_id)
        if tenant is None:
            raise NotFoundError()
        tz = resolve_timezone(tenant.timezone)
        return datetime.now(UTC).astimezone(tz).date()

    # --- Reads --------------------------------------------------------

    def get(self, context: TenantContext, patient_id: uuid.UUID) -> Patient:
        require_role(context, PATIENT_READ_ROLES)
        patient = self._repo.get_by_id(context.tenant_id, patient_id)
        if patient is None:
            raise NotFoundError()
        return patient

    def search(
        self,
        context: TenantContext,
        *,
        query: str | None,
        patient_number: str | None,
        phone: str | None,
        email: str | None,
        date_of_birth: date | None,
        status: PatientStatus | None,
        limit: int,
        offset: int,
    ) -> tuple[list[Patient], int]:
        require_role(context, PATIENT_READ_ROLES)
        normalized_query = normalize_search_text(query) if query else None
        return self._repo.list_by_tenant(
            context.tenant_id,
            query=normalized_query,
            patient_number=patient_number,
            phone=phone,
            email=email,
            date_of_birth=date_of_birth,
            status=status,
            limit=limit,
            offset=offset,
        )

    def list_appointments(
        self, context: TenantContext, patient_id: uuid.UUID, *, limit: int, offset: int
    ) -> tuple[list[Appointment], int]:
        """Administrative appointment history only - redaction of the
        contact snapshot is unchanged and reused from
        app.api.appointments._serialize (this method does not introduce a
        new redaction rule)."""
        require_role(context, PATIENT_READ_ROLES)
        patient = self._repo.get_by_id(context.tenant_id, patient_id)
        if patient is None:
            raise NotFoundError()
        return self._appointments.list_by_patient(
            context.tenant_id, patient_id, limit=limit, offset=offset
        )

    def preview_duplicates(
        self,
        context: TenantContext,
        *,
        first_name: str,
        last_name: str,
        primary_phone: str | None,
        secondary_phone: str | None,
        email: str | None,
        date_of_birth: date | None,
        exclude_patient_id: uuid.UUID | None = None,
    ) -> list[DuplicateCandidate]:
        require_role(context, PATIENT_READ_ROLES)
        return self._duplicates.find_candidates(
            context.tenant_id,
            first_name=first_name,
            last_name=last_name,
            primary_phone=primary_phone,
            secondary_phone=secondary_phone,
            email=email,
            date_of_birth=date_of_birth,
            exclude_patient_id=exclude_patient_id,
        )

    # --- Create ---------------------------------------------------------

    def create(
        self,
        context: TenantContext,
        *,
        first_name: str,
        last_name: str,
        middle_name: str | None,
        preferred_name: str | None,
        date_of_birth: date | None,
        administrative_sex: PatientAdministrativeSex | None,
        primary_phone: str | None,
        secondary_phone: str | None,
        email: str | None,
        address_line1: str | None,
        address_line2: str | None,
        city: str | None,
        postal_code: str | None,
        country_code: str | None,
        notes: str | None,
        duplicate_override: bool,
        override_reason: str | None,
        commit: bool = True,
    ) -> Patient:
        """`commit=False` (internal use only - see `app.seed`'s atomic
        reconciliation transaction) flushes the new row without committing
        and without emitting a SUCCESS audit event, leaving the caller's
        own transaction boundary in full control - never used by any
        production API route, which always keeps the default `commit=True`
        (unchanged, per-request commit-then-audit behavior)."""
        try:
            require_role(context, PATIENT_WRITE_ROLES)

            first_name = normalize_display_text(first_name)
            last_name = normalize_display_text(last_name)
            if not first_name or not last_name:
                raise ConflictError("First and last name are required.")

            # Minimal-record rule: name + at least one contact point or a
            # date of birth (see tasks/current/task.md "Minimal record").
            if not any([primary_phone, secondary_phone, email, date_of_birth]):
                raise PatientConflictError(
                    "A patient needs at least one contact point (phone or email) "
                    "or a date of birth.",
                    code="insufficient_patient_data",
                )

            if date_of_birth is not None:
                try:
                    validate_date_of_birth_not_future(
                        date_of_birth, today=self._tenant_local_today(context.tenant_id)
                    )
                except FutureDateOfBirthError as exc:
                    raise PatientConflictError(str(exc), code="invalid_date_of_birth") from exc

            candidates = self._duplicates.find_candidates(
                context.tenant_id,
                first_name=first_name,
                last_name=last_name,
                primary_phone=primary_phone,
                secondary_phone=secondary_phone,
                email=email,
                date_of_birth=date_of_birth,
            )
            strong = [c for c in candidates if c.score >= STRONG_THRESHOLD]
            if strong and not duplicate_override:
                raise PatientConflictError(
                    "A likely duplicate patient already exists in this clinic.",
                    code="patient_duplicate_warning",
                )
            if strong and duplicate_override:
                require_role(context, PATIENT_DUPLICATE_OVERRIDE_ROLES)
                if not override_reason or not override_reason.strip():
                    raise ConflictError(
                        "override_reason is required when overriding a duplicate warning."
                    )
        except (ForbiddenError, ConflictError, NotFoundError):
            self._audit(context, "patient.created", AuditOutcome.REJECTED)
            raise

        allocated = self._counters.allocate_next(context.tenant_id)
        patient = Patient(
            tenant_id=context.tenant_id,
            patient_number=format_patient_number(allocated),
            first_name=first_name,
            middle_name=normalize_display_text(middle_name) if middle_name else None,
            last_name=last_name,
            preferred_name=normalize_display_text(preferred_name) if preferred_name else None,
            date_of_birth=date_of_birth,
            administrative_sex=administrative_sex,
            primary_phone=primary_phone,
            secondary_phone=secondary_phone,
            email=email,
            address_line1=address_line1,
            address_line2=address_line2,
            city=city,
            postal_code=postal_code,
            country_code=normalize_country_code(country_code) if country_code else None,
            notes=notes,
            status=PatientStatus.ACTIVE,
            search_name_normalized=_search_name(first_name, last_name),
            created_by_user_id=context.user_id,
            version=1,
        )
        created = self._repo.create(patient)
        if not commit:
            return created
        self._db.commit()
        if strong and duplicate_override:
            self._audit(
                context, "patient.duplicate_override_used", AuditOutcome.SUCCESS, created.id
            )
        if candidates:
            self._audit(context, "patient.duplicate_detected", AuditOutcome.SUCCESS, created.id)
        self._audit(context, "patient.created", AuditOutcome.SUCCESS, created.id)
        return created

    # --- Update ---------------------------------------------------------

    def update(
        self,
        context: TenantContext,
        patient_id: uuid.UUID,
        expected_version: int,
        *,
        fields_set: AbstractSet[str],
        first_name: str | None,
        last_name: str | None,
        middle_name: str | None,
        preferred_name: str | None,
        date_of_birth: date | None,
        administrative_sex: PatientAdministrativeSex | None,
        primary_phone: str | None,
        secondary_phone: str | None,
        email: str | None,
        address_line1: str | None,
        address_line2: str | None,
        city: str | None,
        postal_code: str | None,
        country_code: str | None,
        notes: str | None,
        duplicate_override: bool = False,
        override_reason: str | None = None,
    ) -> Patient:
        existing = self._repo.get_by_id(context.tenant_id, patient_id)
        if existing is None:
            self._audit(context, "patient.updated", AuditOutcome.REJECTED, patient_id)
            raise NotFoundError()

        try:
            require_role(context, PATIENT_WRITE_ROLES)

            values: dict[str, object] = {}
            contact_fields_changed = False
            name_fields_changed = False

            if "first_name" in fields_set:
                if first_name is None or not first_name.strip():
                    raise ConflictError("first_name cannot be blank.")
                values["first_name"] = normalize_display_text(first_name)
                name_fields_changed = True
            if "last_name" in fields_set:
                if last_name is None or not last_name.strip():
                    raise ConflictError("last_name cannot be blank.")
                values["last_name"] = normalize_display_text(last_name)
                name_fields_changed = True
            if "middle_name" in fields_set:
                values["middle_name"] = normalize_display_text(middle_name) if middle_name else None
            if "preferred_name" in fields_set:
                values["preferred_name"] = (
                    normalize_display_text(preferred_name) if preferred_name else None
                )
            if "date_of_birth" in fields_set:
                if date_of_birth is not None:
                    try:
                        validate_date_of_birth_not_future(
                            date_of_birth, today=self._tenant_local_today(context.tenant_id)
                        )
                    except FutureDateOfBirthError as exc:
                        raise PatientConflictError(str(exc), code="invalid_date_of_birth") from exc
                values["date_of_birth"] = date_of_birth
            if "administrative_sex" in fields_set:
                values["administrative_sex"] = administrative_sex
            if "primary_phone" in fields_set:
                values["primary_phone"] = primary_phone
                contact_fields_changed = True
            if "secondary_phone" in fields_set:
                values["secondary_phone"] = secondary_phone
                contact_fields_changed = True
            if "email" in fields_set:
                values["email"] = email
                contact_fields_changed = True
            if "address_line1" in fields_set:
                values["address_line1"] = address_line1
                contact_fields_changed = True
            if "address_line2" in fields_set:
                values["address_line2"] = address_line2
                contact_fields_changed = True
            if "city" in fields_set:
                values["city"] = city
                contact_fields_changed = True
            if "postal_code" in fields_set:
                values["postal_code"] = postal_code
                contact_fields_changed = True
            if "country_code" in fields_set:
                values["country_code"] = (
                    normalize_country_code(country_code) if country_code else None
                )
                contact_fields_changed = True
            if "notes" in fields_set:
                values["notes"] = notes

            if name_fields_changed:
                new_first = str(values.get("first_name", existing.first_name))
                new_last = str(values.get("last_name", existing.last_name))
                values["search_name_normalized"] = _search_name(new_first, new_last)

            # Duplicate detection must re-run on update whenever a
            # duplicate-relevant field actually changes - using the FINAL
            # effective state (existing value for anything omitted, the
            # new/cleared value for anything in `fields_set`), never the
            # raw request payload alone (see repair-round Codex finding 1).
            # The patient being edited is explicitly excluded from its own
            # candidate set.
            strong_update_candidates: list[DuplicateCandidate] = []
            if fields_set & _DUPLICATE_RELEVANT_FIELDS:
                effective_first_name = str(values.get("first_name", existing.first_name))
                effective_last_name = str(values.get("last_name", existing.last_name))
                effective_dob: date | None = (
                    values["date_of_birth"]  # type: ignore[assignment]
                    if "date_of_birth" in values
                    else existing.date_of_birth
                )
                effective_primary_phone: str | None = (
                    values["primary_phone"]  # type: ignore[assignment]
                    if "primary_phone" in values
                    else existing.primary_phone
                )
                effective_secondary_phone: str | None = (
                    values["secondary_phone"]  # type: ignore[assignment]
                    if "secondary_phone" in values
                    else existing.secondary_phone
                )
                effective_email: str | None = (
                    values["email"]  # type: ignore[assignment]
                    if "email" in values
                    else existing.email
                )

                update_candidates = self._duplicates.find_candidates(
                    context.tenant_id,
                    first_name=effective_first_name,
                    last_name=effective_last_name,
                    primary_phone=effective_primary_phone,
                    secondary_phone=effective_secondary_phone,
                    email=effective_email,
                    date_of_birth=effective_dob,
                    exclude_patient_id=patient_id,
                )
                strong_update_candidates = [
                    c for c in update_candidates if c.score >= STRONG_THRESHOLD
                ]
                if strong_update_candidates and not duplicate_override:
                    raise PatientConflictError(
                        "A likely duplicate patient already exists in this clinic.",
                        code="patient_duplicate_warning",
                    )
                if strong_update_candidates and duplicate_override:
                    require_role(context, PATIENT_DUPLICATE_OVERRIDE_ROLES)
                    if not override_reason or not override_reason.strip():
                        raise ConflictError(
                            "override_reason is required when overriding a duplicate warning."
                        )
        except (ForbiddenError, ConflictError):
            self._audit(context, "patient.updated", AuditOutcome.REJECTED, patient_id)
            raise

        updated = self._repo.update_with_version(
            context.tenant_id,
            patient_id,
            expected_version,
            updated_by_user_id=context.user_id,
            values=values,
        )
        if updated is None:
            self._audit(context, "patient.updated", AuditOutcome.REJECTED, patient_id)
            raise PatientConflictError(
                "This patient was modified by someone else. Reload and try again.",
                code="stale_version",
            )

        self._db.commit()
        if strong_update_candidates and duplicate_override:
            self._audit(
                context, "patient.duplicate_override_used", AuditOutcome.SUCCESS, updated.id
            )
        if contact_fields_changed:
            self._audit(context, "patient.contact_updated", AuditOutcome.SUCCESS, updated.id)
        self._audit(context, "patient.updated", AuditOutcome.SUCCESS, updated.id)
        return updated

    # --- Lifecycle --------------------------------------------------------

    def archive(
        self,
        context: TenantContext,
        patient_id: uuid.UUID,
        expected_version: int,
        *,
        archive_reason: str | None,
    ) -> Patient:
        existing = self._repo.get_by_id(context.tenant_id, patient_id)
        if existing is None:
            self._audit(context, "patient.archived", AuditOutcome.REJECTED, patient_id)
            raise NotFoundError()

        try:
            require_role(context, PATIENT_LIFECYCLE_ROLES)
            if archive_reason is not None and len(archive_reason) > MAX_ARCHIVE_REASON_LENGTH:
                raise ConflictError("archive_reason is too long.")
            # No-op/invalid transition: an already-archived patient cannot
            # be archived again - a controlled 409, never a silent success
            # that would emit a misleading audit event and churn `version`
            # (see repair-round Codex finding 3).
            if existing.status != PatientStatus.ACTIVE:
                raise PatientConflictError(
                    "This patient is already archived.",
                    code="invalid_status_transition",
                )
        except (ForbiddenError, ConflictError):
            self._audit(context, "patient.archived", AuditOutcome.REJECTED, patient_id)
            raise

        updated = self._repo.update_with_version(
            context.tenant_id,
            patient_id,
            expected_version,
            updated_by_user_id=context.user_id,
            values={
                "status": PatientStatus.ARCHIVED,
                "archived_at": datetime.now(UTC),
                "archive_reason": archive_reason,
            },
        )
        if updated is None:
            self._audit(context, "patient.archived", AuditOutcome.REJECTED, patient_id)
            raise PatientConflictError(
                "This patient was modified by someone else. Reload and try again.",
                code="stale_version",
            )

        self._db.commit()
        self._audit(context, "patient.archived", AuditOutcome.SUCCESS, updated.id)
        return updated

    def reactivate(
        self, context: TenantContext, patient_id: uuid.UUID, expected_version: int
    ) -> Patient:
        existing = self._repo.get_by_id(context.tenant_id, patient_id)
        if existing is None:
            self._audit(context, "patient.reactivated", AuditOutcome.REJECTED, patient_id)
            raise NotFoundError()

        try:
            require_role(context, PATIENT_LIFECYCLE_ROLES)
            # No-op/invalid transition: an already-active patient cannot
            # be reactivated again - see `archive`'s identical rationale
            # above (repair-round Codex finding 3).
            if existing.status != PatientStatus.ARCHIVED:
                raise PatientConflictError(
                    "This patient is already active.",
                    code="invalid_status_transition",
                )
        except (ForbiddenError, ConflictError):
            self._audit(context, "patient.reactivated", AuditOutcome.REJECTED, patient_id)
            raise

        updated = self._repo.update_with_version(
            context.tenant_id,
            patient_id,
            expected_version,
            updated_by_user_id=context.user_id,
            values={
                "status": PatientStatus.ACTIVE,
                "archived_at": None,
                "archive_reason": None,
            },
        )
        if updated is None:
            self._audit(context, "patient.reactivated", AuditOutcome.REJECTED, patient_id)
            raise PatientConflictError(
                "This patient was modified by someone else. Reload and try again.",
                code="stale_version",
            )

        self._db.commit()
        self._audit(context, "patient.reactivated", AuditOutcome.SUCCESS, updated.id)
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
