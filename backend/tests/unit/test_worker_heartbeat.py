"""MED-008: the worker heartbeat is a bare timestamp file - no schema
change, no secrets, no PII. See app.core.worker_heartbeat /
app.worker_health."""

import time

from app.core.worker_heartbeat import (
    heartbeat_age_seconds,
    is_heartbeat_fresh,
    write_heartbeat,
)
from app.worker_health import main as worker_health_main


def test_write_then_read_heartbeat_is_fresh(tmp_path):
    path = tmp_path / "heartbeat"
    write_heartbeat(path)
    age = heartbeat_age_seconds(path)
    assert age is not None
    assert age < 1.0
    assert is_heartbeat_fresh(path)


def test_missing_heartbeat_file_is_not_fresh(tmp_path):
    path = tmp_path / "does-not-exist"
    assert heartbeat_age_seconds(path) is None
    assert is_heartbeat_fresh(path) is False


def test_stale_heartbeat_is_not_fresh(tmp_path):
    path = tmp_path / "heartbeat"
    path.write_text(str(time.time() - 3600))
    assert is_heartbeat_fresh(path, max_age_seconds=30) is False


def test_malformed_heartbeat_file_is_not_fresh(tmp_path):
    path = tmp_path / "heartbeat"
    path.write_text("not-a-timestamp")
    assert heartbeat_age_seconds(path) is None


def test_worker_health_cli_exits_zero_when_fresh(tmp_path, monkeypatch):
    path = tmp_path / "heartbeat"
    monkeypatch.setenv("WORKER_HEARTBEAT_PATH", str(path))
    write_heartbeat()
    assert worker_health_main() == 0


def test_worker_health_cli_exits_nonzero_when_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKER_HEARTBEAT_PATH", str(tmp_path / "missing-heartbeat"))
    assert worker_health_main() == 1


def test_heartbeat_file_never_contains_secrets(tmp_path):
    path = tmp_path / "heartbeat"
    write_heartbeat(path)
    content = path.read_text()
    # A bare float timestamp only - no colons/slashes/@ that could hint
    # at a connection string, credential, or email-shaped value.
    assert content.replace(".", "").isdigit()
