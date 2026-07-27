import base64

import pytest
from pydantic import ValidationError

from app.core.config import PatientIdentifierKeyError, Settings, resolve_patient_identifier_keys

_REAL_KEY = base64.b64encode(b"\x01" * 32).decode("ascii")


def test_default_key_allowed_in_development():
    settings = Settings(environment="development")
    key, key_id, hmac_key = resolve_patient_identifier_keys(settings)
    assert len(key) == 32
    assert len(hmac_key) == 32
    assert key_id == 1


def test_default_key_allowed_in_test_environment():
    settings = Settings(environment="test")
    resolve_patient_identifier_keys(settings)  # must not raise


def test_default_key_rejected_outside_development():
    settings = Settings(environment="production")
    with pytest.raises(PatientIdentifierKeyError):
        resolve_patient_identifier_keys(settings)


def test_real_key_accepted_in_production():
    settings = Settings(
        environment="production",
        patient_identifier_encryption_key=_REAL_KEY,
        patient_identifier_lookup_hmac_key=_REAL_KEY,
    )
    resolve_patient_identifier_keys(settings)  # must not raise


def test_rejects_wrong_length_key():
    with pytest.raises(ValidationError):
        Settings(patient_identifier_encryption_key=base64.b64encode(b"short").decode("ascii"))
