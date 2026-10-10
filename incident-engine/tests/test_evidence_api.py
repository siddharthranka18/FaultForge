import uuid
from datetime import datetime, timezone, timedelta
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.db.repository import (
    create_incident,
    create_incident_evidence,
    get_incident_by_id,
    get_evidence_by_incident_id,
)

client = TestClient(app)


def test_get_evidence_nonexistent_incident_returns_404():
    """Requesting evidence for an unknown incident_id returns 404 Not Found."""
    fake_id = f"inc-missing-{uuid.uuid4().hex[:8]}"
    response = client.get(f"/api/v1/incidents/{fake_id}/evidence")

    assert response.status_code == 404
    body = response.json()
    assert "detail" in body
    assert fake_id in body["detail"]
    assert "not found" in body["detail"].lower()


def test_get_evidence_existing_incident_with_no_evidence():
    """An existing incident with no collected evidence returns an empty list without error."""
    incident_id = f"inc-noevi-{uuid.uuid4().hex[:6]}"
    create_incident(
        incident_id=incident_id,
        service="payments-service",
        alert_name="HighPaymentFailureRate",
        severity="critical",
        title="Payment failures detected",
        description="Incident created but telemetry not collected yet",
    )

    response = client.get(f"/api/v1/incidents/{incident_id}/evidence")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert data["incident_id"] == incident_id
    assert data["count"] == 0
    assert data["evidence"] == []


def test_get_evidence_existing_incident_with_evidence():
    """An incident with persisted evidence returns structured evidence details."""
    incident_id = f"inc-withevi-{uuid.uuid4().hex[:6]}"
    create_incident(
        incident_id=incident_id,
        service="payments-service",
        alert_name="HighPaymentFailureRate",
        severity="critical",
        title="Payment failures detected",
    )

    sample_time = datetime(2026, 10, 10, 12, 0, 0, tzinfo=timezone.utc)
    ev_record = create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failures_total",
        value=25.0,
        timestamp=sample_time,
        metadata={"job": "payments-service", "instance": "host.docker.internal:8002", "promql": "payment_failures_total"},
        description="Observed total payment failures",
    )

    response = client.get(f"/api/v1/incidents/{incident_id}/evidence")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert data["incident_id"] == incident_id
    assert data["count"] == 1
    assert len(data["evidence"]) == 1

    item = data["evidence"][0]
    assert item["evidence_id"] == ev_record["evidence_id"]
    assert item["incident_id"] == incident_id
    assert item["evidence_type"] == "metric"
    assert item["source"] == "prometheus"
    assert item["name"] == "payment_failures_total"
    assert item["value"] == 25.0
    assert item["metadata"]["job"] == "payments-service"
    assert item["metadata"]["instance"] == "host.docker.internal:8002"
    assert item["description"] == "Observed total payment failures"
    assert "timestamp" in item


def test_get_evidence_multiple_records_and_chronological_ordering():
    """Multiple evidence records are returned in chronological order by timestamp."""
    incident_id = f"inc-chrono-{uuid.uuid4().hex[:6]}"
    create_incident(
        incident_id=incident_id,
        service="orders-service",
        alert_name="HighOrderFailureRate",
        severity="critical",
        title="High Order Failure Rate",
    )

    base_time = datetime(2026, 10, 10, 10, 0, 0, tzinfo=timezone.utc)
    t1 = base_time
    t2 = base_time + timedelta(minutes=5)
    t3 = base_time + timedelta(minutes=10)

    # Insert out of order: t2, t3, then t1
    create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="orders_failed_mid",
        value=15.0,
        timestamp=t2,
        metadata={"step": 2},
    )
    create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="orders_failed_late",
        value=30.0,
        timestamp=t3,
        metadata={"step": 3},
    )
    create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="orders_failed_early",
        value=5.0,
        timestamp=t1,
        metadata={"step": 1},
    )

    response = client.get(f"/api/v1/incidents/{incident_id}/evidence")

    assert response.status_code == 200
    data = response.json()
    assert data["count"] == 3
    items = data["evidence"]

    # Verify chronological ordering (t1 -> t2 -> t3)
    assert items[0]["name"] == "orders_failed_early"
    assert items[0]["value"] == 5.0
    assert items[0]["metadata"]["step"] == 1

    assert items[1]["name"] == "orders_failed_mid"
    assert items[1]["value"] == 15.0
    assert items[1]["metadata"]["step"] == 2

    assert items[2]["name"] == "orders_failed_late"
    assert items[2]["value"] == 30.0
    assert items[2]["metadata"]["step"] == 3


def test_get_evidence_is_read_only_and_does_not_mutate_state():
    """GET /evidence only reads persisted records and never modifies incident status or occurrences."""
    incident_id = f"inc-readonly-{uuid.uuid4().hex[:6]}"
    created = create_incident(
        incident_id=incident_id,
        service="notification-service",
        alert_name="ExcessiveNotificationRetries",
        severity="warning",
        title="Excessive Retries",
    )

    # Call endpoint multiple times
    res1 = client.get(f"/api/v1/incidents/{incident_id}/evidence")
    res2 = client.get(f"/api/v1/incidents/{incident_id}/evidence")
    assert res1.status_code == 200
    assert res2.status_code == 200

    # Ensure incident in database was not touched
    inc_after = get_incident_by_id(incident_id)
    assert inc_after["status"] == "OPEN"
    assert inc_after["occurrences"] == 1
    assert inc_after["resolved_at"] is None
