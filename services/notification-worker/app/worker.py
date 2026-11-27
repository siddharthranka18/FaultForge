"""
worker.py — FaultForge Notification Worker: Redis consumer loop.

Run with:
    python -m app.worker

This is a pure background worker. It does NOT run a web server.
The FastAPI health/API server is a separate process:

    uvicorn app.main:app --reload --port 8003

Graceful shutdown is handled via SIGTERM and KeyboardInterrupt.
"""

# ── Multiprocess metrics setup — MUST come before any prometheus_client import ──
import os
_mp_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".prometheus_multiproc")
os.environ.setdefault("PROMETHEUS_MULTIPROC_DIR", _mp_dir)
os.makedirs(os.environ["PROMETHEUS_MULTIPROC_DIR"], exist_ok=True)
# ─────────────────────────────────────────────────────────────────────────────

import logging
import signal
import time
from threading import Event, Thread
from typing import Optional

import httpx
from pydantic import ValidationError
from redis import RedisError

from app import config
from app.metrics import (
    notifications_processed_total,
    notifications_failed_total,
    notification_retries_total,
    notification_provider_responses_total,
    notification_processing_delay_seconds_total,
)
from app.db.repository import (
    create_notification,
    get_notification_by_event_id,
    update_notification_status,
    increment_retry_count,
)
from app.queue.redis_client import connect_redis, dequeue_notification, enqueue_notification
from app.schemas import NotificationJob, NotificationStatus

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
log = logging.getLogger("notification-worker")

# ── Fault injection flag is read dynamically per-job from .env ───────────────
# This allows flipping SIMULATE_NOTIFICATION_FAILURE in .env without restarting the worker,
# while also respecting worker restart if modified in process environment.
def _notification_failure_enabled() -> bool:
    from dotenv import dotenv_values
    import pathlib
    env_path = pathlib.Path(__file__).parent.parent / ".env"
    env_vals = dotenv_values(env_path) if env_path.exists() else {}
    val = env_vals.get("SIMULATE_NOTIFICATION_FAILURE")
    if val is None:
        val = os.getenv("SIMULATE_NOTIFICATION_FAILURE")
    if val is None:
        val = env_vals.get("SIMULATE_PROVIDER_FAILURE")
    if val is None:
        val = os.getenv("SIMULATE_PROVIDER_FAILURE", "false")
    return str(val).strip().lower() == "true"
# ─────────────────────────────────────────────────────────────────────────────

# ---------------------------------------------------------------------------
# Simulated notification provider
# ---------------------------------------------------------------------------

def send_notification(job: NotificationJob) -> None:
    """Deliver through the configured HTTP provider or use the local simulation."""
    # ── FaultForge fault injection ───────────────────────────────────────────
    if _notification_failure_enabled():
        raise RuntimeError(
            f"[FAULT INJECTION] Notification delivery failed — SIMULATE_NOTIFICATION_FAILURE=true for event {job.event_id}"
        )
    # ─────────────────────────────────────────────────────────────────────────

    if config.NOTIFICATION_PROVIDER_URL:
        try:
            response = httpx.post(
                config.NOTIFICATION_PROVIDER_URL,
                json=job.model_dump(mode="json", exclude={"retry_count"}),
                timeout=5.0,
            )
        except httpx.RequestError as exc:
            raise RuntimeError("Notification provider request failed without an HTTP response") from exc

        notification_provider_responses_total.labels(status_code=str(response.status_code)).inc()
        if not response.is_success:
            raise RuntimeError(f"Notification provider returned HTTP {response.status_code}")

    log.info(
        f"[provider] Notification sent — event_id={job.event_id} "
        f"type={job.notification_type} recipient={job.recipient}"
    )


# ---------------------------------------------------------------------------
# Per-job processing logic
# ---------------------------------------------------------------------------

def process_job(raw_job: dict) -> None:
    """Validate, check idempotency, and process a single notification job."""

    # 1. Validate schema
    try:
        job = NotificationJob(**raw_job)
    except ValidationError as exc:
        log.error(f"[worker] Invalid job payload — discarding: {exc}")
        return

    log.info(
        f"[worker] Processing job event_id={job.event_id} "
        f"order_id={job.order_id} retry_count={job.retry_count}"
    )

    # 2. Idempotency check
    existing = get_notification_by_event_id(job.event_id)
    if existing:
        # existing[6] is the status column (0-indexed matches _SELECT_COLUMNS order)
        existing_status = existing[6]
        if existing_status == NotificationStatus.SENT:
            log.info(
                f"[worker] Duplicate detected — event_id={job.event_id} "
                f"already SENT. Ignoring."
            )
            return
        if existing_status == NotificationStatus.FAILED:
            log.info(
                f"[worker] event_id={job.event_id} already FAILED (max retries). Ignoring."
            )
            return
        # If PENDING or PROCESSING (e.g. worker crashed mid-flight), continue processing
        log.info(
            f"[worker] Resuming processing for event_id={job.event_id} status={existing_status}"
        )
    else:
        # 3. Create initial record in DB
        create_notification(
            event_id=job.event_id,
            order_id=job.order_id,
            recipient=job.recipient,
            notification_type=job.notification_type,
            message=job.message,
            status=NotificationStatus.PENDING,
        )

    # 4. Mark as PROCESSING
    update_notification_status(job.event_id, NotificationStatus.PROCESSING)

    # 5. Optional configurable delay (for backlog scenario testing)
    if config.PROCESSING_DELAY_SECONDS > 0:
        log.info(
            f"[worker] Applying processing delay of {config.PROCESSING_DELAY_SECONDS}s "
            f"for event_id={job.event_id}"
        )
        time.sleep(config.PROCESSING_DELAY_SECONDS)
        notification_processing_delay_seconds_total.inc(config.PROCESSING_DELAY_SECONDS)

    # 6. Attempt provider call
    try:
        send_notification(job)
        update_notification_status(job.event_id, NotificationStatus.SENT)
        notifications_processed_total.inc()
        log.info(f"[worker] SUCCESS — event_id={job.event_id} marked SENT")

    except Exception as exc:
        failure_reason = str(exc)
        log.warning(
            f"[worker] Provider failure — event_id={job.event_id} "
            f"attempt={job.retry_count + 1}/{config.MAX_RETRIES}: {failure_reason}"
        )

        # Increment retry count in DB
        updated = increment_retry_count(job.event_id)
        new_retry_count = updated[7] if updated else job.retry_count + 1  # column 7 = retry_count

        if new_retry_count >= config.MAX_RETRIES:
            # Exhausted retries — mark FAILED permanently
            update_notification_status(
                job.event_id,
                NotificationStatus.FAILED,
                failure_reason=failure_reason,
            )
            notifications_failed_total.inc()
            log.error(
                f"[worker] FAILED (max retries reached) — "
                f"event_id={job.event_id} retry_count={new_retry_count}"
            )
        else:
            # Re-queue with incremented retry_count embedded in payload
            notification_retries_total.inc()
            log.info(
                f"[worker] Re-queuing event_id={job.event_id} "
                f"retry_count={new_retry_count}"
            )
            try:
                redis_client = connect_redis()
                retry_payload = job.model_dump()
                retry_payload["retry_count"] = new_retry_count
                enqueue_notification(redis_client, retry_payload)
                redis_client.close()
            except Exception as redis_exc:
                log.error(
                    f"[worker] Could not re-queue event_id={job.event_id}: {redis_exc}"
                )
            # Reset status back to PENDING so next pick-up can take over
            update_notification_status(job.event_id, NotificationStatus.PENDING)


# ---------------------------------------------------------------------------
# Main worker loop
# ---------------------------------------------------------------------------

_shutdown = False


def _handle_signal(signum, frame):
    global _shutdown
    log.info(f"[worker] Received signal {signum} — initiating graceful shutdown ...")
    _shutdown = True


def _refresh_heartbeat(done: Event) -> None:
    while not done.is_set():
        try:
            with connect_redis(socket_connect_timeout=2, socket_timeout=2) as redis:
                redis.set(config.WORKER_HEARTBEAT_KEY, 1, ex=config.WORKER_HEARTBEAT_TTL_SECONDS)
        except RedisError:
            log.debug("[worker] Could not publish heartbeat", exc_info=True)
        done.wait(5)


def run_worker() -> None:
    done = Event()
    heartbeat = Thread(target=_refresh_heartbeat, args=(done,), daemon=True)
    heartbeat.start()
    try:
        _consume_queue()
    finally:
        done.set()
        heartbeat.join(timeout=4)


def _consume_queue() -> None:
    """Connect to Redis and block-poll for notification jobs until shutdown."""
    log.info(
        f"[worker] Starting — worker_id={config.WORKER_ID} "
        f"queue={config.REDIS_QUEUE} poll_timeout={config.POLL_TIMEOUT}s "
        f"max_retries={config.MAX_RETRIES} "
        f"simulate_failure={_notification_failure_enabled()} "
        f"processing_delay={config.PROCESSING_DELAY_SECONDS}s"
    )

    redis_client: Optional[object] = None
    while not _shutdown:
        # Reconnect if needed
        if redis_client is None:
            try:
                redis_client = connect_redis()
                log.info("[worker] Redis connected.")
            except Exception as exc:
                log.error(f"[worker] Redis unavailable — retrying in 5s: {exc}")
                time.sleep(5)
                continue

        try:
            raw_job = dequeue_notification(redis_client, timeout=config.POLL_TIMEOUT)
        except Exception as exc:
            log.error(f"[worker] Redis error during dequeue — reconnecting: {exc}")
            try:
                redis_client.close()
            except Exception:
                pass
            redis_client = None
            continue

        if raw_job is None:
            # Timeout elapsed with no job — loop again
            continue

        try:
            process_job(raw_job)
        except Exception as exc:
            log.exception(f"[worker] Unhandled error processing job: {exc}")

    if redis_client:
        try:
            redis_client.close()
        except Exception:
            pass
    log.info("[worker] Worker loop stopped.")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _handle_signal)

    try:
        run_worker()
    except KeyboardInterrupt:
        log.info("[worker] KeyboardInterrupt received — shutting down.")

    log.info("[worker] Shutdown complete.")
