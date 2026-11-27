import os
import psycopg
from contextlib import contextmanager
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")


def database_is_reachable() -> bool:
    """Perform a bounded read-only probe of the configured payments database."""
    try:
        with psycopg.connect(
            DATABASE_URL, autocommit=True, connect_timeout=2, options="-c statement_timeout=1000"
        ) as conn:
            conn.execute("SELECT 1")
    except psycopg.Error:
        return False
    return True


@contextmanager
def get_connection():
    conn = psycopg.connect(DATABASE_URL)
    try:
        yield conn
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.commit()
        conn.close()
