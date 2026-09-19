from typing import List, Union
from fastapi import FastAPI, HTTPException, Response, status
from app.db.database import get_connection
from app.models.schemas import (
    AlertsRequest,
    AlertmanagerWebhookPayload,
    AlertItem,
    AlertsResponse,
    IncidentActionDetail,
)
from app.detection.detector import normalize_alert
from app.incident.manager import handle_firing_alert

app = FastAPI(title="FaultForge Incident Engine", version="1.0.0")

@app.get("/health")
def health_check():
    """Health check verifying Incident Engine and PostgreSQL connectivity."""
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1;")
                cur.fetchone()
        return {
            "status": "ok",
            "service": "incident-engine",
            "database": "connected"
        }
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Database connection failed: {exc}"
        )

@app.post("/api/v1/alerts", response_model=AlertsResponse, status_code=status.HTTP_200_OK)
def receive_alerts(payload: AlertsRequest, response: Response):
    """
    Ingest Prometheus / Alertmanager-style alert events.
    Normalizes alerts, creates new incidents if none active for (service, alert_name),
    and stores alerts in incident_alerts.
    """
    if isinstance(payload, AlertmanagerWebhookPayload):
        alert_items = payload.alerts
    elif isinstance(payload, AlertItem):
        alert_items = [payload]
    else:
        raise HTTPException(status_code=422, detail="Unsupported payload format")

    results: List[IncidentActionDetail] = []
    has_created = False

    for item in alert_items:
        signal = normalize_alert(item)
        if signal.status == "firing":
            outcome = handle_firing_alert(signal)
            if outcome.get("action") == "CREATED":
                has_created = True
            results.append(IncidentActionDetail(**outcome))

    if has_created:
        response.status_code = status.HTTP_201_CREATED

    return AlertsResponse(
        status="success",
        processed_count=len(alert_items),
        incidents=results
    )
