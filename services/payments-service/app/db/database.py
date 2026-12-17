import os
import threading
from contextlib import contextmanager
from time import monotonic
import psycopg
from dotenv import load_dotenv
from psycopg_pool import ConnectionPool

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")
DB_PROBE_CACHE_SECONDS = float(os.getenv("DB_PROBE_CACHE_SECONDS", "2.0"))

_pool_lock = threading.Lock()
_pool: ConnectionPool | None = None
_pool_key: tuple[str | None, str] | None = None

_probe_lock = threading.Lock()
_probe_cached_result: bool | None = None
_probe_cached_at: float = 0.0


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
            _pool = ConnectionPool(
                conninfo=dsn,
                min_size=1,
                max_size=10,
                timeout=5.0,
                open=True,
            )
            _pool_key = key
        return _pool


def reset_probe_cache() -> None:
    global _probe_cached_result, _probe_cached_at
    with _probe_lock:
        _probe_cached_result = None
        _probe_cached_at = 0.0


def database_is_reachable() -> bool:
    """Perform a bounded read-only probe of the configured payments database (with short TTL cache)."""
    global _probe_cached_result, _probe_cached_at
    now = monotonic()
    if DB_PROBE_CACHE_SECONDS > 0:
        with _probe_lock:
            if _probe_cached_result is not None and (now - _probe_cached_at) < DB_PROBE_CACHE_SECONDS:
                return _probe_cached_result

    reachable = True
    try:
        with psycopg.connect(
            DATABASE_URL, autocommit=True, connect_timeout=2, options="-c statement_timeout=1000"
        ) as conn:
            conn.execute("SELECT 1")
    except psycopg.Error:
        reachable = False

    if DB_PROBE_CACHE_SECONDS > 0:
        with _probe_lock:
            _probe_cached_result = reachable
            _probe_cached_at = monotonic()
    return reachable


@contextmanager
def get_connection():
    with _get_pool().connection() as conn:
        try:
            yield conn
        except Exception:
            conn.rollback()
            raise
        else:
            conn.commit()
