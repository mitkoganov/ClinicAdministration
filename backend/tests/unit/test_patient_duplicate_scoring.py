import uuid
from datetime import date

from app.models.patient import Patient, PatientStatus
from app.services.patient_duplicate_service import (
    PROBABLE_THRESHOLD,
    STRONG_THRESHOLD,
    score_candidate,
)


def _patient(**overrides):
    defaults = dict(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        patient_number="P-000001",
        first_name="Ivan",
        last_name="Ivanov",
        status=PatientStatus.ACTIVE,
        search_name_normalized="ivan ivanov",
        primary_phone=None,
        secondary_phone=None,
        email=None,
        date_of_birth=None,
        created_by_user_id=uuid.uuid4(),
        version=1,
    )
    defaults.update(overrides)
    return Patient(**defaults)


def test_no_signals_zero_score():
    candidate = _patient()
    score, reasons = score_candidate(
        candidate,
        search_name_normalized="georgi petrov",
        primary_phone=None,
        secondary_phone=None,
        email=None,
        date_of_birth=None,
    )
    assert score == 0
    assert reasons == ()


def test_name_and_dob_is_strong():
    candidate = _patient(date_of_birth=date(1990, 1, 1))
    score, reasons = score_candidate(
        candidate,
        search_name_normalized="ivan ivanov",
        primary_phone=None,
        secondary_phone=None,
        email=None,
        date_of_birth=date(1990, 1, 1),
    )
    assert score >= STRONG_THRESHOLD
    assert "same_name_dob" in reasons


def test_phone_match_is_probable():
    candidate = _patient(primary_phone="+359881234567")
    score, reasons = score_candidate(
        candidate,
        search_name_normalized="different name",
        primary_phone="+359881234567",
        secondary_phone=None,
        email=None,
        date_of_birth=None,
    )
    assert PROBABLE_THRESHOLD <= score < STRONG_THRESHOLD
    assert "same_phone" in reasons


def test_email_match_is_probable():
    candidate = _patient(email="ivan@example.com")
    score, reasons = score_candidate(
        candidate,
        search_name_normalized="different name",
        primary_phone=None,
        secondary_phone=None,
        email="ivan@example.com",
        date_of_birth=None,
    )
    assert PROBABLE_THRESHOLD <= score < STRONG_THRESHOLD
    assert "same_email" in reasons


def test_name_and_phone_without_dob_combines():
    candidate = _patient(primary_phone="+359881234567")
    score, reasons = score_candidate(
        candidate,
        search_name_normalized="ivan ivanov",
        primary_phone="+359881234567",
        secondary_phone=None,
        email=None,
        date_of_birth=None,
    )
    # same_phone (40) + same_name_phone_no_dob (30) = 70
    assert score >= STRONG_THRESHOLD
    assert "same_phone" in reasons
    assert "same_name_phone_no_dob" in reasons


def test_secondary_phone_cross_matches_primary():
    candidate = _patient(secondary_phone="+359881234567")
    score, _ = score_candidate(
        candidate,
        search_name_normalized="different name",
        primary_phone="+359881234567",
        secondary_phone=None,
        email=None,
        date_of_birth=None,
    )
    assert score > 0
