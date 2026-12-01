from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.db.repository import (
    create_incident, create_incident_alert, create_incident_evidence, get_incident_by_id,
    resolve_incident, save_incident_investigation,
)
from app.investigation.models import (
    DiagnosticObservation, DiagnosticToolCall, InvestigationResult, InvestigationStep,
    StructuredInvestigationOutput, SupportingEvidenceItem, ValidationSummary,
)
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
    assert report["investigation_checks"] == []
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
    assert response.json()["investigation_checks"] is None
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


def test_investigation_check_outcomes_reference_only_saved_diagnostic_evidence():
    key, _ = payment_incident()
    other, _ = payment_incident()
    source = evidence(key)
    trace_marker = "private-trace-marker"
    observations = [
        ("query_prometheus_metric", "success", True, 8),
        ("query_prometheus_metric", "no_matches", True, None),
        ("check_service_alerts", "no_matches", True, 0),
        ("check_service_health", "timeout", False, None),
        ("check_service_health", "unhealthy", True, {"status_code": 503, "database_status": "unreachable"}),
    ]
    result = result_for(key, [source["evidence_id"]])
    started = datetime.now(timezone.utc) - timedelta(minutes=1)
    for turn, (tool, status, success, value) in enumerate(observations, start=1):
        evidence_id = f"evi-check-{uuid4().hex[:8]}"
        observation = DiagnosticObservation(
            evidence_id=evidence_id, tool_name=tool, success=success, observed_value=value,
            result={"status": status, "response": trace_marker, "endpoint": "/health/db"}, error=trace_marker,
            arguments={"query": trace_marker}, timestamp=started + timedelta(seconds=turn),
        )
        target = other if turn == len(observations) else key
        create_incident_evidence(target, "diagnostic_check", "tool-test", tool, value, evidence_id=evidence_id)
        result.investigation_trace.append(InvestigationStep(
            turn=turn, action="execute_tool", thought=trace_marker, observation=observation,
        ))
    result.investigation_trace.extend([
        InvestigationStep(
            turn=6, action="blocked", thought=trace_marker, tool_call=DiagnosticToolCall(tool_name=trace_marker),
        ),
        InvestigationStep(turn=7, action="finalize", thought=trace_marker),
    ])
    resolve_incident(key)
    path = f"/api/v1/incidents/{key}"
    with patch("app.main.investigate_incident", return_value=result):
        assert client.post(f"{path}/investigate").json()["postmortem_saved"] is True

    response = client.get(f"{path}/postmortem")
    assert response.status_code == 200
    checks = response.json()["investigation_checks"]
    assert checks == client.get(path).json()["investigation_checks"]
    assert [check["turn"] for check in checks] == [1, 2, 3, 4, 5, 6]
    assert [check["status"] for check in checks] == ["observed", "inconclusive", "observed", "failed", "observed", "blocked"]
    assert "sample value of 8" in checks[0]["summary"]
    assert "no matching series" in checks[1]["summary"]
    assert "0 firing alerts" in checks[2]["summary"]
    assert "timed out" in checks[3]["summary"]
    assert "/health/db endpoint returned HTTP 503" in checks[4]["summary"]
    assert "unreachable" in checks[4]["summary"]
    assert checks[0]["evidence_id"] == result.investigation_trace[0].observation.evidence_id
    assert datetime.fromisoformat(checks[0]["timestamp"]) == started + timedelta(seconds=1)
    assert checks[4]["evidence_id"] is None
    assert checks[5]["tool_name"] is None and checks[5]["evidence_id"] is None
    assert trace_marker not in response.text


def test_legacy_investigation_keeps_its_diagnosis_without_inferred_check_history():
    key, _ = payment_incident()
    source = evidence(key)
    create_incident_evidence(key, "diagnostic_check", "tool-test", "older_check", 8)
    save_incident_investigation(key, datetime.now(timezone.utc), {
        "provider": "mock", "model": "mock-model", "summary": "Payment gateway returned HTTP 503",
        "confidence": "MEDIUM", "confidence_justification": "Prometheus recorded provider errors.",
        "evidence_ids": [source["evidence_id"]], "alternative_hypotheses": [], "missing_evidence": [],
        "recommended_next_action": "Review provider logs",
    })
    resolve_incident(key)

    response = client.get(f"/api/v1/incidents/{key}/postmortem")
    assert response.status_code == 200
    assert response.json()["diagnosis"]["status"] == "reported"
    assert response.json()["investigation_checks"] is None
