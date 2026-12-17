"""
health.py — FastAPI router providing health checks and the job-submission endpoint.

All four routes are defined here and included in the main FastAPI app
created in worker.py.
"""

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

from app.metrics import notifications_queued_total, notifications_queue_failed_total
from app.schemas import NotificationJob, NotificationStatus
from app.db.database import get_connection
from app.db.repository import create_notification
from app.queue.redis_client import connect_redis, enqueue_notification

router = APIRouter()


# ---------------------------------------------------------------------------
# Health endpoints
# ---------------------------------------------------------------------------

@router.get("/health", tags=["health"])
def health():
    return {"status": "ok", "service": "notification-worker"}


@router.get("/health/db", tags=["health"])
def health_db():
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1;")
                cur.fetchone()
        return {"status": "ok", "service": "notification-worker", "database": "connected"}
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Database connection failed: {exc}",
        )


@router.get("/health/redis", tags=["health"])
def health_redis():
    try:
        client = connect_redis()
        client.close()
        return {"status": "ok", "service": "notification-worker", "redis": "connected"}
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Redis connection failed: {exc}",
        )


# ---------------------------------------------------------------------------
# Job submission endpoint (dev/testing only — pushes to Redis, never processes inline)
# ---------------------------------------------------------------------------

@router.post("/notifications", status_code=202, tags=["queue"])
def submit_notification(job: NotificationJob):
    """Persist PENDING in PostgreSQL first (outbox durability), then push onto Redis.

    Returns 202 Accepted. The actual processing is done by the worker loop.
    This endpoint NEVER processes the notification itself.
    """
    try:
        create_notification(
            event_id=job.event_id,
            order_id=job.order_id,
            recipient=job.recipient,
            notification_type=job.notification_type.value,
            message=job.message,
            status=NotificationStatus.PENDING.value,
        )
    except Exception as exc:
        notifications_queue_failed_total.inc()
        raise HTTPException(
            status_code=503,
            detail=f"Database unavailable — cannot persist notification job: {exc}",
        )

    try:
        client = connect_redis()
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Redis unavailable — cannot enqueue job: {exc}",
        )

    try:
        enqueue_notification(client, job.model_dump())
    except Exception as exc:
        notifications_queue_failed_total.inc()
        raise HTTPException(status_code=500, detail=f"Enqueue failed: {exc}")
    finally:
        client.close()

    notifications_queued_total.inc()
    return JSONResponse(
        status_code=202,
        content={"status": "queued", "event_id": job.event_id},
    )
