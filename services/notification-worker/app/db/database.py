import psycopg
from contextlib import contextmanager
from app import config


@contextmanager
def get_connection():
    """Context manager that yields a psycopg connection.

    Commits on clean exit, rolls back on exception, always closes.
    """
    conn = psycopg.connect(config.DATABASE_URL)
    try:
        yield conn
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.commit()
        conn.close()
