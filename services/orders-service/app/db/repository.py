from app.db.database import get_connection


def create_order(
    customer_id: str,
    product_id: str,
    quantity: int,
    total_amount: float,
):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO orders
                    (customer_id, product_id, quantity, total_amount)
                VALUES
                    (%s, %s, %s, %s)
                RETURNING
                    id,
                    customer_id,
                    product_id,
                    quantity,
                    status,
                    total_amount,
                    created_at,
                    updated_at;
                """,
                (
                    customer_id,
                    product_id,
                    quantity,
                    total_amount,
                ),
            )

            return cursor.fetchone()


def get_orders():
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT
                    id,
                    customer_id,
                    product_id,
                    quantity,
                    status,
                    total_amount,
                    created_at,
                    updated_at
                FROM orders
                ORDER BY id;
                """
            )

            return cursor.fetchall()


def get_order_by_id(order_id: int):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT
                    id,
                    customer_id,
                    product_id,
                    quantity,
                    status,
                    total_amount,
                    created_at,
                    updated_at
                FROM orders
                WHERE id = %s;
                """,
                (order_id,)
            )

            return cursor.fetchone()


def update_order_status(order_id: int, status: str):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE orders
                SET status = %s,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                RETURNING
                    id,
                    customer_id,
                    product_id,
                    quantity,
                    status,
                    total_amount,
                    created_at,
                    updated_at;
                """,
                (status, order_id),
            )

            return cursor.fetchone()