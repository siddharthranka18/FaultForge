import psycopg
from contextlib import contextmanager
from contextvars import ContextVar
from app import config

_worker_session: ContextVar[psycopg.Connection | None] = ContextVar("notification_worker_session", default=None)


@contextmanager
def worker_queue_guard():
    """Serialize consumers of the same queue until this PostgreSQL session ends."""
    with psycopg.connect(config.DATABASE_URL, autocommit=True, connect_timeout=5) as conn:
        acquired = conn.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))",
            (f"faultforge:notification-worker:{config.REDIS_QUEUE}",),
        ).fetchone()[0]
        if not acquired:
            yield None
            return
        token = _worker_session.set(conn)
        try:
            yield lambda: conn.execute("SELECT 1")
        finally:
            _worker_session.reset(token)


@contextmanager
def get_connection():
    """Use the worker's guarded session for its transactions, or open an API connection."""
    guarded = _worker_session.get()
    if guarded is not None:
        with guarded.transaction():
            yield guarded
        return
    with psycopg.connect(config.DATABASE_URL) as conn:
        yield conn
