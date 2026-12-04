from __future__ import annotations

import signal
import time

from app.config import settings
from app.monitoring.logging import configure_logging, get_logger
from app.services.delivery_service import recover_and_process_due_deliveries
from app.services.outbox_service import dispatch_outbox_batch
from app.workers.delivery import deliver_notification

logger = get_logger(__name__)


def publish_notification_task(event_id: int) -> None:
    """Publish a notification event task to Celery."""
    deliver_notification.delay(event_id)


def run_outbox_dispatcher(
    *,
    poll_interval: float | None = None,
    max_iterations: int | None = None,
) -> None:
    """Poll the transactional outbox and recover overdue/abandoned deliveries."""
    configure_logging()
    settings.validate_startup_configuration()

    interval = poll_interval if poll_interval is not None else settings.OUTBOX_POLL_INTERVAL_SECONDS
    stopping = False

    def _handle_stop(signum, _frame):
        nonlocal stopping
        logger.info("Outbox dispatcher received shutdown signal", extra={"context": {"signal": signum}})
        stopping = True

    signal.signal(signal.SIGINT, _handle_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_stop)

    iteration = 0
    sweep_counter = 0
    logger.info("Outbox dispatcher started")
    while not stopping:
        iteration += 1
        try:
            dispatch_outbox_batch(publish_notification_task)
            sweep_counter += 1
            if sweep_counter >= 5:
                sweep_counter = 0
                recover_and_process_due_deliveries()
        except Exception as exc:
            logger.error(
                "Outbox dispatcher cycle error",
                extra={"error_category": "DISPATCHER_ERROR", "context": {"error": str(exc)}},
            )

        if max_iterations is not None and iteration >= max_iterations:
            break
        time.sleep(interval)

    logger.info("Outbox dispatcher stopped gracefully")


if __name__ == "__main__":
    run_outbox_dispatcher()
