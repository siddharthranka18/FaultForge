from enum import Enum
from pydantic import BaseModel, Field


class NotificationStatus(str, Enum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    SENT = "SENT"
    FAILED = "FAILED"


class NotificationType(str, Enum):
    ORDER_CONFIRMED = "ORDER_CONFIRMED"
    PAYMENT_SUCCESS = "PAYMENT_SUCCESS"
    PAYMENT_FAILED = "PAYMENT_FAILED"


class NotificationJob(BaseModel):
    event_id: str = Field(min_length=1, max_length=100)
    order_id: int = Field(gt=0)
    recipient: str = Field(min_length=1, max_length=255)
    notification_type: NotificationType
    message: str = Field(min_length=1)
    # Internal retry tracking — incremented by the worker on failure
    retry_count: int = Field(default=0, ge=0)
