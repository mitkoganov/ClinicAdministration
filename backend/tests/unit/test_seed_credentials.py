"""MED-008 repair cycle (Codex finding): every internal-test seed
password must come exclusively from the environment - never a committed
source fallback. Pure unit tests for `app.seed._require_password`/
`_load_required_passwords`, no database involved."""

import pytest

from app.seed import (
    _ROLE_ACCOUNTS,
    ISOLATION_OWNER_PASSWORD_ENV_VAR,
    SeedRefusedError,
    _load_required_passwords,
    _require_password,
)


def test_require_password_returns_value_when_set(monkeypatch):
    monkeypatch.setenv("SEED_OWNER_PASSWORD", "Synthetic-Unit-Test-Value!")
    assert _require_password("SEED_OWNER_PASSWORD") == "Synthetic-Unit-Test-Value!"


def test_require_password_strips_surrounding_whitespace(monkeypatch):
    monkeypatch.setenv("SEED_OWNER_PASSWORD", "  Synthetic-Unit-Test-Value!  ")
    assert _require_password("SEED_OWNER_PASSWORD") == "Synthetic-Unit-Test-Value!"


def test_require_password_raises_when_missing(monkeypatch):
    monkeypatch.delenv("SEED_OWNER_PASSWORD", raising=False)
    with pytest.raises(SeedRefusedError, match="SEED_OWNER_PASSWORD"):
        _require_password("SEED_OWNER_PASSWORD")


def test_require_password_raises_when_empty(monkeypatch):
    monkeypatch.setenv("SEED_OWNER_PASSWORD", "")
    with pytest.raises(SeedRefusedError, match="SEED_OWNER_PASSWORD"):
        _require_password("SEED_OWNER_PASSWORD")


def test_require_password_raises_when_whitespace_only(monkeypatch):
    monkeypatch.setenv("SEED_OWNER_PASSWORD", "    ")
    with pytest.raises(SeedRefusedError, match="SEED_OWNER_PASSWORD"):
        _require_password("SEED_OWNER_PASSWORD")


@pytest.mark.parametrize(
    "placeholder", ["SET_ME", "set_me", "CHANGE_ME", "change-me", "changeme", "TODO", "REPLACE_ME"]
)
def test_require_password_raises_on_placeholder_markers(monkeypatch, placeholder):
    monkeypatch.setenv("SEED_OWNER_PASSWORD", placeholder)
    with pytest.raises(SeedRefusedError, match="placeholder"):
        _require_password("SEED_OWNER_PASSWORD")


def test_require_password_raises_on_policy_violation(monkeypatch):
    monkeypatch.setenv("SEED_OWNER_PASSWORD", "short")
    with pytest.raises(SeedRefusedError, match="password policy"):
        _require_password("SEED_OWNER_PASSWORD")


def test_require_password_error_never_contains_the_value(monkeypatch):
    monkeypatch.setenv("SEED_OWNER_PASSWORD", "bad1")
    with pytest.raises(SeedRefusedError) as exc_info:
        _require_password("SEED_OWNER_PASSWORD")
    assert "bad1" not in str(exc_info.value)


def test_load_required_passwords_covers_every_role_and_isolation_owner(monkeypatch):
    for _, _, _, env_var in _ROLE_ACCOUNTS:
        monkeypatch.setenv(env_var, f"Synthetic-{env_var}!")
    monkeypatch.setenv(ISOLATION_OWNER_PASSWORD_ENV_VAR, "Synthetic-Isolation-Owner!")

    passwords = _load_required_passwords()

    expected_vars = {env_var for _, _, _, env_var in _ROLE_ACCOUNTS}
    expected_vars.add(ISOLATION_OWNER_PASSWORD_ENV_VAR)
    assert set(passwords) == expected_vars
    for env_var, value in passwords.items():
        assert value == (
            "Synthetic-Isolation-Owner!"
            if env_var == ISOLATION_OWNER_PASSWORD_ENV_VAR
            else f"Synthetic-{env_var}!"
        )


def test_load_required_passwords_raises_on_first_missing_variable(monkeypatch):
    for _, _, _, env_var in _ROLE_ACCOUNTS:
        monkeypatch.setenv(env_var, f"Synthetic-{env_var}!")
    monkeypatch.delenv(ISOLATION_OWNER_PASSWORD_ENV_VAR, raising=False)

    with pytest.raises(SeedRefusedError, match=ISOLATION_OWNER_PASSWORD_ENV_VAR):
        _load_required_passwords()


def test_seed_module_has_no_committed_password_fallback_literal():
    """Static, source-level proof: `app.seed`'s own source no longer
    contains any `os.environ.get(<VAR>, "<literal>")`-shaped call - the
    exact pattern the Codex finding flagged. See also
    scripts/check_no_committed_test_credentials.py for the
    repository-wide static scan this focused test complements."""
    import inspect

    import app.seed as seed_module

    source = inspect.getsource(seed_module)
    for _, _, _, env_var in _ROLE_ACCOUNTS:
        assert f'os.environ.get("{env_var}", ' not in source
        assert f"os.environ.get('{env_var}', " not in source
    assert f'os.environ.get("{ISOLATION_OWNER_PASSWORD_ENV_VAR}", ' not in source


# --- Reconciliation structural invariants (Codex repair finding, MED-008
# repair cycle) - pure, DB-free checks on the fixed specs the
# reconciliation helpers key their natural-key lookups on. The actual
# reconcile/create-vs-skip behavior is exercised against a real database
# in tests/integration/test_seed.py, since every `_ensure_*` helper
# queries the DB.


def test_primary_patient_specs_has_five_distinct_natural_keys():
    from app.seed import _PRIMARY_PATIENT_SPECS

    assert len(_PRIMARY_PATIENT_SPECS) == 5
    emails = [spec[3] for spec in _PRIMARY_PATIENT_SPECS]
    assert len(set(emails)) == 5, "each seeded patient's email must be a unique natural key"


def test_primary_patient_specs_cover_every_appointment_transition():
    from app.seed import _PRIMARY_PATIENT_SPECS

    transitions = {spec[5] for spec in _PRIMARY_PATIENT_SPECS}
    assert transitions == {"scheduled", "confirmed", "cancelled", "completed", "no_show"}


def test_ensure_account_refuses_to_create_without_a_loaded_password():
    """Defensive guard: if `_accounts_incomplete` and `_ensure_account`
    ever disagree about whether an account is missing, creation must
    refuse loudly (never silently proceed with no password)."""
    from unittest.mock import MagicMock

    from app.seed import _ensure_account

    fake_db = MagicMock()
    fake_db.query.return_value.filter.return_value.one_or_none.return_value = None

    with pytest.raises(SeedRefusedError, match="no password was loaded"):
        _ensure_account(
            fake_db, email="owner@internal-test.example.test", display_name="x", password=None
        )
