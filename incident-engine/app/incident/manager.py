import uuid
from datetime import datetime, timezone
from typing import Dict, Any
from app.models.incident import AlertSignal
from app.db.repository import (
    get_active_incident_by_service_alert,
    create_incident,
    create_incident_alert,
    correlate_incident,
)

def generate_incident_id(service: str) -> str:
    """Generate a clean, readable unique incident ID."""
    timestamp_str = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    short_uuid = uuid.uuid4().hex[:6]
    clean_service = service.replace("_", "-")
    return f"inc-{clean_service}-{timestamp_str}-{short_uuid}"

def handle_firing_alert(signal: AlertSignal) -> Dict[str, Any]:
    """
    Handle a firing alert signal.
    Checks for an existing OPEN incident matching (service, alert_name).
    If one exists: correlates the alert (increments occurrences, records alert).
    If none exists: creates a new incident and logs to incident_alerts.
    """
    existing = get_active_incident_by_service_alert(signal.service, signal.alert_name)
    if existing:
        # Correlate: increment occurrences and update timestamps
        updated = correlate_incident(existing["incident_id"])

        # Record the new alert occurrence in incident_alerts
        create_incident_alert(
            incident_id=existing["incident_id"],
            alert_name=signal.alert_name,
            service=signal.service,
            severity=signal.severity,
            status=signal.status,
            value=signal.value,
            raw_payload=signal.raw_payload,
        )

        return {
            "action": "CORRELATED",
            "incident_id": updated["incident_id"],
            "status": updated["status"],
            "service": updated["service"],
            "alert_name": updated["alert_name"],
            "severity": updated["severity"],
            "occurrences": updated["occurrences"],
        }

    # Generate unique ID
    incident_id = generate_incident_id(signal.service)
    title = signal.summary or f"{signal.alert_name} on {signal.service}"
    description = signal.description or f"Alert {signal.alert_name} triggered on service {signal.service}"

    evidence = {
        "value": signal.value,
        "instance": signal.instance,
        "starts_at": signal.starts_at.isoformat() if signal.starts_at else None,
        "raw_labels": signal.raw_payload.get("labels", {}),
    }

    # 1. Create main incident record
    new_incident = create_incident(
        incident_id=incident_id,
        service=signal.service,
        alert_name=signal.alert_name,
        severity=signal.severity,
        title=title,
        description=description,
        evidence=evidence,
    )

    # 2. Store initial alert record in incident_alerts
    create_incident_alert(
        incident_id=incident_id,
        alert_name=signal.alert_name,
        service=signal.service,
        severity=signal.severity,
        status=signal.status,
        value=signal.value,
        raw_payload=signal.raw_payload,
    )

    return {
        "action": "CREATED",
        "incident_id": new_incident["incident_id"],
        "status": new_incident["status"],
        "service": new_incident["service"],
        "alert_name": new_incident["alert_name"],
        "severity": new_incident["severity"],
        "occurrences": new_incident["occurrences"],
    }

