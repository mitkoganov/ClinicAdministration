"""Pure, database-free validators for Bulgarian national identifiers
(ЕГН / ЛНЧ). No dependency on any model/service - independently
unit-testable, mirroring app.core.slug's existing "pure validator" shape.

Never logs, persists, or returns the input value itself - callers own that
discipline; this module only validates/decodes."""

import re
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

_TEN_DIGITS_RE = re.compile(r"^\d{10}$")

# Standard EGN/LNCh checksum weights, applied to digits 1-9.
_CHECKSUM_WEIGHTS = (2, 4, 8, 5, 10, 9, 7, 3, 6)


class SexHint(StrEnum):
    FEMALE = "female"
    MALE = "male"


class InvalidEgnError(ValueError):
    pass


class InvalidLnchError(ValueError):
    pass


@dataclass(frozen=True)
class EgnDetails:
    """Derived, advisory facts decoded from a valid EGN. Never persisted as
    an independent authoritative column - a caller may offer these as a
    pre-filled SUGGESTION on a create form, never as a silent override of
    an explicitly entered `Patient.date_of_birth`/`administrative_sex`."""

    date_of_birth: date
    sex_hint: SexHint


def normalize_national_identifier(value: str) -> str:
    """Whitespace-trim only - never a transformation that could hide a
    format error (no digit stripping/reformatting)."""
    return value.strip()


def _checksum_digit(digits: str) -> int:
    total = sum(int(d) * w for d, w in zip(digits[:9], _CHECKSUM_WEIGHTS, strict=True))
    remainder = total % 11
    return 0 if remainder == 10 else remainder


def _checksum_ok(digits: str) -> bool:
    return _checksum_digit(digits) == int(digits[9])


def validate_egn(value: str) -> EgnDetails:
    """Full validation: exactly 10 digits, a real encoded calendar date
    (century-aware month offset), and the standard checksum. Raises
    `InvalidEgnError` with a safe, non-echoing message on any failure."""
    digits = normalize_national_identifier(value)
    if not _TEN_DIGITS_RE.match(digits):
        raise InvalidEgnError("EGN must be exactly 10 digits.")

    yy = int(digits[0:2])
    mm = int(digits[2:4])
    dd = int(digits[4:6])

    if 1 <= mm <= 12:
        century = 1900
        real_month = mm
    elif 21 <= mm <= 32:
        century = 2000
        real_month = mm - 20
    elif 41 <= mm <= 52:
        century = 1800
        real_month = mm - 40
    else:
        raise InvalidEgnError("Invalid encoded month in EGN.")

    try:
        date_of_birth = date(century + yy, real_month, dd)
    except ValueError as exc:
        raise InvalidEgnError("Invalid encoded date in EGN.") from exc

    if not _checksum_ok(digits):
        raise InvalidEgnError("Invalid EGN checksum.")

    sex_hint = SexHint.MALE if int(digits[8]) % 2 == 1 else SexHint.FEMALE
    return EgnDetails(date_of_birth=date_of_birth, sex_hint=sex_hint)


def validate_lnch(value: str) -> None:
    """Format + checksum validation only (10 digits, same checksum
    algorithm as EGN) - LNCh's month-digit encoding is not validated
    against a real calendar date, a deliberately narrower contract than
    `validate_egn` (see tasks/current/task.md "ЛНЧ validation"). Raises
    `InvalidLnchError` on failure; returns nothing on success."""
    digits = normalize_national_identifier(value)
    if not _TEN_DIGITS_RE.match(digits):
        raise InvalidLnchError("LNCh must be exactly 10 digits.")
    if not _checksum_ok(digits):
        raise InvalidLnchError("Invalid LNCh checksum.")
