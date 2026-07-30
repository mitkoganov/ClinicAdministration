"""Compares the database's currently-applied Alembic revision against the
application's own expected head - used by `/ready` (see app.api.health)
to distinguish "dependencies reachable" from "schema actually migrated".
Never raises to the caller: an unreadable/missing `alembic_version` row is
reported as `current_revision=None`, `up_to_date=False`, exactly like any
other readiness-check failure (see app.api.health's own per-dependency
try/except pattern)."""

from functools import lru_cache
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.orm import Session

_BACKEND_ROOT = Path(__file__).resolve().parents[2]
_ALEMBIC_INI = _BACKEND_ROOT / "alembic.ini"


@lru_cache
def get_expected_head() -> str:
    """The application's own expected migration head, derived from the
    Alembic script directory itself - never a value hand-copied into
    application code, so it can never silently drift from the real
    migration chain."""
    config = Config(str(_ALEMBIC_INI))
    config.set_main_option("script_location", str(_BACKEND_ROOT / "alembic"))
    script_dir = ScriptDirectory.from_config(config)
    head = script_dir.get_current_head()
    if head is None:  # pragma: no cover - defensive only, no migrations at all
        raise RuntimeError("No Alembic migration head found.")
    return head


def get_current_database_revision(db: Session) -> str | None:
    """Reads the single row Alembic itself maintains in
    `alembic_version` - returns `None` if the table doesn't exist yet or
    is empty (an unmigrated database), never raising."""
    try:
        result = db.execute(text("SELECT version_num FROM alembic_version")).scalar_one_or_none()
    except Exception:  # noqa: BLE001 - table missing entirely is a valid "not migrated" state
        return None
    return result


def migration_status(db: Session) -> dict[str, object]:
    """Safe, secret-free summary for `/ready` - never a connection string,
    never a stack trace, only revision identifiers and a boolean."""
    expected = get_expected_head()
    current = get_current_database_revision(db)
    return {
        "expected_head": expected,
        "current_revision": current,
        "up_to_date": current == expected,
    }
