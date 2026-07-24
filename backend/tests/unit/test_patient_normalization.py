from app.core.patient_normalization import (
    normalize_country_code,
    normalize_display_text,
    normalize_search_text,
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
