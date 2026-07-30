import base64
from functools import lru_cache

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_SUPPORTED_DB_SCHEMES = ("postgresql+psycopg://", "postgresql+psycopg2://")

# MED-006: an obviously-fake, non-secret 32-zero-byte key used ONLY as the
# out-of-the-box default so `development`/`test` environments keep working
# without requiring every developer to generate a real key first (mirrors
# `development_identity_enabled`'s own fail-closed-in-production shape - see
# `_validate_patient_identifier_keys` below). This value must NEVER be used
# outside `development`/`test` - the validator below enforces that.
_INSECURE_DEFAULT_PATIENT_IDENTIFIER_KEY = base64.b64encode(b"\x00" * 32).decode("ascii")

# `test` is the internal test environment's own environment value
# (MED-008): a real, plain-HTTP-localhost-by-default deployment that is
# NOT `development` (it must NOT enable the development-identity bypass -
# see `Settings._validate_development_identity` - since it exists
# specifically to exercise the real MED-004 login flow), but also cannot
# demand a browser-trusted TLS certificate the way a real production
# deployment must (see task.md "Configuration strategy"). `development`/
# `test` are therefore BOTH allowed to run with `session_cookie_secure=
# False`; every other environment value still fails closed exactly as
# before - production policy is not weakened.
_COOKIE_INSECURE_ALLOWED_ENVIRONMENTS = ("development", "test")


class Settings(BaseSettings):
    """Environment-driven application settings. No default touches a real
    external system; every value must be supplied via environment variables
    or `.env` in local development."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = Field(default="development")

    database_url: str = Field(
        default="postgresql+psycopg://clinic:clinic@localhost:5432/clinic_admin"
    )
    redis_url: str = Field(default="redis://localhost:6379/0")
    qdrant_url: str = Field(default="http://localhost:6333")

    log_level: str = Field(default="INFO")

    development_identity_enabled: bool = Field(default=False)

    # --- MED-008: internal test environment ------------------------------
    # `app_version` is a safe, non-secret build identifier (e.g. a git
    # commit SHA) surfaced only through /ready's operational summary -
    # never a path to a secret. `seed_enabled` gates
    # `python -m app.seed` (see app.seed) - mirrors
    # `development_identity_enabled`'s own fail-closed-outside-development
    # shape, extended to also allow `environment == "test"` (the internal
    # test environment's own value - see `_validate_cookie_security`
    # below for why `test` is a first-class value here, distinct from
    # `development`).
    app_version: str = Field(default="dev")
    seed_enabled: bool = Field(default=False)
    # A real browser session talking to this backend from a DIFFERENT
    # origin (e.g. the internal test environment's frontend at
    # http://localhost:3000 calling this backend at
    # http://localhost:8000 - a different port is a different origin)
    # needs an explicit CORS allowlist, or the browser blocks the
    # response before any application code (including CSRF) ever runs -
    # this was a genuine, previously-undiscovered gap: nothing in this
    # codebase had ever exercised a real cross-origin browser session
    # before MED-008's end-to-end stabilization found it. Empty by
    # default (no change to any existing deployment's behavior) -
    # comma-separated, explicit origins only, never a wildcard, since
    # `allow_credentials=True` is required for the session cookie and
    # CORS forbids combining a wildcard origin with credentials anyway.
    cors_allowed_origins: str = Field(default="")

    def resolved_cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.cors_allowed_origins.split(",") if origin.strip()]

    # --- MED-004: production authentication -----------------------------
    # Server-side session lifetimes (see app.services.session_service).
    # Absolute lifetime is a hard cap regardless of activity; idle lifetime
    # expires a session that has been unused for this long even before the
    # absolute cap. Both are enforced on every request, fail-closed.
    session_absolute_lifetime_hours: int = Field(default=24 * 7)
    session_idle_lifetime_hours: int = Field(default=24)
    # Cookies are Secure by default and only relaxed for local plain-HTTP
    # development - never silently insecure in anything resembling
    # production. See app.core.session_cookies.
    session_cookie_secure: bool = Field(default=True)
    password_reset_token_lifetime_minutes: int = Field(default=30)
    invitation_token_lifetime_hours: int = Field(default=24 * 7)
    # Login throttling (see app.core.rate_limit) - a bounded window, never
    # a permanent lockout.
    login_rate_limit_max_attempts: int = Field(default=5)
    login_rate_limit_window_seconds: int = Field(default=15 * 60)

    # --- MED-006: patient registry national-identifier encryption -------
    # Two SEPARATE secrets (key separation): one for AES-256-GCM
    # ciphertext, one for the deterministic HMAC lookup digest - a
    # compromise of one must not compromise the other. Both are
    # base64-encoded 32-byte values (see app.core.identifier_encryption /
    # app.core.identifier_hmac). `patient_identifier_encryption_key_id` is
    # the current key's id, embedded in every new ciphertext envelope so a
    # future rotation to a new id needs no envelope-format migration.
    patient_identifier_encryption_key: str = Field(default=_INSECURE_DEFAULT_PATIENT_IDENTIFIER_KEY)
    patient_identifier_encryption_key_id: int = Field(default=1, ge=0, le=255)
    patient_identifier_lookup_hmac_key: str = Field(
        default=_INSECURE_DEFAULT_PATIENT_IDENTIFIER_KEY
    )

    # --- MED-007: notification destination encryption -------------------
    # SEPARATE secrets from the patient-identifier keys above (key
    # separation across unrelated domains is the established precedent -
    # see resolve_notification_destination_keys below). The lookup HMAC key
    # is provisioned even though this foundation does not yet add a lookup
    # column, so a future concrete lookup need can be wired in without a
    # new secret/rotation exercise.
    notification_destination_encryption_key: str = Field(
        default=_INSECURE_DEFAULT_PATIENT_IDENTIFIER_KEY
    )
    notification_destination_encryption_key_id: int = Field(default=1, ge=0, le=255)
    notification_destination_lookup_hmac_key: str = Field(
        default=_INSECURE_DEFAULT_PATIENT_IDENTIFIER_KEY
    )

    # --- MED-007: notification transport/provider configuration ---------
    # No provider SDK is added in this task - these fields exist purely so
    # a future task can wire in a real transport by adding a new
    # NotificationTransport implementation and flipping
    # notification_transport_mode, without touching the outbox/worker/
    # message model layer at all. See app.services.notification_transport.
    notification_transport_mode: str = Field(default="development_capture")
    notification_provider_name: str | None = Field(default=None)
    notification_provider_enabled: bool = Field(default=False)
    notification_provider_timeout_seconds: int = Field(default=10)

    @model_validator(mode="after")
    def _validate_cookie_security(self) -> "Settings":
        if (
            not self.session_cookie_secure
            and self.environment not in _COOKIE_INSECURE_ALLOWED_ENVIRONMENTS
        ):
            raise ValueError(
                "session_cookie_secure=False requires environment in "
                f"{_COOKIE_INSECURE_ALLOWED_ENVIRONMENTS!r}; refusing to start "
                "with an insecure (non-Secure) session cookie under "
                f"environment={self.environment!r}"
            )
        return self

    @field_validator("database_url")
    @classmethod
    def _validate_database_url(cls, value: str) -> str:
        if not value.startswith(_SUPPORTED_DB_SCHEMES):
            raise ValueError(
                f"database_url must use one of {_SUPPORTED_DB_SCHEMES}, got: {value!r}"
            )
        return value

    @model_validator(mode="after")
    def _validate_development_identity(self) -> "Settings":
        if self.development_identity_enabled and self.environment != "development":
            raise ValueError(
                "development_identity_enabled requires environment='development'; "
                "refusing to start with a non-production-safe identity provider "
                f"enabled under environment={self.environment!r}"
            )
        return self

    @model_validator(mode="after")
    def _validate_seed_enabled(self) -> "Settings":
        if self.seed_enabled and self.environment not in ("development", "test"):
            raise ValueError(
                "seed_enabled requires environment in ('development', 'test'); "
                "refusing to allow synthetic-data seeding outside a test-safe "
                f"environment (got environment={self.environment!r})"
            )
        return self

    @field_validator(
        "patient_identifier_encryption_key",
        "patient_identifier_lookup_hmac_key",
        "notification_destination_encryption_key",
        "notification_destination_lookup_hmac_key",
    )
    @classmethod
    def _validate_patient_identifier_key_length(cls, value: str) -> str:
        try:
            decoded = base64.b64decode(value, validate=True)
        except Exception as exc:
            raise ValueError("must be a base64-encoded value") from exc
        if len(decoded) != 32:
            raise ValueError("must decode to exactly 32 bytes")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()


class PatientIdentifierKeyError(Exception):
    """Raised by `resolve_patient_identifier_keys` when the configured
    national-identifier keys are missing, malformed, or (outside
    development/test) still the insecure placeholder default. Deliberately
    NOT a `pydantic.ValidationError` on `Settings` itself: `Settings()` is
    constructed ad-hoc throughout this codebase's test suite for many
    unrelated purposes (see e.g. test_auth_dev_identity_api.py's
    `environment="production"` fixture) - validating this narrow,
    feature-specific concern at general `Settings()` construction time
    would fail every one of those unrelated call sites. This check instead
    runs lazily, only when patient-identifier encryption/HMAC code is
    actually about to be used (see app.services.patient_identifier_service),
    which is the only place "fail closed" actually needs to apply."""


def resolve_patient_identifier_keys(settings: Settings) -> tuple[bytes, int, bytes]:
    """Returns `(encryption_key, encryption_key_id, hmac_key)` as raw
    bytes, or raises `PatientIdentifierKeyError` if the configuration is
    unusable - decoding failure, or (outside development/test) the
    still-default insecure placeholder key."""
    if settings.environment not in ("development", "test"):
        if settings.patient_identifier_encryption_key == _INSECURE_DEFAULT_PATIENT_IDENTIFIER_KEY:
            raise PatientIdentifierKeyError(
                "patient_identifier_encryption_key must be set to a real secret "
                f"outside environment='development' (got environment={settings.environment!r})"
            )
        if settings.patient_identifier_lookup_hmac_key == _INSECURE_DEFAULT_PATIENT_IDENTIFIER_KEY:
            raise PatientIdentifierKeyError(
                "patient_identifier_lookup_hmac_key must be set to a real secret "
                f"outside environment='development' (got environment={settings.environment!r})"
            )
    try:
        encryption_key = base64.b64decode(settings.patient_identifier_encryption_key)
        hmac_key = base64.b64decode(settings.patient_identifier_lookup_hmac_key)
    except Exception as exc:
        raise PatientIdentifierKeyError("Invalid patient identifier key encoding.") from exc
    return encryption_key, settings.patient_identifier_encryption_key_id, hmac_key


class NotificationDestinationKeyError(Exception):
    """MED-007 analogue of `PatientIdentifierKeyError` - raised by
    `resolve_notification_destination_keys` when the configured
    notification-destination keys are missing, malformed, or (outside
    development/test) still the insecure placeholder default. Deliberately
    NOT a `Settings`-level `model_validator`, for the identical reason
    documented on `PatientIdentifierKeyError`: `Settings()` is constructed
    ad-hoc throughout the test suite for unrelated purposes."""


def resolve_notification_destination_keys(settings: Settings) -> tuple[bytes, int, bytes]:
    """Returns `(encryption_key, encryption_key_id, hmac_key)` as raw
    bytes for the notification-destination domain - a SEPARATE key pair
    from `resolve_patient_identifier_keys`, never reused across the two
    unrelated domains. Raises `NotificationDestinationKeyError` if the
    configuration is unusable."""
    if settings.environment not in ("development", "test"):
        if (
            settings.notification_destination_encryption_key
            == _INSECURE_DEFAULT_PATIENT_IDENTIFIER_KEY
        ):
            raise NotificationDestinationKeyError(
                "notification_destination_encryption_key must be set to a real secret "
                f"outside environment='development' (got environment={settings.environment!r})"
            )
        if (
            settings.notification_destination_lookup_hmac_key
            == _INSECURE_DEFAULT_PATIENT_IDENTIFIER_KEY
        ):
            raise NotificationDestinationKeyError(
                "notification_destination_lookup_hmac_key must be set to a real secret "
                f"outside environment='development' (got environment={settings.environment!r})"
            )
    try:
        encryption_key = base64.b64decode(settings.notification_destination_encryption_key)
        hmac_key = base64.b64decode(settings.notification_destination_lookup_hmac_key)
    except Exception as exc:
        raise NotificationDestinationKeyError(
            "Invalid notification destination key encoding."
        ) from exc
    return encryption_key, settings.notification_destination_encryption_key_id, hmac_key
