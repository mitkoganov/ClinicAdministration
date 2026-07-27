import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.patient import PatientAdministrativeSex, PatientStatus
from app.models.patient_identifier import PatientIdentifierStatus, PatientIdentifierType

# --- Identifiers --------------------------------------------------------


class PatientIdentifierMaskedRead(BaseModel):
    """Never carries `ciphertext`/`lookup_hash` as attributes at all - not
    merely excluded at serialization time (see tasks/current/task.md
    "Field-level visibility")."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    identifier_type: PatientIdentifierType
    masked_suffix: str
    issuing_country: str | None
    status: PatientIdentifierStatus
    created_at: datetime


class PatientIdentifierCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    identifier_type: PatientIdentifierType
    value: str = Field(min_length=1, max_length=64)
    issuing_country: str | None = Field(default=None, min_length=2, max_length=2)

    @model_validator(mode="after")
    def _require_issuing_country_for_foreign(self) -> "PatientIdentifierCreate":
        if self.identifier_type == PatientIdentifierType.FOREIGN and not self.issuing_country:
            raise ValueError("issuing_country is required for a FOREIGN identifier.")
        return self


class PatientIdentifierReplaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    value: str = Field(min_length=1, max_length=64)


# --- Duplicate detection -------------------------------------------------


class DuplicateCandidateRead(BaseModel):
    patient_id: uuid.UUID
    patient_number: str
    display_name: str
    date_of_birth: date | None
    masked_phone: str | None
    masked_email: str | None
    match_reasons: list[str]
    confidence_score: int
    status: PatientStatus


class DuplicateCheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    first_name: str = Field(min_length=1, max_length=200)
    last_name: str = Field(min_length=1, max_length=200)
    primary_phone: str | None = None
    secondary_phone: str | None = None
    email: str | None = None
    date_of_birth: date | None = None


class DuplicateCheckResponse(BaseModel):
    candidates: list[DuplicateCandidateRead]


# --- Patients -------------------------------------------------------------


class PatientDetailRead(BaseModel):
    """Full view - only served to PATIENT_CONTACT_VISIBLE_ROLES (see
    app.api.patients._serialize). Never includes identifier ciphertext/
    lookup_hash - only PatientIdentifierMaskedRead entries."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    patient_number: str
    first_name: str
    middle_name: str | None
    last_name: str
    preferred_name: str | None
    date_of_birth: date | None
    administrative_sex: PatientAdministrativeSex | None
    primary_phone: str | None
    secondary_phone: str | None
    email: str | None
    address_line1: str | None
    address_line2: str | None
    city: str | None
    postal_code: str | None
    country_code: str | None
    notes: str | None
    status: PatientStatus
    archived_at: datetime | None
    archive_reason: str | None
    duplicate_of_patient_id: uuid.UUID | None
    version: int
    created_at: datetime
    updated_at: datetime
    identifiers: list[PatientIdentifierMaskedRead] = Field(default_factory=list)


class PatientRestrictedRead(BaseModel):
    """Redacted view for a caller with read access but no contact
    visibility (AUDITOR) - phone/email/address are OMITTED entirely, not
    null-filled, mirroring AppointmentSummaryRead's redaction shape."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    patient_number: str
    first_name: str
    middle_name: str | None
    last_name: str
    preferred_name: str | None
    date_of_birth: date | None
    administrative_sex: PatientAdministrativeSex | None
    status: PatientStatus
    archived_at: datetime | None
    duplicate_of_patient_id: uuid.UUID | None
    version: int
    created_at: datetime
    updated_at: datetime
    identifiers: list[PatientIdentifierMaskedRead] = Field(default_factory=list)


_PatientResponse = PatientDetailRead | PatientRestrictedRead


class PatientList(BaseModel):
    items: list[_PatientResponse]
    total: int
    limit: int
    offset: int


class PatientCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    first_name: str = Field(min_length=1, max_length=200)
    last_name: str = Field(min_length=1, max_length=200)
    middle_name: str | None = Field(default=None, max_length=200)
    preferred_name: str | None = Field(default=None, max_length=200)
    date_of_birth: date | None = None
    administrative_sex: PatientAdministrativeSex | None = None
    primary_phone: str | None = None
    secondary_phone: str | None = None
    email: str | None = Field(default=None, max_length=320)
    address_line1: str | None = Field(default=None, max_length=200)
    address_line2: str | None = Field(default=None, max_length=200)
    city: str | None = Field(default=None, max_length=120)
    postal_code: str | None = Field(default=None, max_length=20)
    country_code: str | None = Field(default=None, min_length=2, max_length=2)
    notes: str | None = Field(default=None, max_length=1000)
    duplicate_override: bool = False
    override_reason: str | None = Field(default=None, max_length=300)


class PatientUpdate(BaseModel):
    """Omitted-vs-explicit-null via `model_fields_set` (checked by
    PatientService.update, not this schema) - the same design proven by
    AppointmentMetadataUpdate. `first_name`/`last_name` are the identity-
    required exception: an explicit `null` for either is a validation
    error, not a clear request."""

    model_config = ConfigDict(extra="forbid")

    expected_version: int
    first_name: str | None = Field(default=None, min_length=1, max_length=200)
    last_name: str | None = Field(default=None, min_length=1, max_length=200)
    middle_name: str | None = Field(default=None, max_length=200)
    preferred_name: str | None = Field(default=None, max_length=200)
    date_of_birth: date | None = None
    administrative_sex: PatientAdministrativeSex | None = None
    primary_phone: str | None = None
    secondary_phone: str | None = None
    email: str | None = Field(default=None, max_length=320)
    address_line1: str | None = Field(default=None, max_length=200)
    address_line2: str | None = Field(default=None, max_length=200)
    city: str | None = Field(default=None, max_length=120)
    postal_code: str | None = Field(default=None, max_length=20)
    country_code: str | None = Field(default=None, min_length=2, max_length=2)
    notes: str | None = Field(default=None, max_length=1000)
    # Same duplicate-override contract as PatientCreate - see
    # tasks/current/task.md "Duplicate override" and PatientService.update.
    duplicate_override: bool = False
    override_reason: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def _reject_null_required_names(self) -> "PatientUpdate":
        if "first_name" in self.model_fields_set and self.first_name is None:
            raise ValueError("first_name cannot be cleared (it is required, not nullable).")
        if "last_name" in self.model_fields_set and self.last_name is None:
            raise ValueError("last_name cannot be cleared (it is required, not nullable).")
        return self

    @model_validator(mode="after")
    def _require_at_least_one_field(self) -> "PatientUpdate":
        control_fields = {"expected_version", "duplicate_override", "override_reason"}
        if not (self.model_fields_set - control_fields):
            raise ValueError("At least one field must be provided.")
        return self


class PatientArchiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    archive_reason: str | None = Field(default=None, max_length=300)


class PatientReactivateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
