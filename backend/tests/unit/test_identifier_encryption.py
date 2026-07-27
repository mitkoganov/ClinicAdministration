import base64
import os

import pytest

from app.core.identifier_encryption import (
    IdentifierDecryptionError,
    decrypt_identifier,
    encrypt_identifier,
)

_KEY_A = os.urandom(32)
_KEY_B = os.urandom(32)
_AAD = b"tenant-a|egn"


def _resolver(keys: dict[int, bytes]):
    def _resolve(key_id: int) -> bytes:
        return keys[key_id]

    return _resolve


def test_roundtrip():
    envelope = encrypt_identifier("8503121234", key=_KEY_A, key_id=1, aad=_AAD)
    plaintext = decrypt_identifier(envelope, key_resolver=_resolver({1: _KEY_A}), aad=_AAD)
    assert plaintext == "8503121234"


def test_random_nonce_produces_different_ciphertext():
    envelope1 = encrypt_identifier("8503121234", key=_KEY_A, key_id=1, aad=_AAD)
    envelope2 = encrypt_identifier("8503121234", key=_KEY_A, key_id=1, aad=_AAD)
    assert envelope1 != envelope2


def test_tamper_detection():
    envelope = encrypt_identifier("8503121234", key=_KEY_A, key_id=1, aad=_AAD)
    raw = bytearray(base64.b64decode(envelope))
    raw[-1] ^= 0xFF
    tampered = base64.b64encode(bytes(raw)).decode("ascii")
    with pytest.raises(IdentifierDecryptionError):
        decrypt_identifier(tampered, key_resolver=_resolver({1: _KEY_A}), aad=_AAD)


def test_wrong_key_fails():
    envelope = encrypt_identifier("8503121234", key=_KEY_A, key_id=1, aad=_AAD)
    with pytest.raises(IdentifierDecryptionError):
        decrypt_identifier(envelope, key_resolver=_resolver({1: _KEY_B}), aad=_AAD)


def test_wrong_aad_fails():
    envelope = encrypt_identifier("8503121234", key=_KEY_A, key_id=1, aad=_AAD)
    with pytest.raises(IdentifierDecryptionError):
        decrypt_identifier(envelope, key_resolver=_resolver({1: _KEY_A}), aad=b"tenant-b|egn")


def test_unknown_version_rejected():
    envelope = encrypt_identifier("8503121234", key=_KEY_A, key_id=1, aad=_AAD)
    raw = bytearray(base64.b64decode(envelope))
    raw[0] = 99
    tampered = base64.b64encode(bytes(raw)).decode("ascii")
    with pytest.raises(IdentifierDecryptionError):
        decrypt_identifier(tampered, key_resolver=_resolver({1: _KEY_A}), aad=_AAD)


def test_unknown_key_id_rejected():
    envelope = encrypt_identifier("8503121234", key=_KEY_A, key_id=1, aad=_AAD)
    with pytest.raises(IdentifierDecryptionError):
        decrypt_identifier(envelope, key_resolver=_resolver({2: _KEY_A}), aad=_AAD)


def test_malformed_envelope_rejected():
    with pytest.raises(IdentifierDecryptionError):
        decrypt_identifier("not-valid-base64!!!", key_resolver=_resolver({1: _KEY_A}), aad=_AAD)


def test_encrypt_rejects_wrong_key_length():
    from app.core.identifier_encryption import IdentifierEncryptionError

    with pytest.raises(IdentifierEncryptionError):
        encrypt_identifier("8503121234", key=b"short", key_id=1, aad=_AAD)
