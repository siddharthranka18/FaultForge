from datetime import datetime
from typing import Optional, Dict, Any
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

def normalize_prometheus_alert(prom_alert: Dict[str, Any], episode_id: Optional[str] = None) -> AlertSignal:
    """
    Normalize an incoming Prometheus API alert dictionary (from GET /api/v1/alerts)
    into the internal AlertSignal domain model.
    """
    labels = prom_alert.get("labels", {})
    annotations = prom_alert.get("annotations", {})

    active_at_str = prom_alert.get("activeAt")
    starts_at_dt: Optional[datetime] = None
    if active_at_str:
        try:
            clean_ts = active_at_str.replace("Z", "+00:00")
            if "." in clean_ts:
                base, rest = clean_ts.split(".", 1)
                if "+" in rest:
                    frac, tz = rest.split("+", 1)
                    clean_ts = f"{base}.{frac[:6]}+{tz}"
                elif "-" in rest:
                    frac, tz = rest.split("-", 1)
                    clean_ts = f"{base}.{frac[:6]}-{tz}"
                else:
                    clean_ts = f"{base}.{rest[:6]}"
            starts_at_dt = datetime.fromisoformat(clean_ts)
        except Exception:
            starts_at_dt = None

    val = prom_alert.get("value")
    val_str = str(val) if val is not None else None

    raw_payload = dict(prom_alert)
    if episode_id:
        raw_payload["episode_id"] = episode_id
        raw_payload["source"] = "prometheus_poller"

    return AlertSignal(
        alert_name=labels.get("alertname") or labels.get("alert_name", ""),
        service=labels.get("service", ""),
        severity=labels.get("severity", "unknown"),
        status=str(prom_alert.get("state", "firing")).lower(),
        instance=labels.get("instance"),
        summary=annotations.get("summary"),
        description=annotations.get("description"),
        value=val_str,
        starts_at=starts_at_dt,
        raw_payload=raw_payload,
    )
