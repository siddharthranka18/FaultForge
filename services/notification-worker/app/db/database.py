import os
import threading
from contextlib import contextmanager
from contextvars import ContextVar
import psycopg
from psycopg_pool import ConnectionPool
from app import config

_worker_session: ContextVar[psycopg.Connection | None] = ContextVar("notification_worker_session", default=None)

_pool_lock = threading.Lock()
_pool: ConnectionPool | None = None
_pool_key: tuple[str, str] | None = None


def _get_api_pool() -> ConnectionPool:
    global _pool, _pool_key
    dsn = config.DATABASE_URL
    pgoptions = os.getenv("PGOPTIONS", "")
    key = (dsn, pgoptions)
    with _pool_lock:
        if _pool is None or _pool_key != key:
            if _pool is not None:
                _pool.close()
            _pool = ConnectionPool(
                conninfo=dsn,
                min_size=1,
                max_size=10,
                timeout=5.0,
                open=True,
            )
            _pool_key = key
        return _pool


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
    """Use the worker's guarded session for its transactions, or borrow from the API pool."""
    guarded = _worker_session.get()
    if guarded is not None:
        with guarded.transaction():
            yield guarded
        return
    with _get_api_pool().connection() as conn:
        try:
            yield conn
        except Exception:
            conn.rollback()
            raise
        else:
            conn.commit()
