import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.csrf import require_csrf
from app.core.tenant_context import TenantContext, get_tenant_context
from app.db.session import get_db
from app.schemas.notifications import (
    PatientCommunicationPreferenceRead,
    PatientCommunicationPreferenceUpdate,
)
from app.services.patient_communication_preference_service import (
    PatientCommunicationPreferenceService,
)

router = APIRouter(
    prefix="/api/v1/patients/{patient_id}/communication-preferences", tags=["notifications"]
)


@router.get("", response_model=PatientCommunicationPreferenceRead)
def get_communication_preferences(
    patient_id: uuid.UUID,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> PatientCommunicationPreferenceRead:
    preference = PatientCommunicationPreferenceService(db).get_or_create(context, patient_id)
    return PatientCommunicationPreferenceRead.model_validate(preference)


@router.patch(
    "", response_model=PatientCommunicationPreferenceRead, dependencies=[Depends(require_csrf)]
)
def update_communication_preferences(
    patient_id: uuid.UUID,
    payload: PatientCommunicationPreferenceUpdate,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> PatientCommunicationPreferenceRead:
    updated = PatientCommunicationPreferenceService(db).update(
        context, patient_id, payload.expected_version, values=payload.to_values()
    )
    return PatientCommunicationPreferenceRead.model_validate(updated)
