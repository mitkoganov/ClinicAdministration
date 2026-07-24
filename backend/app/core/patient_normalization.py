"""Pure, database-free normalization helpers for MED-006 patient identity
fields. Never mutates the stored display value's casing - only whitespace
is collapsed. Search normalization is a SEPARATE derived value (casefold +
Unicode NFKC), never written back over the display value."""

import re
import unicodedata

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
