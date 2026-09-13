import os
import string
import random
from typing import List, Optional
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Response
from prometheus_client import CollectorRegistry, generate_latest, CONTENT_TYPE_LATEST
from prometheus_fastapi_instrumentator import Instrumentator
from app.metrics import (
    payments_created_total,
    payments_creation_failed_total,
    payment_attempts_total,
    payments_success_total,
    payment_failures_total,
)
from app.schemas import PaymentCreate, PaymentResponse, PaymentStatus
from app.db.database import get_connection
from app.db.repository import (
    create_payment,
    get_payments,
    get_payment_by_id,
    get_payment_by_order_id,
    update_payment_status,
)
from app.clients.orders_client import get_order

load_dotenv()

# ── Fault injection flag is read dynamically per-request from .env ────────────
# This allows flipping SIMULATE_PAYMENT_FAILURE in .env without restarting uvicorn.
def _payment_failure_enabled() -> bool:
    from dotenv import dotenv_values
    import pathlib
    env_path = pathlib.Path(__file__).parent.parent / ".env"
    return dotenv_values(env_path).get("SIMULATE_PAYMENT_FAILURE", "false").lower() == "true"
# ─────────────────────────────────────────────────────────────────────────────

app = FastAPI(title="FaultForge Payments Service")

Instrumentator().instrument(app).expose(app)

def generate_transaction_reference() -> str:
    return "txn_" + "".join(random.choices(string.ascii_letters + string.digits, k=16))

@app.get("/health")
def health_check():
    return {
        "status": "ok",
        "service": "payments-service"
    }

@app.get("/health/db")
def health_check_db():
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1;")
                cur.fetchone()
        return {
            "status": "ok",
            "service": "payments-service",
            "database": "connected"
        }
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Database connection failed: {str(exc)}"
        )

def format_payment(payment_tuple: tuple) -> dict:
    if not payment_tuple:
        return None
    return {
        "id": payment_tuple[0],
        "order_id": payment_tuple[1],
        "amount": float(payment_tuple[2]),
        "status": payment_tuple[3],
        "transaction_reference": payment_tuple[4],
        "failure_reason": payment_tuple[5],
        "created_at": payment_tuple[6],
        "updated_at": payment_tuple[7]
    }

@app.post("/payments", response_model=PaymentResponse)
def create_payment_endpoint(payment: PaymentCreate):
    # Verify order exists
    order = get_order(payment.order_id)

    # Amount validation
    if float(order["total_amount"]) != payment.amount:
        raise HTTPException(
            status_code=400,
            detail=f"Amount mismatch. Order total is {order['total_amount']}, but payment is {payment.amount}."
        )

    try:
        created_tuple = create_payment(payment.order_id, payment.amount)
    except Exception as exc:
        payments_creation_failed_total.inc()
        raise HTTPException(status_code=500, detail=f"Payment creation failed: {exc}")

    payments_created_total.inc()
    return format_payment(created_tuple)

@app.get("/payments", response_model=List[PaymentResponse])
def list_payments():
    payments = get_payments()
    return [format_payment(p) for p in payments]

@app.get("/payments/{payment_id}", response_model=PaymentResponse)
def get_payment(payment_id: int):
    payment = get_payment_by_id(payment_id)
    if not payment:
        raise HTTPException(status_code=404, detail="Payment not found")
    return format_payment(payment)

@app.get("/payments/order/{order_id}", response_model=PaymentResponse)
def get_payment_by_order(order_id: int):
    payment = get_payment_by_order_id(order_id)
    if not payment:
        raise HTTPException(status_code=404, detail="Payment not found")
    return format_payment(payment)

@app.post("/payments/{payment_id}/process", response_model=PaymentResponse)
def process_payment(payment_id: int, simulate_failure: Optional[bool] = Query(False)):
    payment_tuple = get_payment_by_id(payment_id)
    if not payment_tuple:
        raise HTTPException(status_code=404, detail="Payment not found")

    payment = format_payment(payment_tuple)
    current_status = payment["status"]

    if current_status == PaymentStatus.SUCCESS:
        return payment

    if current_status != PaymentStatus.PENDING and current_status != PaymentStatus.PROCESSING:
        return payment

    # Set to PROCESSING
    update_payment_status(payment_id, PaymentStatus.PROCESSING.value)

    payment_attempts_total.inc()

    # ── FaultForge fault injection ───────────────────────────────────────────
    if _payment_failure_enabled():
        update_payment_status(
            payment_id,
            PaymentStatus.FAILED.value,
            failure_reason="[FAULT INJECTION] Simulated payment processor outage",
        )
        payment_failures_total.inc()
        raise HTTPException(
            status_code=500,
            detail="[FAULT INJECTION] Payment processor unavailable — SIMULATE_PAYMENT_FAILURE=true",
        )
    # ─────────────────────────────────────────────────────────────────────────

    if simulate_failure:
        failure_tuple = update_payment_status(
            payment_id,
            PaymentStatus.FAILED.value,
            failure_reason="Simulated payment processor failure"
        )
        payment_failures_total.inc()
        return format_payment(failure_tuple)
    else:
        success_tuple = update_payment_status(
            payment_id,
            PaymentStatus.SUCCESS.value,
            transaction_reference=generate_transaction_reference()
        )
        payments_success_total.inc()
        return format_payment(success_tuple)
