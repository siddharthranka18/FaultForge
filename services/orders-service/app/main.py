
from fastapi import FastAPI, HTTPException
from prometheus_fastapi_instrumentator import Instrumentator
from app.metrics import orders_created_total, orders_failed_total
from app.db.repository import (
    create_order,
    get_orders,
    get_order_by_id,
    update_order_status,
)
from app.schemas import OrderCreate, OrderStatusUpdate

app = FastAPI(title="FaultForge Orders Service")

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


@app.post("/orders")
def create_order_endpoint(order: OrderCreate):
    if _order_failure_enabled():
        orders_failed_total.inc()
        raise HTTPException(
            status_code=500,
            detail="[FAULT INJECTION] Order creation failed — SIMULATE_ORDER_FAILURE=true",
        )

    try:
        created_order = create_order(
            customer_id=order.customer_id,
            product_id=order.product_id,
            quantity=order.quantity,
            total_amount=order.total_amount,
        )
    except Exception as exc:
        orders_failed_total.inc()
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