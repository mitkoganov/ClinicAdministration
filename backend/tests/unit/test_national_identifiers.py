from datetime import date

import pytest

from app.core.national_identifiers import (
    InvalidEgnError,
    InvalidLnchError,
    SexHint,
    validate_egn,
    validate_lnch,
)


def _egn_with_checksum(first_nine: str) -> str:
    weights = (2, 4, 8, 5, 10, 9, 7, 3, 6)
    total = sum(int(d) * w for d, w in zip(first_nine, weights, strict=True))
    remainder = total % 11
    check = 0 if remainder == 10 else remainder
    return first_nine + str(check)


def test_valid_egn_1900s():
    # 1985-03-12, region digits arbitrary but the 9th digit's parity
    # determines the sex hint below.
    value = _egn_with_checksum("850312123")
    details = validate_egn(value)
    assert details.date_of_birth == date(1985, 3, 12)
    assert details.sex_hint in (SexHint.FEMALE, SexHint.MALE)


def test_valid_egn_2000s_century_offset():
    # yy=05, mm=21 (real month 01), dd=12, year 2000 + 05 = 2005.
    value = _egn_with_checksum("052112123")
    details = validate_egn(value)
    assert details.date_of_birth == date(2005, 1, 12)


def test_valid_egn_1800s_century_offset():
    # yy=90, mm=41 (real month 01), dd=01, year 1800 + 90 = 1890.
    value = _egn_with_checksum("904101123")
    details = validate_egn(value)
    assert details.date_of_birth == date(1890, 1, 1)


def test_egn_sex_hint_parity():
    even_ninth = _egn_with_checksum("850312120")
    odd_ninth = _egn_with_checksum("850312121")
    assert validate_egn(even_ninth).sex_hint == SexHint.FEMALE
    assert validate_egn(odd_ninth).sex_hint == SexHint.MALE


def test_egn_rejects_non_10_digit():
    with pytest.raises(InvalidEgnError):
        validate_egn("12345")


def test_egn_rejects_non_digit_characters():
    with pytest.raises(InvalidEgnError):
        validate_egn("85031212A")


def test_egn_rejects_invalid_month_range():
    # yy=85, mm=33 (not in any valid 1-12/21-32/41-52 band), dd=01.
    value = _egn_with_checksum("853301123")
    with pytest.raises(InvalidEgnError):
        validate_egn(value)


def test_egn_rejects_invalid_leap_day():
    # yy=01, mm=22 (real month 02), dd=29 -> Feb 29 2001, not a leap year.
    value = _egn_with_checksum("012229123")
    with pytest.raises(InvalidEgnError):
        validate_egn(value)


def test_egn_accepts_valid_leap_day():
    # yy=00, mm=22 (real month 02), dd=29 -> Feb 29 2000, a leap year.
    value = _egn_with_checksum("002229123")
    details = validate_egn(value)
    assert details.date_of_birth == date(2000, 2, 29)


def test_egn_rejects_bad_checksum():
    good = _egn_with_checksum("850312123")
    bad_digit = "0" if good[-1] != "0" else "1"
    tampered = good[:-1] + bad_digit
    with pytest.raises(InvalidEgnError):
        validate_egn(tampered)


def test_egn_strips_surrounding_whitespace():
    value = _egn_with_checksum("850312123")
    details = validate_egn(f"  {value}  ")
    assert details.date_of_birth == date(1985, 3, 12)


def test_lnch_valid_format_and_checksum():
    value = _egn_with_checksum("999999123")
    validate_lnch(value)  # must not raise


def test_lnch_rejects_wrong_length():
    with pytest.raises(InvalidLnchError):
        validate_lnch("123")


def test_lnch_rejects_bad_checksum():
    good = _egn_with_checksum("999999123")
    bad_digit = "0" if good[-1] != "0" else "1"
    with pytest.raises(InvalidLnchError):
        validate_lnch(good[:-1] + bad_digit)
