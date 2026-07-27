"""Versioned, authenticated (AES-256-GCM) encryption envelope for MED-006
national-identifier ciphertext. Pure/framework-free - takes raw key bytes
and returns/consumes only bytes/str, so it is independently unit-testable
without Settings/DB. No custom cipher construction: uses `cryptography`'s
audited `AESGCM` AEAD primitive directly.

Envelope layout (before base64):
    byte 0      format version (1 for this task)
    byte 1      key id (0-255) - present from day one so a future key
                rotation needs no envelope-format migration
    bytes 2-13  12-byte random nonce (AES-GCM standard nonce length)
    bytes 14..  AES-256-GCM ciphertext (includes the 16-byte auth tag)

AAD (additional authenticated data) binds the ciphertext to its intended
context (tenant + identifier type) - decrypting with mismatched AAD fails
closed, the same as a tampered ciphertext, which prevents an envelope from
being replayed under a different patient/identifier-type record."""

import base64
import os
from collections.abc import Callable

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

FORMAT_VERSION = 1
_NONCE_LENGTH = 12
_KEY_LENGTH = 32
_HEADER_LENGTH = 2 + _NONCE_LENGTH


class IdentifierEncryptionError(Exception):
    """Encryption could not be performed (e.g. invalid key length)."""


class IdentifierDecryptionError(Exception):
    """Decryption failed: unknown format version, unknown key id, or a
    tampered/corrupted ciphertext. Deliberately generic - never reveals
    which specific check failed, mirroring this codebase's other
    intentionally-generic security error messages."""


def encrypt_identifier(plaintext: str, *, key: bytes, key_id: int, aad: bytes) -> str:
    if len(key) != _KEY_LENGTH:
        raise IdentifierEncryptionError("Encryption key must be exactly 32 bytes.")
    if not (0 <= key_id <= 255):
        raise IdentifierEncryptionError("key_id must be between 0 and 255.")
    nonce = os.urandom(_NONCE_LENGTH)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), aad)
    envelope = bytes([FORMAT_VERSION, key_id]) + nonce + ciphertext
    return base64.b64encode(envelope).decode("ascii")


def decrypt_identifier(
    envelope_b64: str, *, key_resolver: Callable[[int], bytes], aad: bytes
) -> str:
    """`key_resolver(key_id: int) -> bytes` resolves the key for the
    envelope's declared key id - raise `KeyError` (or let it propagate)
    for an unknown id; this function wraps that into the same generic
    `IdentifierDecryptionError` as every other failure mode."""
    try:
        raw = base64.b64decode(envelope_b64, validate=True)
    except Exception as exc:
        raise IdentifierDecryptionError("Malformed ciphertext envelope.") from exc

    if len(raw) < _HEADER_LENGTH + 16:
        raise IdentifierDecryptionError("Malformed ciphertext envelope.")

    version = raw[0]
    key_id = raw[1]
    if version != FORMAT_VERSION:
        raise IdentifierDecryptionError(f"Unsupported envelope version: {version}.")

    nonce = raw[2:_HEADER_LENGTH]
    ciphertext = raw[_HEADER_LENGTH:]

    try:
        key = key_resolver(key_id)
    except KeyError as exc:
        raise IdentifierDecryptionError(f"Unknown key id: {key_id}.") from exc

    if len(key) != _KEY_LENGTH:
        raise IdentifierDecryptionError("Resolved key has an invalid length.")

    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise IdentifierDecryptionError("Ciphertext failed integrity check.") from exc

    return plaintext.decode("utf-8")
