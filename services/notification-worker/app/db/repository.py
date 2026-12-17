"""
repository.py — all SQL operations for the notifications table.

No SQL lives in worker.py or health.py. All DB access goes through here.
"""

from typing import List, Optional
from app.db.database import get_connection


# ---------------------------------------------------------------------------
# Column order for SELECT queries (used by all fetch functions)
# id, event_id, order_id, recipient, notification_type, message,
# status, retry_count, failure_reason, created_at, updated_at
# ---------------------------------------------------------------------------

_SELECT_COLUMNS = """
    id, event_id, order_id, recipient, notification_type, message,
    status, retry_count, failure_reason, created_at, updated_at
"""


def create_notification(
    event_id: str,
    order_id: int,
    recipient: str,
    notification_type: str,
    message: str,
    status: str,
) -> Optional[tuple]:
    """Insert a new notification row.

    Uses ON CONFLICT DO NOTHING so duplicate event_ids are silently ignored
    and the existing row is returned instead.
    """
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                INSERT INTO notifications
                    (event_id, order_id, recipient, notification_type, message, status)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (event_id) DO NOTHING
                RETURNING {_SELECT_COLUMNS};
                """,
                (event_id, order_id, recipient, notification_type, message, status),
            )
            row = cur.fetchone()
    # If ON CONFLICT triggered, fetch the existing row
    if row is None:
        row = get_notification_by_event_id(event_id)
    return row


def get_notification_by_id(notification_id: int) -> Optional[tuple]:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {_SELECT_COLUMNS} FROM notifications WHERE id = %s;",
                (notification_id,),
            )
            return cur.fetchone()


def get_notification_by_event_id(event_id: str) -> Optional[tuple]:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {_SELECT_COLUMNS} FROM notifications WHERE event_id = %s;",
                (event_id,),
            )
            return cur.fetchone()


def update_notification_status(
    event_id: str,
    status: str,
    failure_reason: Optional[str] = None,
) -> Optional[tuple]:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                UPDATE notifications
                SET status        = %s,
                    failure_reason = COALESCE(%s, failure_reason),
                    updated_at    = CURRENT_TIMESTAMP
                WHERE event_id = %s
                RETURNING {_SELECT_COLUMNS};
                """,
                (status, failure_reason, event_id),
            )
            return cur.fetchone()


def record_delivery_failure(event_id: str, reason: str, max_attempts: int) -> tuple:
    """Commit the failed attempt and its next status together before acknowledging Redis."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                UPDATE notifications
                SET retry_count = retry_count + 1,
                    status = CASE WHEN retry_count + 1 >= %s THEN 'FAILED' ELSE 'PENDING' END,
                    failure_reason = CASE WHEN retry_count + 1 >= %s THEN %s ELSE NULL END,
                    updated_at = CURRENT_TIMESTAMP
                WHERE event_id = %s
                RETURNING {_SELECT_COLUMNS};
                """,
                (max_attempts, max_attempts, reason, event_id),
            )
            row = cur.fetchone()
            if row is None:
                raise RuntimeError("Notification disappeared before its delivery outcome could be recorded")
            return row


def get_notifications(limit: int = 100) -> List[tuple]:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT {_SELECT_COLUMNS}
                FROM notifications
                ORDER BY id ASC
                LIMIT %s;
                """,
                (limit,),
            )
            return cur.fetchall()


def get_stale_pending_notifications(older_than_seconds: int = 60, limit: int = 50) -> List[tuple]:
    """Return PENDING notifications older than the threshold for outbox sweep recovery."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT {_SELECT_COLUMNS}
                FROM notifications
                WHERE status = 'PENDING'
                  AND updated_at < CURRENT_TIMESTAMP - make_interval(secs => %s)
                ORDER BY id ASC
                LIMIT %s;
                """,
                (older_than_seconds, limit),
            )
            return cur.fetchall()
