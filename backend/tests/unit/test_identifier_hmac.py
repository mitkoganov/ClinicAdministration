import os
import uuid

from app.core.identifier_hmac import compute_lookup_hash

_KEY_A = os.urandom(32)
_KEY_B = os.urandom(32)
_TENANT_A = uuid.uuid4()
_TENANT_B = uuid.uuid4()


def test_deterministic():
    args = dict(key=_KEY_A, tenant_id=_TENANT_A, identifier_type="egn", normalized_value="123")
    assert compute_lookup_hash(**args) == compute_lookup_hash(**args)


def test_different_tenant_different_digest():
    a = compute_lookup_hash(
        key=_KEY_A, tenant_id=_TENANT_A, identifier_type="egn", normalized_value="123"
    )
    b = compute_lookup_hash(
        key=_KEY_A, tenant_id=_TENANT_B, identifier_type="egn", normalized_value="123"
    )
    assert a != b


def test_different_type_different_digest():
    a = compute_lookup_hash(
        key=_KEY_A, tenant_id=_TENANT_A, identifier_type="egn", normalized_value="123"
    )
    b = compute_lookup_hash(
        key=_KEY_A, tenant_id=_TENANT_A, identifier_type="lnch", normalized_value="123"
    )
    assert a != b


def test_different_key_different_digest():
    a = compute_lookup_hash(
        key=_KEY_A, tenant_id=_TENANT_A, identifier_type="egn", normalized_value="123"
    )
    b = compute_lookup_hash(
        key=_KEY_B, tenant_id=_TENANT_A, identifier_type="egn", normalized_value="123"
    )
    assert a != b


def test_digest_is_hex_sha256_length():
    digest = compute_lookup_hash(
        key=_KEY_A, tenant_id=_TENANT_A, identifier_type="egn", normalized_value="123"
    )
    assert len(digest) == 64
    int(digest, 16)  # must be valid hex
