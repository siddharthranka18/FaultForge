import os
import threading
from contextlib import contextmanager
import psycopg
from dotenv import load_dotenv
from psycopg_pool import ConnectionPool, PoolTimeout

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")

_pool_lock = threading.Lock()
_pool: ConnectionPool | None = None
_pool_key: tuple[str, str] | None = None


def _get_pool() -> ConnectionPool:
    global _pool, _pool_key
    dsn = os.getenv("DATABASE_URL", DATABASE_URL or "")
    if not dsn:
        raise RuntimeError("DATABASE_URL is not configured")
    pgoptions = os.getenv("PGOPTIONS", "")
    key = (dsn, pgoptions)
    with _pool_lock:
        if _pool is None or _pool_key != key:
            if _pool is not None:
                _pool.close()
            # Keep min_size=0 and short max_idle so idle slots are released promptly under strict connection limits.
            _pool = ConnectionPool(
                conninfo=dsn,
                min_size=0,
                max_size=5,
                max_idle=0.2,
                timeout=1.5,
                open=True,
            )
            _pool_key = key
        return _pool


@contextmanager
def get_connection():
    dsn = os.getenv("DATABASE_URL", DATABASE_URL or "")
    if not dsn:
        raise RuntimeError("DATABASE_URL is not configured")
    try:
        with _get_pool().connection() as conn:
            try:
                yield conn
            except Exception:
                conn.rollback()
                raise
            else:
                conn.commit()
    except PoolTimeout:
        # Surface immediate Postgres connection capacity errors (e.g. TooManyConnections).
        with psycopg.connect(dsn, connect_timeout=2) as conn:
            try:
                yield conn
            except Exception:
                conn.rollback()
                raise
            else:
                conn.commit()
