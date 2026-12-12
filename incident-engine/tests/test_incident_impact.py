from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.main import app


START = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
END = START + timedelta(seconds=45)


def sample(name, value, offset, evidence_id, **fields):
    return {
        "name": name, "value": value, "timestamp": START + timedelta(seconds=offset),
        "evidence_id": evidence_id, "evidence_type": "metric", "source": "prometheus", **fields,
    }


def stub_history(monkeypatch, service, alert, records, resolved_at=END):
    incident = {
        "incident_id": "inc-impact", "title": alert, "description": None,
        "service": service, "alert_name": alert, "severity": "warning", "occurrences": 3,
        "status": "RESOLVED" if resolved_at else "OPEN",
        "detected_at": START.replace(tzinfo=None), "resolved_at": resolved_at,
    }
    monkeypatch.setattr("app.main.get_incident_by_id", lambda _: incident)
    monkeypatch.setattr("app.incident.postmortem.get_latest_incident_investigation", lambda _: None)
    monkeypatch.setattr("app.incident.postmortem.get_alerts_by_incident_id", lambda _: [])
    monkeypatch.setattr("app.incident.postmortem.get_evidence_by_incident_id", lambda _: records)


@pytest.mark.parametrize(("service", "alert", "metric", "unit", "window"), [
    ("payments-service", "HighPaymentFailureRate", "payment_gateway_503_responses_1m", "responses", 60),
    ("orders-service", "OrderProcessingTimeouts", "orders_processing_timeouts_1m", "timeouts", 60),
    ("notification-service", "NotificationQueueBacklog", "notification_queue_depth", "jobs", None),
])
def test_impact_uses_peak_saved_sample_within_the_incident(monkeypatch, service, alert, metric, unit, window):
    records = [
        sample(metric, 50, -1, "before"),
        sample(metric, 6, 2, "peak"),
        sample(metric, 60, 46, "after"),
        sample(metric, 75, 3, "failed", metadata={"success": False}),
        sample(metric, 90, 4, "other-job", metadata={"job": "other-service"}),
        sample(metric, 99, 10, "other-source") | {"source": "fixture"},
        sample(metric, True, 12, "boolean"),
        sample(metric, 2, 15, "later"),
    ]
    stub_history(monkeypatch, service, alert, records)

    client = TestClient(app)
    report = client.get("/api/v1/incidents/inc-impact/postmortem")
    assert report.status_code == 200
    impact = report.json()["impact"]
    assert client.get("/api/v1/incidents/inc-impact").json()["impact"] == impact
    assert impact["duration_seconds"] == 45
    observed, missing = impact["metrics"]
    assert observed["name"] == metric
    assert observed["value"] == 6 and observed["evidence_id"] == "peak"
    assert observed["unit"] == unit and observed["window_seconds"] == window
    assert datetime.fromisoformat(observed["timestamp"]) == START + timedelta(seconds=2)
    assert missing["value"] is None and missing["evidence_id"] is None


def test_open_incident_reports_a_measured_zero_without_a_final_duration(monkeypatch):
    stub_history(monkeypatch, "payments-service", "HighPaymentFailureRate", [
        sample("payment_failure_rate", 0, 0, "zero"),
    ], resolved_at=None)
    impact = TestClient(app).get("/api/v1/incidents/inc-impact").json()["impact"]
    assert impact["duration_seconds"] is None
    rate = next(metric for metric in impact["metrics"] if metric["name"] == "payment_failure_rate")
    assert rate["value"] == 0 and rate["evidence_id"] == "zero"
