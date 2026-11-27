"""
init_db.py — create the notifications table inside faultforge_notifications.

The database itself must already exist. Create it with:

    docker exec faultforge-postgres psql -U faultforge \
        -c "CREATE DATABASE faultforge_notifications;"

Then run this module once:

    python -m app.db.init_db
"""

import psycopg
from app import config

CREATE_NOTIFICATIONS_TABLE = """
CREATE TABLE IF NOT EXISTS notifications (
    id                SERIAL PRIMARY KEY,
    event_id          VARCHAR(100) UNIQUE NOT NULL,
    order_id          INTEGER NOT NULL,
    recipient         VARCHAR(255) NOT NULL,
    notification_type VARCHAR(30) NOT NULL,
    message           TEXT NOT NULL,
    status            VARCHAR(20) NOT NULL,
    retry_count       INTEGER NOT NULL DEFAULT 0,
    failure_reason    TEXT,
    created_at        TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at        TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def init_db() -> None:
    print("[init_db] Connecting to the notification database ...")
    conn = psycopg.connect(config.DATABASE_URL)
    try:
        with conn.cursor() as cur:
            cur.execute(CREATE_NOTIFICATIONS_TABLE)
        conn.commit()
        print("[init_db] notifications table ready.")
    finally:
        conn.close()


if __name__ == "__main__":
    init_db()
