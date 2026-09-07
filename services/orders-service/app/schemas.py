from enum import Enum
from pydantic import BaseModel, Field


class OrderStatus(str, Enum):
    PENDING = "PENDING"
    PAID = "PAID"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"


class OrderCreate(BaseModel):
    customer_id: str = Field(min_length=1, max_length=100)
    product_id: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0)
    total_amount: float = Field(ge=0)


class OrderStatusUpdate(BaseModel):
    status: OrderStatus