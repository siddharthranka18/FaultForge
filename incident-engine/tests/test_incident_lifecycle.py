import uuid
import pytest
from fastapi.testclient import TestClient
from app.main import app
from app.db.repository import get_incident_by_id, get_alerts_by_incident_id

client = TestClient(app)

def test_resolve_open_incident_success():
    """
    Test resolving an active OPEN incident:
    - Status changes from OPEN to RESOLVED.
    - resolved_at is populated with a valid timestamp.
    - updated_at is updated.
    - incident_id and occurrences remain unchanged.
    - Change is persisted in the database.
    """
    unique_service = f"test-lifecycle-{uuid.uuid4().hex[:6]}"
    alert_payload = {
        "status": "firing",
        "labels": {
            "alertname": "HighLatency",
            "service": unique_service,
            "severity": "high",
        },
        "annotations": {
            "summary": "Service latency spiked above 500ms",
        },
        "value": "520ms"
    }

    # 1. Create OPEN incident
    create_resp = client.post("/api/v1/alerts", json=alert_payload)
    assert create_resp.status_code == 201
    create_data = create_resp.json()
    incident_id = create_data["incidents"][0]["incident_id"]

    # Verify initial DB state: OPEN, resolved_at is None
    initial_db = get_incident_by_id(incident_id)
    assert initial_db is not None
    assert initial_db["status"] == "OPEN"
    assert initial_db["resolved_at"] is None
    assert initial_db["occurrences"] == 1

    # 2. Call POST /api/v1/incidents/{incident_id}/resolve
    resolve_resp = client.post(f"/api/v1/incidents/{incident_id}/resolve")
    assert resolve_resp.status_code == 200
    resolve_data = resolve_resp.json()

    assert resolve_data["status"] == "RESOLVED"
    assert resolve_data["action"] == "RESOLVED"
    assert resolve_data["incident_id"] == incident_id
    assert resolve_data["service"] == unique_service
    assert resolve_data["alert_name"] == "HighLatency"
    assert resolve_data["occurrences"] == 1
    assert resolve_data["resolved_at"] is not None
    assert "successfully resolved" in resolve_data["message"]

    # 3. Verify persistence in DB
    updated_db = get_incident_by_id(incident_id)
    assert updated_db is not None
    assert updated_db["incident_id"] == incident_id
    assert updated_db["status"] == "RESOLVED"
    assert updated_db["occurrences"] == 1
    assert updated_db["resolved_at"] is not None
    assert updated_db["updated_at"] is not None


def test_resolve_nonexistent_incident_returns_404():
    """
    Test resolving a non-existent incident:
    - Returns HTTP 404 response.
    - No incident is created or modified.
    """
    fake_id = f"inc-nonexistent-{uuid.uuid4().hex[:8]}"
    resp = client.post(f"/api/v1/incidents/{fake_id}/resolve")
    assert resp.status_code == 404
    data = resp.json()
    assert fake_id in data["detail"]

    # Verify DB has no record for this ID
    assert get_incident_by_id(fake_id) is None


def test_already_resolved_incident_handled_safely():
    """
    Test calling resolve on an already-resolved incident:
    - Safe idempotent response.
    - Does not modify incident.
    - Does not reset resolved_at timestamp.
    - Occurrences remain unchanged.
    """
    unique_service = f"test-already-res-{uuid.uuid4().hex[:6]}"
    alert_payload = {
        "status": "firing",
        "labels": {
            "alertname": "MemoryLeakDetected",
            "service": unique_service,
            "severity": "critical",
        },
        "annotations": {
            "summary": "Container memory usage > 90%",
        },
        "value": "94%"
    }

    # Create incident (occurrences = 1)
    client.post("/api/v1/alerts", json=alert_payload)
    # Correlate once (occurrences = 2)
    resp2 = client.post("/api/v1/alerts", json=alert_payload)
    incident_id = resp2.json()["incidents"][0]["incident_id"]
    assert resp2.json()["incidents"][0]["occurrences"] == 2

    # First resolution: OPEN -> RESOLVED
    first_resolve = client.post(f"/api/v1/incidents/{incident_id}/resolve")
    assert first_resolve.status_code == 200
    first_data = first_resolve.json()
    assert first_data["action"] == "RESOLVED"
    assert first_data["status"] == "RESOLVED"
    first_resolved_at = first_data["resolved_at"]
    assert first_resolved_at is not None

    db_after_first = get_incident_by_id(incident_id)
    first_db_resolved_at = db_after_first["resolved_at"]
    first_db_updated_at = db_after_first["updated_at"]

    # Second resolution: should handle safely without updating resolved_at
    second_resolve = client.post(f"/api/v1/incidents/{incident_id}/resolve")
    assert second_resolve.status_code == 200
    second_data = second_resolve.json()
    assert second_data["action"] == "ALREADY_RESOLVED"
    assert second_data["status"] == "RESOLVED"
    assert "already resolved" in second_data["message"]
    assert second_data["occurrences"] == 2

    # Verify DB: resolved_at was NOT reset or modified
    db_after_second = get_incident_by_id(incident_id)
    assert db_after_second["status"] == "RESOLVED"
    assert db_after_second["resolved_at"] == first_db_resolved_at
    assert db_after_second["updated_at"] == first_db_updated_at
    assert db_after_second["occurrences"] == 2


def test_firing_alert_after_resolution_creates_new_incident():
    """
    Test correlation lifecycle across resolution:
    Alert #1 -> CREATE incident-001 -> OPEN (occurrences=1)
    Alert #2 -> CORRELATED to incident-001 (occurrences=2)
    Resolve incident-001 -> RESOLVED
    Alert #3 -> CREATE incident-002 -> OPEN (occurrences=1)
    """
    unique_service = f"test-post-res-{uuid.uuid4().hex[:6]}"
    alert_payload = {
        "status": "firing",
        "labels": {
            "alertname": "DatabaseConnectionTimeout",
            "service": unique_service,
            "severity": "critical",
        },
        "annotations": {
            "summary": "DB pool exhausted",
        },
        "value": "pool_size=0"
    }

    # --- Step 1: Alert #1 -> CREATE incident-001 ---
    resp1 = client.post("/api/v1/alerts", json=alert_payload)
    assert resp1.status_code == 201
    inc1_info = resp1.json()["incidents"][0]
    assert inc1_info["action"] == "CREATED"
    assert inc1_info["status"] == "OPEN"
    assert inc1_info["occurrences"] == 1
    incident_id_1 = inc1_info["incident_id"]

    # --- Step 2: Alert #2 -> CORRELATE to incident-001 ---
    resp2 = client.post("/api/v1/alerts", json=alert_payload)
    assert resp2.status_code == 200
    inc2_info = resp2.json()["incidents"][0]
    assert inc2_info["action"] == "CORRELATED"
    assert inc2_info["incident_id"] == incident_id_1
    assert inc2_info["status"] == "OPEN"
    assert inc2_info["occurrences"] == 2

    # Verify DB state for incident-001 before resolution
    inc1_db = get_incident_by_id(incident_id_1)
    assert inc1_db["status"] == "OPEN"
    assert inc1_db["occurrences"] == 2
    assert inc1_db["resolved_at"] is None

    # --- Step 3: Resolve incident-001 ---
    resolve_resp = client.post(f"/api/v1/incidents/{incident_id_1}/resolve")
    assert resolve_resp.status_code == 200
    assert resolve_resp.json()["status"] == "RESOLVED"
    assert resolve_resp.json()["occurrences"] == 2

    inc1_db_resolved = get_incident_by_id(incident_id_1)
    assert inc1_db_resolved["status"] == "RESOLVED"
    assert inc1_db_resolved["occurrences"] == 2
    assert inc1_db_resolved["resolved_at"] is not None

    # --- Step 4: Alert #3 -> MUST CREATE incident-002 (NOT correlate to incident-001) ---
    resp3 = client.post("/api/v1/alerts", json=alert_payload)
    assert resp3.status_code == 201
    inc3_info = resp3.json()["incidents"][0]
    assert inc3_info["action"] == "CREATED"
    assert inc3_info["status"] == "OPEN"
    assert inc3_info["occurrences"] == 1
    incident_id_2 = inc3_info["incident_id"]

    # Verify that incident-002 is a NEW and different incident
    assert incident_id_2 != incident_id_1

    # --- Step 5: Database verifications ---
    # Incident 1 remains RESOLVED with occurrences = 2
    inc1_final = get_incident_by_id(incident_id_1)
    assert inc1_final["status"] == "RESOLVED"
    assert inc1_final["occurrences"] == 2
    assert inc1_final["resolved_at"] is not None

    # Incident 2 is OPEN with occurrences = 1
    inc2_final = get_incident_by_id(incident_id_2)
    assert inc2_final["status"] == "OPEN"
    assert inc2_final["occurrences"] == 1
    assert inc2_final["resolved_at"] is None

    # Alerts verification: incident 1 has 2 alerts, incident 2 has 1 alert
    inc1_alerts = get_alerts_by_incident_id(incident_id_1)
    assert len(inc1_alerts) == 2

    inc2_alerts = get_alerts_by_incident_id(incident_id_2)
    assert len(inc2_alerts) == 1
