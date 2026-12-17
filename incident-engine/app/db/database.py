import os
import threading
from contextlib import contextmanager
from dotenv import load_dotenv
from psycopg_pool import ConnectionPool

load_dotenv()

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://faultforge:faultforge_dev@127.0.0.1:15433/faultforge_incidents",
)

_pool_lock = threading.Lock()
_pool: ConnectionPool | None = None
_pool_key: tuple[str, str] | None = None


def _get_pool() -> ConnectionPool:
    global _pool, _pool_key
    dsn = os.getenv("DATABASE_URL", DATABASE_URL)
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


def close_pool() -> None:
    global _pool, _pool_key
    with _pool_lock:
        if _pool is not None:
            _pool.close()
            _pool = None
            _pool_key = None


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
