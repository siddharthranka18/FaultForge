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

import hashlib
import json
import logging
import signal
import time
from threading import Event, Thread

import httpx
from pydantic import ValidationError
from redis import RedisError

from app import config
from app.db.database import worker_queue_guard
from app.metrics import (
    notifications_processed_total,
    notifications_failed_total,
    notifications_dlq_total,
    notification_retries_total,
    notification_provider_responses_total,
    notification_processing_delay_seconds_total,
)
from app.db.repository import (
    create_notification,
    get_notification_by_event_id,
    get_stale_pending_notifications,
    update_notification_status,
    record_delivery_failure,
)
from app.queue.redis_client import (
    active_event_ids_in_redis,
    claim_notification,
    connect_redis,
    dead_letter_notification,
    enqueue_notification,
    finish_notification,
)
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
                headers={"Idempotency-Key": hashlib.sha256(job.event_id.encode()).hexdigest()},
                timeout=config.NOTIFICATION_PROVIDER_TIMEOUT_SECONDS,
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

def process_job(raw_job: dict) -> dict | None:
    """Persist the outcome. Return a retry payload when the claim must be requeued."""

    # 1. Validate schema
    try:
        job = NotificationJob.model_validate(raw_job)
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
        # Keep the original delivery payload stable even if an event ID was submitted twice.
        job = NotificationJob(
            event_id=existing[1], order_id=existing[2], recipient=existing[3],
            notification_type=existing[4], message=existing[5], retry_count=existing[7],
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
    if update_notification_status(job.event_id, NotificationStatus.PROCESSING) is None:
        raise RuntimeError("Notification disappeared before processing")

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
    except RuntimeError as exc:
        failure_reason = str(exc)
        log.warning(
            f"[worker] Provider failure — event_id={job.event_id} "
            f"attempt={job.retry_count + 1}/{config.MAX_RETRIES}: {failure_reason}"
        )

        updated = record_delivery_failure(job.event_id, failure_reason, config.MAX_RETRIES)
        if updated[6] == NotificationStatus.FAILED:
            notifications_failed_total.inc()
            return None
        return {**job.model_dump(mode="json"), "retry_count": updated[7]}

    # A DB failure after the provider accepted the request must leave the claim intact.
    if update_notification_status(job.event_id, NotificationStatus.SENT) is None:
        raise RuntimeError("Notification disappeared before delivery could be recorded")
    notifications_processed_total.inc()
    log.info(f"[worker] SUCCESS — event_id={job.event_id} marked SENT")
    return None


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
    log.info("[worker] Starting %s for queue %s", config.WORKER_ID, config.REDIS_QUEUE)
    while not _shutdown:
        try:
            with worker_queue_guard() as verify_guard:
                if verify_guard is not None:
                    with connect_redis() as redis:
                        _consume_queue(redis, verify_guard)
        except Exception:
            log.exception("[worker] Queue session failed; any unfinished claim will be resumed")
        if not _shutdown:
            time.sleep(2)


def compute_retry_backoff_seconds(retry_count: int) -> float:
    """Calculate exponential retry backoff delay in seconds, capped at RETRY_BACKOFF_MAX_SECONDS."""
    if config.RETRY_BACKOFF_BASE_SECONDS <= 0:
        return 0.0
    exponent = max(0, retry_count - 1)
    return min(config.RETRY_BACKOFF_MAX_SECONDS, config.RETRY_BACKOFF_BASE_SECONDS * (2 ** exponent))


def sweep_stale_pending_outbox(redis) -> int:
    """Re-enqueue PENDING notifications missing from Redis (recovers after Redis restarts)."""
    stale_rows = get_stale_pending_notifications(older_than_seconds=config.OUTBOX_SWEEP_AGE_SECONDS)
    if not stale_rows:
        return 0
    in_redis = active_event_ids_in_redis(redis)
    requeued = 0
    for row in stale_rows:
        event_id = row[1]
        if event_id in in_redis:
            continue
        enqueue_notification(redis, {
            "event_id": event_id,
            "order_id": row[2],
            "recipient": row[3],
            "notification_type": row[4],
            "message": row[5],
            "retry_count": row[7],
        })
        requeued += 1
    if requeued:
        log.info("[worker] Outbox sweeper re-enqueued %d stale PENDING job(s)", requeued)
    return requeued


_claim_crash_counts: dict[str, int] = {}


def _consume_queue(redis, verify_guard) -> None:
    done = Event()
    heartbeat = Thread(target=_refresh_heartbeat, args=(done,), daemon=True)
    heartbeat.start()
    last_sweep_at = 0.0
    try:
        while not _shutdown:
            verify_guard()
            now = time.monotonic()
            if (now - last_sweep_at) >= config.OUTBOX_SWEEP_INTERVAL_SECONDS:
                try:
                    sweep_stale_pending_outbox(redis)
                except Exception:
                    log.debug("[worker] Outbox sweep skipped due to error", exc_info=True)
                last_sweep_at = now

            claim = claim_notification(redis)
            if claim is None:
                continue
            verify_guard()
            try:
                raw_job = json.loads(claim)
            except json.JSONDecodeError as exc:
                log.warning("[worker] Moving invalid JSON claim to DLQ")
                dead_letter_notification(redis, claim, f"invalid_json: {exc}")
                notifications_dlq_total.inc()
                continue

            try:
                NotificationJob.model_validate(raw_job)
            except ValidationError as exc:
                log.warning("[worker] Moving schema-invalid claim to DLQ: %s", exc)
                dead_letter_notification(redis, claim, f"validation_error: {exc}")
                notifications_dlq_total.inc()
                continue

            try:
                retry = process_job(raw_job)
            except Exception as exc:
                _claim_crash_counts[claim] = _claim_crash_counts.get(claim, 0) + 1
                if _claim_crash_counts[claim] >= config.MAX_POISON_ATTEMPTS:
                    log.error(
                        "[worker] Claim failed %d consecutive times (%s); moving to DLQ",
                        _claim_crash_counts[claim],
                        exc,
                    )
                    dead_letter_notification(redis, claim, f"poison_pill: {exc}")
                    notifications_dlq_total.inc()
                    _claim_crash_counts.pop(claim, None)
                    continue
                raise

            _claim_crash_counts.pop(claim, None)
            verify_guard()
            delay = compute_retry_backoff_seconds(retry.get("retry_count", 1)) if retry is not None else 0.0
            finish_notification(redis, claim, retry, delay_seconds=delay)
            if retry is not None:
                notification_retries_total.inc()
    finally:
        done.set()
        heartbeat.join(timeout=4)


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
