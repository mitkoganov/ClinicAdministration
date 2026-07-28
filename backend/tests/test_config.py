import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_settings_rejects_invalid_database_url_scheme(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "mysql://clinic:clinic@localhost:3306/clinic_admin")
    with pytest.raises(ValidationError):
        Settings()


def test_settings_default_construction():
    settings = Settings()
    assert settings.environment == "development"


def test_settings_reads_overrides_from_environment(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    settings = Settings()
    assert settings.environment == "test"
    assert settings.log_level == "DEBUG"


def test_settings_ignores_unrelated_env_file_vars(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("UNRELATED_VAR=value\n")
    settings = Settings()
    assert settings.environment == "development"


def test_settings_rejects_insecure_cookie_outside_development(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    with pytest.raises(ValidationError):
        Settings()


def test_settings_allows_insecure_cookie_in_development(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    settings = Settings()
    assert settings.session_cookie_secure is False


def test_settings_defaults_to_secure_cookie():
    settings = Settings()
    assert settings.session_cookie_secure is True


def test_settings_allows_insecure_cookie_in_test_environment(monkeypatch):
    """MED-008: the internal test environment runs under
    `environment=test` over plain HTTP by default - this must be allowed
    without weakening the production-facing policy (see
    test_settings_rejects_insecure_cookie_outside_development, which
    still covers `production` and every other non-test/-development
    value)."""
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    settings = Settings()
    assert settings.session_cookie_secure is False


def test_settings_still_rejects_insecure_cookie_outside_test_and_development(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    with pytest.raises(ValidationError):
        Settings()


def test_settings_seed_enabled_allowed_in_test_environment(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("SEED_ENABLED", "true")
    settings = Settings()
    assert settings.seed_enabled is True


def test_settings_seed_enabled_allowed_in_development(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("SEED_ENABLED", "true")
    settings = Settings()
    assert settings.seed_enabled is True


def test_settings_rejects_seed_enabled_outside_development_and_test(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("SEED_ENABLED", "true")
    with pytest.raises(ValidationError):
        Settings()


def test_settings_seed_disabled_by_default():
    settings = Settings()
    assert settings.seed_enabled is False


def test_settings_app_version_defaults_and_overrides(monkeypatch):
    assert Settings().app_version == "dev"
    monkeypatch.setenv("APP_VERSION", "abc1234")
    assert Settings().app_version == "abc1234"


def test_resolved_cors_origins_empty_by_default():
    assert Settings().resolved_cors_origins() == []


def test_resolved_cors_origins_splits_and_trims(monkeypatch):
    monkeypatch.setenv(
        "CORS_ALLOWED_ORIGINS", " http://localhost:3000 , http://127.0.0.1:3000 ,"
    )
    assert Settings().resolved_cors_origins() == [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]
