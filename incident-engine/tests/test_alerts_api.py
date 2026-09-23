import uuid
import pytest
from fastapi.testclient import TestClient
from app.main import app
from app.db.repository import get_incident_by_id, get_alerts_by_incident_id

client = TestClient(app)

def test_health_endpoint():
    """Verify the /health endpoint is operational and connected to database."""
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["service"] == "incident-engine"
    assert data["database"] == "connected"

def test_valid_firing_alert_creates_incident_and_persists():
    """
    Test 1 & 3:
    - Valid firing alert creates exactly one incident.
    - Created incident is persisted in both incidents and incident_alerts.
    """
    unique_service = f"test-service-{uuid.uuid4().hex[:6]}"
    alert_payload = {
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": "HighPaymentFailureRate",
                    "service": unique_service,
                    "severity": "critical",
                    "instance": "host.docker.internal:8002",
                },
                "annotations": {
                    "summary": "High payment failure rate detected",
                    "description": "Payment failure rate is 0.27 failures/s",
                },
                "startsAt": "2026-09-14T15:07:03.996Z",
                "value": "0.27",
            }
        ]
    }

    response = client.post("/api/v1/alerts", json=alert_payload)
    assert response.status_code == 201
    data = response.json()
    assert data["status"] == "success"
    assert data["processed_count"] == 1
    assert len(data["incidents"]) == 1

    incident_info = data["incidents"][0]
    assert incident_info["action"] == "CREATED"
    assert incident_info["status"] == "OPEN"
    assert incident_info["service"] == unique_service
    assert incident_info["alert_name"] == "HighPaymentFailureRate"
    assert incident_info["severity"] == "critical"
    assert incident_info["occurrences"] == 1

    incident_id = incident_info["incident_id"]

    # Verify persistence in 'incidents' table
    persisted_incident = get_incident_by_id(incident_id)
    assert persisted_incident is not None
    assert persisted_incident["incident_id"] == incident_id
    assert persisted_incident["service"] == unique_service
    assert persisted_incident["alert_name"] == "HighPaymentFailureRate"
    assert persisted_incident["status"] == "OPEN"
    assert persisted_incident["occurrences"] == 1
    assert persisted_incident["evidence"]["value"] == "0.27"

    # Verify persistence in 'incident_alerts' table
    persisted_alerts = get_alerts_by_incident_id(incident_id)
    assert len(persisted_alerts) == 1
    alert_record = persisted_alerts[0]
    assert alert_record["incident_id"] == incident_id
    assert alert_record["alert_name"] == "HighPaymentFailureRate"
    assert alert_record["service"] == unique_service
    assert alert_record["status"] == "firing"
    assert alert_record["value"] == "0.27"

def test_missing_required_alert_fields_rejected():
    """Test 2: Invalid/missing required alert fields are rejected with 422."""
    # Missing 'labels.alertname'
    invalid_payload_1 = {
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "service": "payments-service",
                    "severity": "critical"
                }
            }
        ]
    }
    resp1 = client.post("/api/v1/alerts", json=invalid_payload_1)
    assert resp1.status_code == 422

    # Missing 'labels.service'
    invalid_payload_2 = {
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": "HighPaymentFailureRate",
                    "severity": "critical"
                }
            }
        ]
    }
    resp2 = client.post("/api/v1/alerts", json=invalid_payload_2)
    assert resp2.status_code == 422

    # Missing 'status'
    invalid_payload_3 = {
        "alerts": [
            {
                "labels": {
                    "alertname": "HighPaymentFailureRate",
                    "service": "payments-service",
                    "severity": "critical"
                }
            }
        ]
    }
    resp3 = client.post("/api/v1/alerts", json=invalid_payload_3)
    assert resp3.status_code == 422

def test_single_alert_object_payload_supported():
    """Verify single alert object payload (direct format) is also accepted."""
    unique_service = f"test-single-{uuid.uuid4().hex[:6]}"
    single_payload = {
        "status": "firing",
        "labels": {
            "alertname": "HighOrderFailureRate",
            "service": unique_service,
            "severity": "critical",
        },
        "annotations": {
            "summary": "Order failure spike",
            "description": "Rate is 0.15/s",
        },
        "value": "0.15"
    }

    response = client.post("/api/v1/alerts", json=single_payload)
    assert response.status_code == 201
    data = response.json()
    assert data["status"] == "success"
    assert len(data["incidents"]) == 1
    assert data["incidents"][0]["action"] == "CREATED"
    assert data["incidents"][0]["service"] == unique_service


def test_alert_correlation_three_identical_alerts():
    """
    Correlation test:
    - 1st alert → CREATED, occurrences=1
    - 2nd alert → CORRELATED, occurrences=2
    - 3rd alert → CORRELATED, occurrences=3
    - DB has exactly 1 incident row and 3 incident_alerts rows.
    """
    unique_service = f"test-corr-{uuid.uuid4().hex[:6]}"
    alert_payload = {
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": "HighPaymentFailureRate",
                    "service": unique_service,
                    "severity": "critical",
                    "instance": "host.docker.internal:8002",
                },
                "annotations": {
                    "summary": "High payment failure rate detected",
                    "description": "Payment failure rate is 0.27 failures/s",
                },
                "startsAt": "2026-09-14T15:07:03.996Z",
                "value": "0.27",
            }
        ]
    }

    # --- 1st alert: should CREATE a new incident ---
    resp1 = client.post("/api/v1/alerts", json=alert_payload)
    assert resp1.status_code == 201
    data1 = resp1.json()
    assert data1["status"] == "success"
    assert data1["processed_count"] == 1
    assert len(data1["incidents"]) == 1
    inc1 = data1["incidents"][0]
    assert inc1["action"] == "CREATED"
    assert inc1["status"] == "OPEN"
    assert inc1["service"] == unique_service
    assert inc1["alert_name"] == "HighPaymentFailureRate"
    assert inc1["severity"] == "critical"
    assert inc1["occurrences"] == 1
    incident_id = inc1["incident_id"]

    # --- 2nd alert: should CORRELATE to existing incident ---
    resp2 = client.post("/api/v1/alerts", json=alert_payload)
    assert resp2.status_code == 200
    data2 = resp2.json()
    assert data2["status"] == "success"
    assert data2["processed_count"] == 1
    assert len(data2["incidents"]) == 1
    inc2 = data2["incidents"][0]
    assert inc2["action"] == "CORRELATED"
    assert inc2["incident_id"] == incident_id
    assert inc2["status"] == "OPEN"
    assert inc2["occurrences"] == 2

    # --- 3rd alert: should CORRELATE again ---
    resp3 = client.post("/api/v1/alerts", json=alert_payload)
    assert resp3.status_code == 200
    data3 = resp3.json()
    assert data3["status"] == "success"
    assert data3["processed_count"] == 1
    assert len(data3["incidents"]) == 1
    inc3 = data3["incidents"][0]
    assert inc3["action"] == "CORRELATED"
    assert inc3["incident_id"] == incident_id
    assert inc3["status"] == "OPEN"
    assert inc3["occurrences"] == 3

    # --- Database verification: exactly 1 incident ---
    persisted_incident = get_incident_by_id(incident_id)
    assert persisted_incident is not None
    assert persisted_incident["incident_id"] == incident_id
    assert persisted_incident["service"] == unique_service
    assert persisted_incident["alert_name"] == "HighPaymentFailureRate"
    assert persisted_incident["status"] == "OPEN"
    assert persisted_incident["occurrences"] == 3

    # --- Database verification: exactly 3 incident_alerts ---
    persisted_alerts = get_alerts_by_incident_id(incident_id)
    assert len(persisted_alerts) == 3
    for alert_record in persisted_alerts:
        assert alert_record["incident_id"] == incident_id
        assert alert_record["alert_name"] == "HighPaymentFailureRate"
        assert alert_record["service"] == unique_service
        assert alert_record["status"] == "firing"
        assert alert_record["value"] == "0.27"

