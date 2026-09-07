from app.db.database import get_connection


def init_db():
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS orders (
                    id SERIAL PRIMARY KEY,
                    customer_id VARCHAR(100) NOT NULL,
                    product_id VARCHAR(100) NOT NULL,
                    quantity INTEGER NOT NULL CHECK (quantity > 0),
                    status VARCHAR(30) NOT NULL DEFAULT 'PENDING',
                    total_amount NUMERIC(10, 2) NOT NULL CHECK (total_amount >= 0),
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                """
            )

        connection.commit()

    print("Orders table initialized successfully.")


if __name__ == "__main__":
    init_db()