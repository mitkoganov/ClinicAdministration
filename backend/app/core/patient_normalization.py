"""Pure, database-free normalization helpers for MED-006 patient identity
fields. Never mutates the stored display value's casing - only whitespace
is collapsed. Search normalization is a SEPARATE derived value (casefold +
Unicode NFKC), never written back over the display value."""

import re
import unicodedata
from datetime import date

_WHITESPACE_RE = re.compile(r"\s+")

MAX_NAME_LENGTH = 200


def normalize_display_text(value: str) -> str:
    """Trim + collapse internal whitespace only - no title-casing, no
    transliteration. Safe to apply to any human name in any script."""
    return _WHITESPACE_RE.sub(" ", value.strip())


def normalize_search_text(value: str) -> str:
    """Casefold (not `.lower()` - correct for both Cyrillic and Latin)
    over an NFKC-normalized, whitespace-collapsed value. Used only for the
    dedicated search column - never for the stored display value."""
    return unicodedata.normalize("NFKC", normalize_display_text(value)).casefold()


def normalize_country_code(value: str) -> str:
    return value.strip().upper()


class FutureDateOfBirthError(ValueError):
    """Raised by `validate_date_of_birth_not_future` - a pure, injectable-
    `today` check so callers never depend on an untestable wall-clock
    `date.today()` inside a service method (see MED-006 repair round,
    Codex finding 2: 'Future date_of_birth')."""


def validate_date_of_birth_not_future(value: date, *, today: date) -> None:
    if value > today:
        raise FutureDateOfBirthError("date_of_birth cannot be in the future.")
