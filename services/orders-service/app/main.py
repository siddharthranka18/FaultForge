import os
import time

from psycopg.errors import TooManyConnections
from psycopg import Error as DatabaseError
from psycopg import OperationalError
from fastapi import FastAPI, HTTPException
from prometheus_fastapi_instrumentator import Instrumentator
from app.metrics import (
    orders_created_total, orders_failed_total,
    orders_db_connection_rejections_total, orders_processing_timeouts_total,
)
from app.db.database import get_connection
from app.db.repository import (
    create_order,
    get_orders,
    get_order_by_id,
    update_order_status,
)
from app.schemas import OrderCreate, OrderStatusUpdate

app = FastAPI(title="FaultForge Orders Service")
ORDER_PROCESSING_DELAY_SECONDS = float(os.getenv("ORDER_PROCESSING_DELAY_SECONDS", "0"))
ORDER_PROCESSING_TIMEOUT_SECONDS = float(os.getenv("ORDER_PROCESSING_TIMEOUT_SECONDS", "1"))

Instrumentator().instrument(app).expose(app)


# ── Fault injection flag is read dynamically per-request from .env ────────────
# This allows flipping SIMULATE_ORDER_FAILURE in .env without restarting uvicorn.
def _order_failure_enabled() -> bool:
    from dotenv import dotenv_values
    import pathlib
    env_path = pathlib.Path(__file__).parent.parent / ".env"
    return dotenv_values(env_path).get("SIMULATE_ORDER_FAILURE", "false").lower() == "true"
# ─────────────────────────────────────────────────────────────────────────────


@app.get("/health")
def health_check():
    return {
        "status": "ok",
        "service": "orders-service"
    }


@app.get("/health/db")
def database_readiness():
    try:
        with get_connection() as connection:
            connection.execute("SELECT id FROM orders LIMIT 0")
    except (DatabaseError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail="Orders database unavailable") from exc
    return {"status": "ok", "service": "orders-service"}


@app.post("/orders")
def create_order_endpoint(order: OrderCreate):
    if _order_failure_enabled():
        orders_failed_total.inc()
        raise HTTPException(
            status_code=500,
            detail="[FAULT INJECTION] Order creation failed — SIMULATE_ORDER_FAILURE=true",
        )

    if ORDER_PROCESSING_DELAY_SECONDS > 0:
        time.sleep(min(ORDER_PROCESSING_DELAY_SECONDS, ORDER_PROCESSING_TIMEOUT_SECONDS))
        if ORDER_PROCESSING_DELAY_SECONDS > ORDER_PROCESSING_TIMEOUT_SECONDS:
            orders_failed_total.inc()
            orders_processing_timeouts_total.inc()
            raise HTTPException(status_code=504, detail="Order processing deadline exceeded")

    try:
        created_order = create_order(
            customer_id=order.customer_id,
            product_id=order.product_id,
            quantity=order.quantity,
            total_amount=order.total_amount,
        )
    except Exception as exc:
        orders_failed_total.inc()
        # libpq connection startup errors may have no SQLSTATE attached.
        if isinstance(exc, TooManyConnections) or (
            isinstance(exc, OperationalError) and "too many connections for role" in str(exc).lower()
        ):
            orders_db_connection_rejections_total.inc()
            raise HTTPException(status_code=503, detail="No available orders database connection slots") from exc
        raise HTTPException(status_code=500, detail=f"Order creation failed: {exc}")

    orders_created_total.inc()

    return {
        "id": created_order[0],
        "customer_id": created_order[1],
        "product_id": created_order[2],
        "quantity": created_order[3],
        "status": created_order[4],
        "total_amount": float(created_order[5]),
        "created_at": created_order[6],
        "updated_at": created_order[7],
    }
@app.get("/orders")
def list_orders():
    orders = get_orders()
    return [
        {
            "id": order[0],
            "customer_id": order[1],
            "product_id": order[2],
            "quantity": order[3],
            "status": order[4],
            "total_amount": float(order[5]),
            "created_at": order[6],
            "updated_at": order[7],
        }
        for order in orders
    ]

@app.get("/orders/{order_id}")
def get_order(order_id: int):
    order = get_order_by_id(order_id)

    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")

    return {
        "id": order[0],
        "customer_id": order[1],
        "product_id": order[2],
        "quantity": order[3],
        "status": order[4],
        "total_amount": float(order[5]),
        "created_at": order[6],
        "updated_at": order[7],
    }


@app.patch("/orders/{order_id}/status")
def update_status(order_id: int, order_update: OrderStatusUpdate):
    order = update_order_status(
        order_id,
        order_update.status.value,
    )

    if order is None:
        raise HTTPException(
            status_code=404,
            detail="Order not found",
        )

    return {
        "id": order[0],
        "customer_id": order[1],
        "product_id": order[2],
        "quantity": order[3],
        "status": order[4],
        "total_amount": float(order[5]),
        "created_at": order[6],
        "updated_at": order[7],
    }
