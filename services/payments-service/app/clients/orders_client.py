import os
import httpx
from fastapi import HTTPException
from dotenv import load_dotenv

load_dotenv()

ORDERS_SERVICE_URL = os.getenv("ORDERS_SERVICE_URL", "http://127.0.0.1:8001")

def get_order(order_id: int):
    try:
        response = httpx.get(f"{ORDERS_SERVICE_URL}/orders/{order_id}", timeout=5.0)
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Orders Service unavailable: {str(exc)}"
        )

    if response.status_code == 404:
        raise HTTPException(
            status_code=404,
            detail="Order not found"
        )
    elif response.status_code != 200:
        raise HTTPException(
            status_code=503,
            detail=f"Orders Service returned unexpected status: {response.status_code}"
        )

    return response.json()
