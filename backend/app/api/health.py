import logging

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.migration_status import migration_status
from app.db.qdrant_client import get_qdrant_client
from app.db.redis_client import get_redis_client
from app.db.session import get_db

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/health")
def health() -> dict[str, str]:
    """Liveness check: process is up. Does not touch dependencies."""
    return {"status": "ok"}


@router.get("/ready")
def ready(db: Session = Depends(get_db)) -> dict[str, object]:
    """Readiness check: verifies dependencies are reachable AND that the
    database schema is actually migrated to this application's expected
    head (MED-008) - a backend can otherwise report healthy dependency
    connectivity while running against a stale/partial schema. Each
    dependency failure is caught independently so one outage doesn't mask
    the others. Response never includes a connection string, credentials,
    host topology, or a stack trace - only safe status identifiers."""
    checks: dict[str, str] = {}

    try:
        db.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:  # noqa: BLE001
        logger.warning("database readiness check failed: %s", exc.__class__.__name__)
        checks["database"] = "unavailable"

    try:
        get_redis_client().ping()
        checks["redis"] = "ok"
    except Exception as exc:  # noqa: BLE001
        logger.warning("redis readiness check failed: %s", exc.__class__.__name__)
        checks["redis"] = "unavailable"

    try:
        get_qdrant_client().get_collections()
        checks["qdrant"] = "ok"
    except Exception as exc:  # noqa: BLE001
        logger.warning("qdrant readiness check failed: %s", exc.__class__.__name__)
        checks["qdrant"] = "unavailable"

    migration: dict[str, object] = {"up_to_date": False}
    try:
        migration = migration_status(db)
        checks["migration"] = "ok" if migration["up_to_date"] else "outdated"
    except Exception as exc:  # noqa: BLE001
        logger.warning("migration readiness check failed: %s", exc.__class__.__name__)
        checks["migration"] = "unavailable"

    all_ok = all(v == "ok" for v in checks.values())
    settings = get_settings()
    return {
        "status": "ok" if all_ok else "degraded",
        "checks": checks,
        "environment": settings.environment,
        "version": settings.app_version,
        "migration_up_to_date": bool(migration.get("up_to_date")),
    }
