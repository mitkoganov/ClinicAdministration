"""Deterministic identifier masking for MED-006 - pure/framework-free.
The masked value is what every normal patient response ever returns; there
is no full-plaintext-reveal endpoint in this foundation slice."""

_VISIBLE_SUFFIX_LENGTH = 4


def mask_identifier(normalized_value: str) -> str:
    """Last 4 characters visible if longer than 4, otherwise fully masked
    (a short identifier's last 4 characters would otherwise reveal the
    entire value). Output length always equals the input length."""
    length = len(normalized_value)
    if length <= _VISIBLE_SUFFIX_LENGTH:
        return "*" * length
    visible = normalized_value[-_VISIBLE_SUFFIX_LENGTH:]
    return "*" * (length - _VISIBLE_SUFFIX_LENGTH) + visible
