import uuid

from sqlalchemy.orm import Session

from app.core.audit import AuditEvent, AuditOutcome, emit_audit_event
from app.core.authorization import (
    NOTIFICATION_PREFERENCE_WRITE_ROLES,
    PATIENT_READ_ROLES,
    require_role,
)
from app.core.errors import ForbiddenError, NotFoundError, NotificationConflictError
from app.core.tenant_context import TenantContext
from app.models.patient_communication_preference import PatientCommunicationPreference
from app.repositories.patient import PatientRepository
from app.repositories.patient_communication_preference import (
    PatientCommunicationPreferenceRepository,
)

_RESOURCE_TYPE = "patient_communication_preference"


class PatientCommunicationPreferenceService:
    """A TRANSACTIONAL communication preference record, never a
    marketing-consent system (see app.models.patient_communication_
    preference's docstring) - this service never exposes a subscribe/
    unsubscribe-to-marketing concept, because none exists."""

    def __init__(self, db: Session) -> None:
        self._db = db
        self._patients = PatientRepository(db)
        self._preferences = PatientCommunicationPreferenceRepository(db)

    def get_or_create(
        self, context: TenantContext, patient_id: uuid.UUID
    ) -> PatientCommunicationPreference:
        require_role(context, PATIENT_READ_ROLES)
        patient = self._patients.get_by_id(context.tenant_id, patient_id)
        if patient is None:
            raise NotFoundError()
        return self._preferences.get_or_create_default(context.tenant_id, patient_id)

    def update(
        self,
        context: TenantContext,
        patient_id: uuid.UUID,
        expected_version: int,
        *,
        values: dict[str, object],
    ) -> PatientCommunicationPreference:
        try:
            require_role(context, NOTIFICATION_PREFERENCE_WRITE_ROLES)
            patient = self._patients.get_by_id(context.tenant_id, patient_id)
            if patient is None:
                raise NotFoundError()
            # Ensure a row exists before attempting the versioned update -
            # a patient created before this task's migration (or before
            # any preference was ever explicitly set) still gets a real
            # row here rather than a spurious 404/409.
            self._preferences.get_or_create_default(context.tenant_id, patient_id)
        except (ForbiddenError, NotFoundError):
            self._audit(context, AuditOutcome.REJECTED, patient_id)
            raise

        updated = self._preferences.update_with_version(
            context.tenant_id,
            patient_id,
            expected_version,
            updated_by_user_id=context.user_id,
            values=values,
        )
        if updated is None:
            self._audit(context, AuditOutcome.REJECTED, patient_id)
            raise NotificationConflictError(
                "These preferences were modified by someone else. Reload and try again.",
                code="stale_version",
            )

        self._db.commit()
        self._audit(context, AuditOutcome.SUCCESS, patient_id)
        return updated

    def _audit(self, context: TenantContext, outcome: AuditOutcome, patient_id: uuid.UUID) -> None:
        emit_audit_event(
            AuditEvent(
                event_type="notification.preference_updated",
                actor_user_id=context.user_id,
                target_resource_type=_RESOURCE_TYPE,
                outcome=outcome,
                tenant_id=context.tenant_id,
                target_resource_id=patient_id,
            )
        )
