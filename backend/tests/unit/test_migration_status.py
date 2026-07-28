"""MED-008: `/ready`'s migration-head check must never guess - it compares
the database's real `alembic_version` row against the application's own
Alembic-script-derived head, and must never raise or leak connection
details on failure. See app.core.migration_status."""

from unittest.mock import MagicMock

from app.core.migration_status import (
    get_current_database_revision,
    get_expected_head,
    migration_status,
)


def test_expected_head_matches_known_migration_chain():
    assert get_expected_head() == "7c4a9f2e1d63"


def test_current_revision_returns_none_when_table_missing():
    db = MagicMock()
    db.execute.side_effect = Exception("relation \"alembic_version\" does not exist")
    assert get_current_database_revision(db) is None


def test_current_revision_returns_value_when_present():
    db = MagicMock()
    db.execute.return_value.scalar_one_or_none.return_value = "7c4a9f2e1d63"
    assert get_current_database_revision(db) == "7c4a9f2e1d63"


def test_migration_status_up_to_date():
    db = MagicMock()
    db.execute.return_value.scalar_one_or_none.return_value = "7c4a9f2e1d63"
    status = migration_status(db)
    assert status == {
        "expected_head": "7c4a9f2e1d63",
        "current_revision": "7c4a9f2e1d63",
        "up_to_date": True,
    }


def test_migration_status_outdated():
    db = MagicMock()
    db.execute.return_value.scalar_one_or_none.return_value = "3f1a9c7d2b6e"
    status = migration_status(db)
    assert status["up_to_date"] is False


def test_migration_status_never_leaks_connection_string():
    db = MagicMock()
    db.execute.return_value.scalar_one_or_none.return_value = None
    status = migration_status(db)
    serialized = str(status)
    assert "postgresql" not in serialized
    assert "://" not in serialized
