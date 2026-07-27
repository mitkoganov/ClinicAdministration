from datetime import date

import pytest

from app.core.patient_normalization import (
    FutureDateOfBirthError,
    normalize_country_code,
    normalize_display_text,
    normalize_search_text,
    validate_date_of_birth_not_future,
)


def test_trims_and_collapses_whitespace():
    assert normalize_display_text("  Иван   Иванов  ") == "Иван Иванов"


def test_preserves_original_casing():
    assert normalize_display_text("mcKenzie O'Brien") == "mcKenzie O'Brien"


def test_search_text_is_casefolded():
    assert normalize_search_text("IVAN Ivanov") == normalize_search_text("ivan ivanov")


def test_search_text_casefold_cyrillic():
    assert normalize_search_text("ИВАН") == normalize_search_text("иван")


def test_search_text_does_not_mutate_display_value():
    display = normalize_display_text("  Georgi  Petrov ")
    search = normalize_search_text("  Georgi  Petrov ")
    assert display == "Georgi Petrov"
    assert search == "georgi petrov"


def test_country_code_uppercased():
    assert normalize_country_code(" bg ") == "BG"


def test_dob_today_is_allowed():
    today = date(2026, 7, 24)
    validate_date_of_birth_not_future(today, today=today)  # must not raise


def test_dob_past_is_allowed():
    validate_date_of_birth_not_future(date(1990, 1, 1), today=date(2026, 7, 24))  # must not raise


def test_dob_tomorrow_is_rejected():
    with pytest.raises(FutureDateOfBirthError):
        validate_date_of_birth_not_future(date(2026, 7, 25), today=date(2026, 7, 24))


def test_dob_far_future_is_rejected():
    with pytest.raises(FutureDateOfBirthError):
        validate_date_of_birth_not_future(date(2099, 1, 1), today=date(2026, 7, 24))
