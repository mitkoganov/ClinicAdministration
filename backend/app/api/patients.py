import uuid
from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.authorization import PATIENT_CONTACT_VISIBLE_ROLES
from app.core.config import Settings, get_settings
from app.core.csrf import require_csrf
from app.core.identifier_masking import mask_identifier
from app.core.tenant_context import TenantContext, get_tenant_context
from app.db.session import get_db
from app.models.patient import Patient, PatientStatus
from app.repositories.patient_identifier import PatientIdentifierRepository
from app.schemas.calendar import AppointmentList
from app.schemas.patient import (
    DuplicateCandidateRead,
    DuplicateCheckRequest,
    DuplicateCheckResponse,
    PatientArchiveRequest,
    PatientCreate,
    PatientDetailRead,
    PatientIdentifierCreate,
    PatientIdentifierMaskedRead,
    PatientIdentifierReplaceRequest,
    PatientList,
    PatientReactivateRequest,
    PatientRestrictedRead,
    PatientUpdate,
)
from app.services.patient_duplicate_service import DuplicateCandidate
from app.services.patient_identifier_service import PatientIdentifierService
from app.services.patient_service import PatientService

router = APIRouter(prefix="/api/v1/patients", tags=["patients"])

_PatientResponse = PatientDetailRead | PatientRestrictedRead


def _serialize(
    context: TenantContext,
    patient: Patient,
    identifiers: list[PatientIdentifierMaskedRead] | None = None,
) -> _PatientResponse:
    """The single chokepoint every patient response goes through - contact
    visibility (phone/email/address) depends ONLY on
    `PATIENT_CONTACT_VISIBLE_ROLES`, mirroring
    app.api.appointments._serialize exactly. No route may call
    `PatientDetailRead.model_validate(...)` directly. `identifiers`
    defaults to an empty list (never fetched for the list endpoint, to
    avoid an N+1 query per row) - every single-patient route passes the
    real, tenant-scoped, active identifier list explicitly."""
    response: _PatientResponse
    if context.role in PATIENT_CONTACT_VISIBLE_ROLES:
        response = PatientDetailRead.model_validate(patient)
    else:
        response = PatientRestrictedRead.model_validate(patient)
    response.identifiers = identifiers or []
    return response


def _masked_identifiers(
    db: Session, tenant_id: uuid.UUID, patient_id: uuid.UUID
) -> list[PatientIdentifierMaskedRead]:
    rows = PatientIdentifierRepository(db).list_active_by_patient(tenant_id, patient_id)
    return [PatientIdentifierMaskedRead.model_validate(row) for row in rows]


def _mask_email(email: str) -> str:
    if "@" not in email:
        return mask_identifier(email)
    local, domain = email.split("@", 1)
    masked_local = f"{local[0]}***" if local else "***"
    parts = domain.rsplit(".", 1)
    masked_domain = f"***.{parts[-1]}" if len(parts) > 1 else "***"
    return f"{masked_local}@{masked_domain}"


def _serialize_candidate(
    context: TenantContext, candidate: DuplicateCandidate
) -> DuplicateCandidateRead:
    contact_visible = context.role in PATIENT_CONTACT_VISIBLE_ROLES
    patient = candidate.patient
    display_name = patient.preferred_name or f"{patient.first_name} {patient.last_name}"
    return DuplicateCandidateRead(
        patient_id=patient.id,
        patient_number=patient.patient_number,
        display_name=display_name,
        date_of_birth=patient.date_of_birth if contact_visible else None,
        masked_phone=(
            mask_identifier(patient.primary_phone)
            if contact_visible and patient.primary_phone
            else None
        ),
        masked_email=(_mask_email(patient.email) if contact_visible and patient.email else None),
        match_reasons=list(candidate.reasons),
        confidence_score=candidate.score,
        status=patient.status,
    )


@router.get("", response_model=PatientList)
def list_patients(
    query: str | None = Query(default=None, min_length=2, max_length=200),
    patient_number: str | None = Query(default=None),
    phone: str | None = Query(default=None),
    email: str | None = Query(default=None),
    date_of_birth: date | None = Query(default=None),
    status_filter: PatientStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> PatientList:
    items, total = PatientService(db).search(
        context,
        query=query,
        patient_number=patient_number,
        phone=phone,
        email=email,
        date_of_birth=date_of_birth,
        status=status_filter,
        limit=limit,
        offset=offset,
    )
    return PatientList(
        items=[_serialize(context, item) for item in items], total=total, limit=limit, offset=offset
    )


@router.post("", response_model=_PatientResponse, dependencies=[Depends(require_csrf)])
def create_patient(
    payload: PatientCreate,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> _PatientResponse:
    patient = PatientService(db).create(
        context,
        first_name=payload.first_name,
        last_name=payload.last_name,
        middle_name=payload.middle_name,
        preferred_name=payload.preferred_name,
        date_of_birth=payload.date_of_birth,
        administrative_sex=payload.administrative_sex,
        primary_phone=payload.primary_phone,
        secondary_phone=payload.secondary_phone,
        email=payload.email,
        address_line1=payload.address_line1,
        address_line2=payload.address_line2,
        city=payload.city,
        postal_code=payload.postal_code,
        country_code=payload.country_code,
        notes=payload.notes,
        duplicate_override=payload.duplicate_override,
        override_reason=payload.override_reason,
    )
    return _serialize(context, patient, _masked_identifiers(db, context.tenant_id, patient.id))


@router.post("/duplicate-check", response_model=DuplicateCheckResponse)
def check_duplicates(
    payload: DuplicateCheckRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> DuplicateCheckResponse:
    candidates = PatientService(db).preview_duplicates(
        context,
        first_name=payload.first_name,
        last_name=payload.last_name,
        primary_phone=payload.primary_phone,
        secondary_phone=payload.secondary_phone,
        email=payload.email,
        date_of_birth=payload.date_of_birth,
    )
    return DuplicateCheckResponse(candidates=[_serialize_candidate(context, c) for c in candidates])


@router.get("/{patient_id}", response_model=_PatientResponse)
def get_patient(
    patient_id: uuid.UUID,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> _PatientResponse:
    patient = PatientService(db).get(context, patient_id)
    return _serialize(context, patient, _masked_identifiers(db, context.tenant_id, patient_id))


@router.patch(
    "/{patient_id}", response_model=_PatientResponse, dependencies=[Depends(require_csrf)]
)
def update_patient(
    patient_id: uuid.UUID,
    payload: PatientUpdate,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> _PatientResponse:
    fields_set = payload.model_fields_set - {
        "expected_version",
        "duplicate_override",
        "override_reason",
    }
    updated = PatientService(db).update(
        context,
        patient_id,
        payload.expected_version,
        fields_set=fields_set,
        first_name=payload.first_name,
        last_name=payload.last_name,
        middle_name=payload.middle_name,
        preferred_name=payload.preferred_name,
        date_of_birth=payload.date_of_birth,
        administrative_sex=payload.administrative_sex,
        primary_phone=payload.primary_phone,
        secondary_phone=payload.secondary_phone,
        email=payload.email,
        address_line1=payload.address_line1,
        address_line2=payload.address_line2,
        city=payload.city,
        postal_code=payload.postal_code,
        country_code=payload.country_code,
        notes=payload.notes,
        duplicate_override=payload.duplicate_override,
        override_reason=payload.override_reason,
    )
    return _serialize(context, updated, _masked_identifiers(db, context.tenant_id, patient_id))


@router.post(
    "/{patient_id}/archive", response_model=_PatientResponse, dependencies=[Depends(require_csrf)]
)
def archive_patient(
    patient_id: uuid.UUID,
    payload: PatientArchiveRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> _PatientResponse:
    patient = PatientService(db).archive(
        context, patient_id, payload.expected_version, archive_reason=payload.archive_reason
    )
    return _serialize(context, patient, _masked_identifiers(db, context.tenant_id, patient_id))


@router.post(
    "/{patient_id}/reactivate",
    response_model=_PatientResponse,
    dependencies=[Depends(require_csrf)],
)
def reactivate_patient(
    patient_id: uuid.UUID,
    payload: PatientReactivateRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> _PatientResponse:
    patient = PatientService(db).reactivate(context, patient_id, payload.expected_version)
    return _serialize(context, patient, _masked_identifiers(db, context.tenant_id, patient_id))


@router.get("/{patient_id}/appointments", response_model=AppointmentList)
def get_patient_appointments(
    patient_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> AppointmentList:
    # Reuses app.api.appointments._serialize's exact redaction rule -
    # this endpoint introduces no new redaction policy (see
    # tasks/current/task.md "Patient appointment history").
    from app.api.appointments import _serialize as serialize_appointment

    items, total = PatientService(db).list_appointments(
        context, patient_id, limit=limit, offset=offset
    )
    return AppointmentList(
        items=[serialize_appointment(context, item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/{patient_id}/identifiers",
    response_model=PatientIdentifierMaskedRead,
    dependencies=[Depends(require_csrf)],
)
def add_patient_identifier(
    patient_id: uuid.UUID,
    payload: PatientIdentifierCreate,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PatientIdentifierMaskedRead:
    identifier = PatientIdentifierService(db, settings).add_identifier(
        context,
        patient_id,
        payload.expected_version,
        identifier_type=payload.identifier_type,
        raw_value=payload.value,
        issuing_country=payload.issuing_country,
    )
    return PatientIdentifierMaskedRead.model_validate(identifier)


@router.post(
    "/{patient_id}/identifiers/{identifier_id}/replace",
    response_model=PatientIdentifierMaskedRead,
    dependencies=[Depends(require_csrf)],
)
def replace_patient_identifier(
    patient_id: uuid.UUID,
    identifier_id: uuid.UUID,
    payload: PatientIdentifierReplaceRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PatientIdentifierMaskedRead:
    identifier = PatientIdentifierService(db, settings).replace_identifier(
        context, patient_id, identifier_id, payload.expected_version, raw_value=payload.value
    )
    return PatientIdentifierMaskedRead.model_validate(identifier)
