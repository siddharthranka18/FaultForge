import uuid
from datetime import datetime, timezone
from typing import Dict, Any, Optional
from app.models.incident import AlertSignal
from app.db.repository import (
    upsert_open_incident_with_alert,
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
    Handle a firing alert signal atomically.
    Uses a transaction-scoped PostgreSQL advisory lock on (service, alert_name)
    so concurrent webhook/poller arrivals never create duplicate OPEN incidents.
    """
    candidate_id = generate_incident_id(signal.service)
    title = signal.summary or f"{signal.alert_name} on {signal.service}"
    description = signal.description or f"Alert {signal.alert_name} triggered on service {signal.service}"

    evidence = {
        "value": signal.value,
        "instance": signal.instance,
        "starts_at": signal.starts_at.isoformat() if signal.starts_at else None,
        "raw_labels": signal.raw_payload.get("labels", {}),
    }

    incident = upsert_open_incident_with_alert(
        candidate_incident_id=candidate_id,
        service=signal.service,
        alert_name=signal.alert_name,
        severity=signal.severity,
        title=title,
        description=description,
        evidence=evidence,
        alert_status=signal.status,
        alert_value=signal.value,
        raw_payload=signal.raw_payload,
    )

    return {
        "action": "CREATED" if incident["created"] else "CORRELATED",
        "incident_id": incident["incident_id"],
        "status": incident["status"],
        "service": incident["service"],
        "alert_name": incident["alert_name"],
        "severity": incident["severity"],
        "occurrences": incident["occurrences"],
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

