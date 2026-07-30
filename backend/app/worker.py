"""MED-007 notification worker entrypoint. Invocation: `python -m
app.worker`. Polls the outbox in bounded batches, sleeps a fixed short
interval, repeats, and shuts down gracefully on SIGTERM - finishes the
current batch, never claims a new one (see tasks/current/task.md "Worker
foundation"). PostgreSQL is the sole source of truth; no Redis/Celery/RQ/
ARQ dependency."""

import logging
import signal
import time
from types import FrameType

from app.core.config import get_settings
from app.core.worker_heartbeat import write_heartbeat
from app.db.session import SessionLocal
from app.services.notification_transport import CaptureNotificationTransport
from app.services.notification_worker_service import (
    DEFAULT_POLL_INTERVAL_SECONDS,
    NotificationWorkerService,
)

logger = logging.getLogger("notifications")


def _install_signal_handlers(worker: NotificationWorkerService) -> None:
    def _handle(_signum: int, _frame: FrameType | None) -> None:
        logger.info(
            "Worker %s received shutdown signal - finishing current batch.", worker.worker_id
        )
        worker.request_shutdown()

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)


def main() -> None:
    settings = get_settings()
    # The development-safe transport is the only transport this task
    # wires by default in any environment (see "Development transports")
    # - a future real provider is a separate, explicitly-scoped task.
    transport = CaptureNotificationTransport()
    worker = NotificationWorkerService(SessionLocal, settings, transport)
    _install_signal_handlers(worker)

    logger.info("Notification worker %s starting.", worker.worker_id)
    while not worker.shutdown_requested:
        claimed = worker.run_claim_cycle()
        # MED-008: a bare timestamp touch proving the loop is alive and
        # actually executing claim cycles - see app.core.worker_heartbeat
        # and app.worker_health (the Docker healthcheck entrypoint).
        write_heartbeat()
        if claimed == 0:
            time.sleep(DEFAULT_POLL_INTERVAL_SECONDS)
    logger.info("Notification worker %s stopped.", worker.worker_id)


if __name__ == "__main__":
    main()
