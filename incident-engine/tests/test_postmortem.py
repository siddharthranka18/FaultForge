from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.db.repository import create_incident, create_incident_alert, create_incident_evidence, get_incident_by_id, resolve_incident
from app.investigation.models import InvestigationResult, StructuredInvestigationOutput, SupportingEvidenceItem, ValidationSummary
from app.main import app


client = TestClient(app)
ALERT = "HighPaymentFailureRate"


def payment_incident():
    key = f"inc-postmortem-{uuid4().hex[:12]}"
    create_incident(key, "payments-service", ALERT, "critical", "Payment failure spike")
    stamp = create_incident_alert(key, ALERT, "payments-service", "critical", "firing")
    return key, stamp["id"]


def evidence(key, value=8):
    return create_incident_evidence(key, "metric", "prometheus", "payment_gateway_503_responses_1m", value)


def result_for(key, ids, summary="Payment gateway returned HTTP 503", valid=True):
    return InvestigationResult(
        incident_id=key, validation=ValidationSummary(is_valid=valid), provider="mock", model="mock-model",
        investigation=StructuredInvestigationOutput(
            incident_id=key, suspected_root_cause=summary, confidence="MEDIUM",
            confidence_justification="Provider responses observed in Prometheus.",
            alternative_hypotheses=["A transient networking error"], missing_evidence=["Provider logs"],
            recommended_next_action="Review provider logs", supporting_evidence_ids=ids,
        ),
    )


def test_postmortem_uses_persisted_citations_and_verified_recovery():
    key, alert_id = payment_incident()
    observation = evidence(key)
    resolve_incident(key)
    recovery = create_incident_evidence(
        key, "timeline", "smoke_suite", "service_recovery",
        {"alert_name": ALERT, "alert_cleared": True, "service_check": "Fresh payment reached SUCCESS."},
    )
    result = result_for(key, [])
    result.investigation.supporting_evidence = [SupportingEvidenceItem(evidence_id=observation["evidence_id"], observed_value=8)]
    path = f"/api/v1/incidents/{key}"
    with patch("app.main.investigate_incident", return_value=result):
        saved = client.post(f"{path}/investigate")
    assert saved.status_code == 200 and saved.json()["postmortem_saved"] is True

    incident_before = get_incident_by_id(key)
    with patch("app.main.investigate_incident", side_effect=AssertionError("GET must never investigate")):
        response = client.get(f"{path}/postmortem")
        assert response.json() == client.get(f"{path}/postmortem").json()
    assert response.status_code == 200
    assert get_incident_by_id(key) == incident_before

    report = response.json()
    assert report["diagnosis"]["status"] == "reported"
    assert report["diagnosis"]["investigation"]["evidence_ids"] == [observation["evidence_id"]]
    assert report["diagnosis"]["investigation"]["missing_evidence"] == ["Provider logs"]
    assert report["recovery"]["status"] == "verified"
    assert report["recovery"]["evidence_id"] == recovery["evidence_id"]
    events = report["timeline"]
    assert [datetime.fromisoformat(row["timestamp"]) for row in events] == sorted(datetime.fromisoformat(row["timestamp"]) for row in events)
    assert {row["kind"] for row in events} >= {"detected", "alert_observed", "resolved", "evidence_observed", "investigated", "recovery_verified"}
    assert next(row for row in events if row["kind"] == "alert_observed")["alert_record_id"] == alert_id
    assert {row["evidence_id"] for row in report["evidence"]} == {observation["evidence_id"], recovery["evidence_id"]}


def test_open_missing_and_legacy_incidents():
    key, _ = payment_incident()
    path = f"/api/v1/incidents/{key}/postmortem"
    assert client.get(f"/api/v1/incidents/missing-{uuid4().hex}/postmortem").status_code == 404
    assert client.get(path).status_code == 409
    resolve_incident(key)
    response = client.get(path)
    assert response.status_code == 200
    assert response.json()["diagnosis"]["status"] == "not_recorded"
    assert response.json()["recovery"]["status"] == "not_recorded"
    assert response.json()["evidence"] == []


def test_flagged_investigation_and_pre_resolution_evidence_cannot_claim_recovery():
    key, _ = payment_incident()
    before_resolved = datetime.now(timezone.utc) - timedelta(minutes=5)
    create_incident_evidence(
        key, "timeline", "smoke_suite", "service_recovery",
        {"alert_name": ALERT, "alert_cleared": True, "service_check": "Service once responded successfully."},
        timestamp=before_resolved,
    )
    resolve_incident(key)
    with patch("app.main.investigate_incident", return_value=result_for(key, ["unknown"], valid=False)):
        response = client.post(f"/api/v1/incidents/{key}/investigate?strict=false")
    assert response.status_code == 200 and response.json()["postmortem_saved"] is False
    report = client.get(f"/api/v1/incidents/{key}/postmortem").json()
    assert report["diagnosis"]["status"] == "not_recorded"
    assert report["recovery"]["status"] == "not_recorded"


def test_missing_citation_is_unsubstantiated_and_latest_inconclusive_result_is_preserved():
    key, _ = payment_incident()
    other, _ = payment_incident()
    foreign = evidence(other)
    path = f"/api/v1/incidents/{key}"
    resolve_incident(key)

    with patch("app.main.investigate_incident", return_value=result_for(key, [foreign["evidence_id"]])):
        assert client.post(f"{path}/investigate").json()["postmortem_saved"] is True
    report = client.get(f"{path}/postmortem").json()
    assert report["diagnosis"]["status"] == "unsubstantiated"
    assert report["diagnosis"]["investigation"] is None
    assert report["evidence"] == []

    with patch("app.main.investigate_incident", return_value=result_for(key, [], summary="INCONCLUSIVE")):
        assert client.post(f"{path}/investigate").json()["postmortem_saved"] is True
    report = client.get(f"{path}/postmortem").json()
    assert report["diagnosis"]["status"] == "inconclusive"
    assert report["diagnosis"]["investigation"]["missing_evidence"] == ["Provider logs"]
