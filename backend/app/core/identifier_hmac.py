"""Keyed HMAC-SHA256 deterministic lookup digest for MED-006 national
identifiers - never unsalted/unkeyed hashing (a 10-digit EGN space is
offline-guessable without a secret key). Pure/framework-free.

The domain-separator + tenant + identifier-type prefix in the HMAC input is
what makes "uniqueness scoped per tenant, never global" actually hold: the
same real-world identifier value produces a DIFFERENT digest in a
different tenant or under a different identifier type, so a single-column
partial-unique index on `lookup_hash` is sufficient - no separate
cross-tenant leak is possible even if the raw hash values were inspected
directly."""

import hashlib
import hmac
import uuid

_DOMAIN_SEPARATOR = "patient-identifier:v1"


def compute_lookup_hash(
    *, key: bytes, tenant_id: uuid.UUID, identifier_type: str, normalized_value: str
) -> str:
    message = f"{_DOMAIN_SEPARATOR}|{tenant_id}|{identifier_type}|{normalized_value}".encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()
