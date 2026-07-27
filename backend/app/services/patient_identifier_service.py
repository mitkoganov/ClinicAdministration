import uuid

from sqlalchemy.orm import Session

from app.core.audit import AuditEvent, AuditOutcome, emit_audit_event
from app.core.authorization import PATIENT_IDENTIFIER_WRITE_ROLES, require_role
from app.core.config import Settings, resolve_patient_identifier_keys
from app.core.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    PatientConflictError,
    PatientIdentifierDecryptionFailedError,
    PatientIdentifierUnavailableError,
)
from app.core.identifier_encryption import (
    IdentifierDecryptionError,
    IdentifierEncryptionError,
    decrypt_identifier,
    encrypt_identifier,
)
from app.core.identifier_hmac import compute_lookup_hash
from app.core.identifier_masking import mask_identifier
from app.core.national_identifiers import (
    InvalidEgnError,
    InvalidLnchError,
    normalize_national_identifier,
    validate_egn,
    validate_lnch,
)
from app.core.tenant_context import TenantContext
from app.models.patient_identifier import (
    PatientIdentifier,
    PatientIdentifierStatus,
    PatientIdentifierType,
)
from app.repositories.patient import PatientRepository
from app.repositories.patient_identifier import PatientIdentifierRepository

_RESOURCE_TYPE = "patient_identifier"


def _aad(tenant_id: uuid.UUID, identifier_type: PatientIdentifierType) -> bytes:
    return f"patient-identifier|{tenant_id}|{identifier_type.value}".encode()


class PatientIdentifierService:
    def __init__(self, db: Session, settings: Settings) -> None:
        self._db = db
        self._settings = settings
        self._patients = PatientRepository(db)
        self._identifiers = PatientIdentifierRepository(db)

    def _keys(self) -> tuple[bytes, int, bytes]:
        try:
            return resolve_patient_identifier_keys(self._settings)
        except Exception as exc:
            raise PatientIdentifierUnavailableError() from exc

    def _normalize_and_validate(
        self, identifier_type: PatientIdentifierType, raw_value: str
    ) -> str:
        normalized = normalize_national_identifier(raw_value)
        if identifier_type == PatientIdentifierType.EGN:
            try:
                validate_egn(normalized)
            except InvalidEgnError as exc:
                raise PatientConflictError(str(exc), code="invalid_national_identifier") from exc
        elif identifier_type == PatientIdentifierType.LNCH:
            try:
                validate_lnch(normalized)
            except InvalidLnchError as exc:
                raise PatientConflictError(str(exc), code="invalid_national_identifier") from exc
        else:
            if not normalized or len(normalized) > 64:
                raise PatientConflictError(
                    "Identifier must be between 1 and 64 characters.",
                    code="invalid_national_identifier",
                )
        return normalized

    def add_identifier(
        self,
        context: TenantContext,
        patient_id: uuid.UUID,
        expected_version: int,
        *,
        identifier_type: PatientIdentifierType,
        raw_value: str,
        issuing_country: str | None,
    ) -> PatientIdentifier:
        try:
            require_role(context, PATIENT_IDENTIFIER_WRITE_ROLES)

            patient = self._patients.get_by_id(context.tenant_id, patient_id)
            if patient is None:
                raise NotFoundError()

            normalized = self._normalize_and_validate(identifier_type, raw_value)
            encryption_key, key_id, hmac_key = self._keys()
            lookup_hash = compute_lookup_hash(
                key=hmac_key,
                tenant_id=context.tenant_id,
                identifier_type=identifier_type.value,
                normalized_value=normalized,
            )
            if self._identifiers.exists_by_lookup_hash(context.tenant_id, lookup_hash):
                raise PatientConflictError(
                    "An active identifier with this value already exists in this clinic.",
                    code="patient_identifier_conflict",
                )

            try:
                ciphertext = encrypt_identifier(
                    normalized,
                    key=encryption_key,
                    key_id=key_id,
                    aad=_aad(context.tenant_id, identifier_type),
                )
            except IdentifierEncryptionError as exc:
                raise PatientIdentifierUnavailableError() from exc

            identifier = PatientIdentifier(
                tenant_id=context.tenant_id,
                patient_id=patient_id,
                identifier_type=identifier_type,
                ciphertext=ciphertext,
                lookup_hash=lookup_hash,
                masked_suffix=mask_identifier(normalized),
                issuing_country=issuing_country,
                status=PatientIdentifierStatus.ACTIVE,
                created_by_user_id=context.user_id,
            )
        except (ForbiddenError, ConflictError, NotFoundError, PatientIdentifierUnavailableError):
            self._audit(context, "patient.identifier_added", AuditOutcome.REJECTED, patient_id)
            raise

        created = self._identifiers.create(identifier)
        # Optimistic-lock the PARENT patient row too - adding an identifier
        # is a patient-level mutation for concurrency purposes (see
        # tasks/current/task.md "Identifier management").
        bumped = self._patients.update_with_version(
            context.tenant_id,
            patient_id,
            expected_version,
            updated_by_user_id=context.user_id,
            values={},
        )
        if bumped is None:
            self._db.rollback()
            self._audit(context, "patient.identifier_added", AuditOutcome.REJECTED, patient_id)
            raise PatientConflictError(
                "This patient was modified by someone else. Reload and try again.",
                code="stale_version",
            )

        self._db.commit()
        self._audit(
            context, "patient.identifier_added", AuditOutcome.SUCCESS, patient_id, created.id
        )
        return created

    def replace_identifier(
        self,
        context: TenantContext,
        patient_id: uuid.UUID,
        identifier_id: uuid.UUID,
        expected_version: int,
        *,
        raw_value: str,
    ) -> PatientIdentifier:
        try:
            require_role(context, PATIENT_IDENTIFIER_WRITE_ROLES)

            patient = self._patients.get_by_id(context.tenant_id, patient_id)
            if patient is None:
                raise NotFoundError()

            existing = self._identifiers.get_by_id(context.tenant_id, identifier_id)
            if existing is None or existing.patient_id != patient_id:
                raise NotFoundError()
            if existing.status != PatientIdentifierStatus.ACTIVE:
                raise ConflictError("This identifier has already been replaced.")

            normalized = self._normalize_and_validate(existing.identifier_type, raw_value)
            encryption_key, key_id, hmac_key = self._keys()
            lookup_hash = compute_lookup_hash(
                key=hmac_key,
                tenant_id=context.tenant_id,
                identifier_type=existing.identifier_type.value,
                normalized_value=normalized,
            )
            if lookup_hash != existing.lookup_hash and self._identifiers.exists_by_lookup_hash(
                context.tenant_id, lookup_hash
            ):
                raise PatientConflictError(
                    "An active identifier with this value already exists in this clinic.",
                    code="patient_identifier_conflict",
                )

            try:
                ciphertext = encrypt_identifier(
                    normalized,
                    key=encryption_key,
                    key_id=key_id,
                    aad=_aad(context.tenant_id, existing.identifier_type),
                )
            except IdentifierEncryptionError as exc:
                raise PatientIdentifierUnavailableError() from exc

            replacement = PatientIdentifier(
                tenant_id=context.tenant_id,
                patient_id=patient_id,
                identifier_type=existing.identifier_type,
                ciphertext=ciphertext,
                lookup_hash=lookup_hash,
                masked_suffix=mask_identifier(normalized),
                issuing_country=existing.issuing_country,
                status=PatientIdentifierStatus.ACTIVE,
                created_by_user_id=context.user_id,
            )
        except (ForbiddenError, ConflictError, NotFoundError, PatientIdentifierUnavailableError):
            self._audit(context, "patient.identifier_replaced", AuditOutcome.REJECTED, patient_id)
            raise

        self._identifiers.mark_superseded(existing)
        created = self._identifiers.create(replacement)
        bumped = self._patients.update_with_version(
            context.tenant_id,
            patient_id,
            expected_version,
            updated_by_user_id=context.user_id,
            values={},
        )
        if bumped is None:
            self._db.rollback()
            self._audit(context, "patient.identifier_replaced", AuditOutcome.REJECTED, patient_id)
            raise PatientConflictError(
                "This patient was modified by someone else. Reload and try again.",
                code="stale_version",
            )

        self._db.commit()
        self._audit(
            context, "patient.identifier_replaced", AuditOutcome.SUCCESS, patient_id, created.id
        )
        return created

    def list_masked(self, tenant_id: uuid.UUID, patient_id: uuid.UUID) -> list[PatientIdentifier]:
        return self._identifiers.list_active_by_patient(tenant_id, patient_id)

    def decrypt_for_internal_use(self, identifier: PatientIdentifier) -> str:
        """Not reachable from any API route in this foundation slice - no
        plaintext-reveal endpoint exists (see task.md "Identifier
        masking"). Exists only so the encryption roundtrip has a real,
        tested internal caller; kept deliberately separate from any
        response-serialization path."""
        encryption_key, _key_id, _hmac_key = self._keys()

        def _resolve(_key_id_arg: int) -> bytes:
            return encryption_key

        try:
            return decrypt_identifier(
                identifier.ciphertext,
                key_resolver=_resolve,
                aad=_aad(identifier.tenant_id, identifier.identifier_type),
            )
        except IdentifierDecryptionError as exc:
            raise PatientIdentifierDecryptionFailedError(str(exc)) from exc

    def _audit(
        self,
        context: TenantContext,
        event_type: str,
        outcome: AuditOutcome,
        patient_id: uuid.UUID,
        identifier_id: uuid.UUID | None = None,
    ) -> None:
        emit_audit_event(
            AuditEvent(
                event_type=event_type,
                actor_user_id=context.user_id,
                target_resource_type=_RESOURCE_TYPE,
                outcome=outcome,
                tenant_id=context.tenant_id,
                target_resource_id=identifier_id or patient_id,
            )
        )
