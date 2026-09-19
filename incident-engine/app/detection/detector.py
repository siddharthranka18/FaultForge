from datetime import datetime
from typing import Optional
from app.models.schemas import AlertItem
from app.models.incident import AlertSignal

def normalize_alert(alert: AlertItem) -> AlertSignal:
    """Normalize an incoming AlertItem schema into the internal AlertSignal domain model."""
    starts_at_dt: Optional[datetime] = None
    if alert.startsAt:
        try:
            # Handle ISO timestamps like 2026-09-14T15:07:03.996Z
            starts_at_dt = datetime.fromisoformat(alert.startsAt.replace("Z", "+00:00"))
        except Exception:
            starts_at_dt = None

    val_str = str(alert.value) if alert.value is not None else None

    return AlertSignal(
        alert_name=alert.labels.alertname,
        service=alert.labels.service,
        severity=alert.labels.severity,
        status=alert.status.lower(),
        instance=alert.labels.instance,
        summary=alert.annotations.summary if alert.annotations else None,
        description=alert.annotations.description if alert.annotations else None,
        value=val_str,
        starts_at=starts_at_dt,
        raw_payload=alert.model_dump(),
    )
