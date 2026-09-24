import uuid
from datetime import datetime, timezone
from typing import Dict, Any, Optional
from app.models.incident import AlertSignal
from app.db.repository import (
    get_active_incident_by_service_alert,
    create_incident,
    create_incident_alert,
    correlate_incident,
    get_incident_by_id,
    resolve_incident,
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

def resolve_incident_by_id(incident_id: str) -> Optional[Dict[str, Any]]:
    """
    Resolve an incident by its unique ID.
    - If incident doesn't exist: returns None.
    - If incident is OPEN: updates status to RESOLVED, sets resolved_at and updated_at, keeps occurrences unchanged.
    - If already RESOLVED: does not modify, does not reset resolved_at, returns existing incident with action='ALREADY_RESOLVED'.
    """
    # Attempt to resolve if currently OPEN
    resolved = resolve_incident(incident_id)
    if resolved:
        return {
            "action": "RESOLVED",
            "status": resolved["status"],
            "message": f"Incident {incident_id} successfully resolved.",
            "incident_id": resolved["incident_id"],
            "service": resolved["service"],
            "alert_name": resolved["alert_name"],
            "severity": resolved["severity"],
            "occurrences": resolved["occurrences"],
            "resolved_at": resolved["resolved_at"],
            "incident": resolved,
        }

    # If no OPEN incident was resolved, check if it exists
    existing = get_incident_by_id(incident_id)
    if not existing:
        return None

    if existing["status"] == "RESOLVED":
        return {
            "action": "ALREADY_RESOLVED",
            "status": existing["status"],
            "message": f"Incident {incident_id} is already resolved.",
            "incident_id": existing["incident_id"],
            "service": existing["service"],
            "alert_name": existing["alert_name"],
            "severity": existing["severity"],
            "occurrences": existing["occurrences"],
            "resolved_at": existing["resolved_at"],
            "incident": existing,
        }

    # Handle any other status safely without modifying
    return {
        "action": "NO_OP",
        "status": existing["status"],
        "message": f"Incident {incident_id} has status {existing['status']} and cannot be resolved.",
        "incident_id": existing["incident_id"],
        "service": existing["service"],
        "alert_name": existing["alert_name"],
        "severity": existing["severity"],
        "occurrences": existing["occurrences"],
        "resolved_at": existing["resolved_at"],
        "incident": existing,
    }

