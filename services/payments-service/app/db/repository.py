from typing import List, Optional
from app.db.database import get_connection

def create_payment(order_id: int, amount: float) -> tuple:
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO payments (order_id, amount, status)
                VALUES (%s, %s, %s)
                RETURNING id, order_id, amount, status, transaction_reference, failure_reason, created_at, updated_at;
                """,
                (order_id, amount, "PENDING")
            )
            return cursor.fetchone()

def get_payments() -> List[tuple]:
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, order_id, amount, status, transaction_reference, failure_reason, created_at, updated_at
                FROM payments
                ORDER BY id ASC;
                """
            )
            return cursor.fetchall()

def get_payment_by_id(payment_id: int) -> Optional[tuple]:
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, order_id, amount, status, transaction_reference, failure_reason, created_at, updated_at
                FROM payments
                WHERE id = %s;
                """,
                (payment_id,)
            )
            return cursor.fetchone()

def get_payment_by_order_id(order_id: int) -> Optional[tuple]:
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, order_id, amount, status, transaction_reference, failure_reason, created_at, updated_at
                FROM payments
                WHERE order_id = %s;
                """,
                (order_id,)
            )
            return cursor.fetchone()

def update_payment_status(payment_id: int, status: str, transaction_reference: Optional[str] = None, failure_reason: Optional[str] = None) -> Optional[tuple]:
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE payments
                SET status = %s,
                    transaction_reference = COALESCE(%s, transaction_reference),
                    failure_reason = COALESCE(%s, failure_reason),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                RETURNING id, order_id, amount, status, transaction_reference, failure_reason, created_at, updated_at;
                """,
                (status, transaction_reference, failure_reason, payment_id)
            )
            return cursor.fetchone()
