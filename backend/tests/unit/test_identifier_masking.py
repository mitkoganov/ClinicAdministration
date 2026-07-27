from app.core.identifier_masking import mask_identifier


def test_masks_all_but_last_four():
    assert mask_identifier("8503121234") == "******1234"


def test_short_identifier_fully_masked():
    assert mask_identifier("123") == "***"
    assert mask_identifier("1234") == "****"


def test_output_length_matches_input_length():
    for value in ("1", "12", "123", "1234", "12345", "8503121234"):
        assert len(mask_identifier(value)) == len(value)


def test_five_char_shows_one_visible():
    assert mask_identifier("12345") == "*2345"
