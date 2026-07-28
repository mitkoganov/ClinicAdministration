from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import text

# `client`/`app` always provision a real db_session (see conftest.py), and
# the first test below deliberately exercises the real database connection.
pytestmark = pytest.mark.integration


def test_ready_endpoint_all_dependencies_available(client):
    with (
        patch("app.api.health.get_redis_client") as mock_redis,
        patch("app.api.health.get_qdrant_client") as mock_qdrant,
    ):
        mock_redis.return_value.ping.return_value = True
        mock_qdrant.return_value.get_collections.return_value = []

        response = client.get("/ready")

    assert response.status_code == 200
    body = response.json()
    assert body["checks"]["redis"] == "ok"
    assert body["checks"]["qdrant"] == "ok"


def test_ready_endpoint_reports_degraded_when_redis_unavailable(client):
    with (
        patch("app.api.health.get_redis_client") as mock_redis,
        patch("app.api.health.get_qdrant_client") as mock_qdrant,
    ):
        mock_redis.return_value.ping.side_effect = ConnectionError("refused")
        mock_qdrant.return_value.get_collections.return_value = []

        response = client.get("/ready")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert body["checks"]["redis"] == "unavailable"


def test_ready_endpoint_reports_migration_up_to_date(client, db_session):
    """MED-008: the integration test schema is built via
    `Base.metadata.create_all()` (see tests/conftest.py), never via real
    Alembic migrations - `alembic_version` is Alembic's own bookkeeping
    table, outside `Base.metadata`, so `drop_all`/`create_all` never
    touches it and a real `alembic upgrade` run against this same
    disposable database in a prior, unrelated session can leave a stale
    row behind. This test explicitly clears it first so the "no
    migration has ever been recorded" state is deterministic, never
    assumed from a pristine environment."""
    db_session.execute(
        text(
            "CREATE TABLE IF NOT EXISTS alembic_version "
            "(version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
        )
    )
    db_session.execute(text("DELETE FROM alembic_version"))
    db_session.commit()

    with (
        patch("app.api.health.get_redis_client") as mock_redis,
        patch("app.api.health.get_qdrant_client") as mock_qdrant,
    ):
        mock_redis.return_value.ping.return_value = True
        mock_qdrant.return_value.get_collections.return_value = []

        response = client.get("/ready")

    assert response.status_code == 200
    body = response.json()
    assert body["checks"]["migration"] == "outdated"
    assert body["migration_up_to_date"] is False
    assert body["status"] == "degraded"


def test_ready_endpoint_reports_migration_up_to_date_when_head_matches(client, db_session):
    from app.core.migration_status import get_expected_head

    db_session.execute(
        text(
            "CREATE TABLE IF NOT EXISTS alembic_version "
            "(version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
        )
    )
    db_session.execute(text("DELETE FROM alembic_version"))
    db_session.execute(
        text("INSERT INTO alembic_version (version_num) VALUES (:head)"),
        {"head": get_expected_head()},
    )
    db_session.commit()

    with (
        patch("app.api.health.get_redis_client") as mock_redis,
        patch("app.api.health.get_qdrant_client") as mock_qdrant,
    ):
        mock_redis.return_value.ping.return_value = True
        mock_qdrant.return_value.get_collections.return_value = []

        response = client.get("/ready")

    assert response.status_code == 200
    body = response.json()
    assert body["checks"]["migration"] == "ok"
    assert body["migration_up_to_date"] is True


def test_ready_endpoint_response_never_leaks_database_url(client):
    response = client.get("/ready")
    serialized = response.text
    assert "postgresql" not in serialized
    assert "://" not in serialized


def test_ready_endpoint_reports_degraded_when_database_unavailable(client, app):
    broken_db = MagicMock()
    broken_db.execute.side_effect = ConnectionError("refused")

    from app.db.session import get_db

    def override_get_db():
        yield broken_db

    app.dependency_overrides[get_db] = override_get_db

    with (
        patch("app.api.health.get_redis_client") as mock_redis,
        patch("app.api.health.get_qdrant_client") as mock_qdrant,
    ):
        mock_redis.return_value.ping.return_value = True
        mock_qdrant.return_value.get_collections.return_value = []

        from fastapi.testclient import TestClient

        response = TestClient(app).get("/ready")

    assert response.status_code == 200
    assert response.json()["checks"]["database"] == "unavailable"
