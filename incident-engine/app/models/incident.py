from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, Dict, Any

@dataclass
class AlertSignal:
    alert_name: str
    service: str
    severity: str
    status: str
    instance: Optional[str] = None
    summary: Optional[str] = None
    description: Optional[str] = None
    value: Optional[str] = None
    starts_at: Optional[datetime] = None
    raw_payload: Dict[str, Any] = field(default_factory=dict)
