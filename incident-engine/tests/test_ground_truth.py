import uuid
from datetime import datetime, timezone
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.scenario import ScenarioGroundTruth
from app.evaluation import (
    PAYMENT_PROVIDER_FAILURE_SCENARIO,
    DATABASE_POOL_EXHAUSTION_SCENARIO,
    NOTIFICATION_RATE_LIMIT_SCENARIO,
    get_scenario,
    list_scenarios,
    build_rca_investigation_context,
    verify_rca_context_isolation,
    RCAContextIsolationError,
    evaluate_rca_prediction,
    save_scenario_to_db,
    get_scenario_from_db,
)
from app.db.repository import (
    create_incident,
    get_incident_by_id,
    create_incident_evidence,
    get_evidence_by_incident_id,
)

client = TestClient(app)


def test_ground_truth_model_required_fields_and_validation():
    """
    Requirement 1 & 2:
    Scenario/ground-truth representation must support:
    - scenario_id
    - injected_fault
    - affected_service
    - expected_root_cause
    - expected_alert
    - expected_evidence
    - created_at
    """
    ts = datetime(2026, 10, 11, 12, 0, 0, tzinfo=timezone.utc)
    scenario = ScenarioGroundTruth(
        scenario_id="scenario-test-001",
        injected_fault={"type": "network_latency", "delay_ms": 2000},
        affected_service="payments-service",
        expected_root_cause="High network latency on egress payment gateway",
        expected_alert="HighPaymentFailureRate",
        expected_evidence=["payment_failure_rate > 0.05", "payment_latency_p99 > 2s"],
        created_at=ts,
        description="Test scenario for model validation",
        metadata={"category": "network"},
    )

    assert scenario.scenario_id == "scenario-test-001"
    assert scenario.injected_fault == {"type": "network_latency", "delay_ms": 2000}
    assert scenario.affected_service == "payments-service"
    assert scenario.expected_root_cause == "High network latency on egress payment gateway"
    assert scenario.expected_alert == "HighPaymentFailureRate"
    assert scenario.expected_evidence == ["payment_failure_rate > 0.05", "payment_latency_p99 > 2s"]
    assert scenario.created_at == ts
    assert scenario.metadata == {"category": "network"}

    eval_dict = scenario.to_evaluation_dict()
    assert eval_dict["scenario_id"] == "scenario-test-001"
    assert "expected_root_cause" in eval_dict
    assert "injected_fault" in eval_dict


def test_load_deterministic_payment_provider_scenario():
    """
    Requirement 6 & 7:
    Verify that ground truth can be loaded for payment provider failure
    and has all required attributes.
    """
    scenario = get_scenario("scenario-payment-provider-failure-001")
    assert scenario is not None
    assert scenario.scenario_id == "scenario-payment-provider-failure-001"
    assert scenario.affected_service == "payments-service"
    assert scenario.expected_alert == "HighPaymentFailureRate"
    assert "payment" in scenario.expected_root_cause.lower()
    assert "503" in scenario.expected_root_cause
    assert len(scenario.expected_evidence) >= 3
    assert any("payment_failure_rate" in str(e) for e in scenario.expected_evidence)

    # Injected fault details
    fault = scenario.injected_fault
    assert isinstance(fault, dict)
    assert fault["http_status"] == 503
    assert fault["target"] == "external_payment_gateway"


def test_ground_truth_is_deterministic():
    """
    Requirement 7:
    Verify that loading ground truth repeatedly yields completely deterministic,
    immutable values without random drift or state changes.
    """
    load_1 = get_scenario("scenario-payment-provider-failure-001")
    load_2 = get_scenario("scenario-payment-provider-failure-001")

    assert load_1 is not None and load_2 is not None
    assert load_1.scenario_id == load_2.scenario_id
    assert load_1.injected_fault == load_2.injected_fault
    assert load_1.affected_service == load_2.affected_service
    assert load_1.expected_root_cause == load_2.expected_root_cause
    assert load_1.expected_alert == load_2.expected_alert
    assert load_1.expected_evidence == load_2.expected_evidence
    assert load_1.created_at == load_2.created_at
    assert load_1.metadata == load_2.metadata

    # Dict comparison
    assert load_1.to_evaluation_dict() == load_2.to_evaluation_dict()


def test_ground_truth_is_not_included_in_normal_rca_context():
    """
    Requirements 3, 4 & 7:
    The future RCA agent must receive observed telemetry evidence, NOT ground truth.
    Verify ground truth is strictly excluded and absent from the RCA context.
    """
    incident_id = f"inc-rca-test-{uuid.uuid4().hex[:6]}"
    create_incident(
        incident_id=incident_id,
        service="payments-service",
        alert_name="HighPaymentFailureRate",
        severity="critical",
        title="Payment failures detected",
        description="High payment failure rate observed on payments-service",
    )

    # Record real observed telemetry evidence
    create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failure_rate",
        value=0.25,
        metadata={"job": "payments-service"},
    )
    create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failures_total",
        value=30.0,
        metadata={"job": "payments-service"},
    )

    # Build context for the RCA agent
    rca_context = build_rca_investigation_context(incident_id)

    # 1. Verify observed evidence is present
    assert rca_context["incident_id"] == incident_id
    assert rca_context["service"] == "payments-service"
    assert rca_context["alert_name"] == "HighPaymentFailureRate"
    assert len(rca_context["observed_evidence"]) == 2
    assert rca_context["observed_evidence"][0]["name"] == "payment_failure_rate"

    # 2. Strict Check: Ground truth fields must NEVER be present
    forbidden_keys = [
        "expected_root_cause",
        "injected_fault",
        "ground_truth",
        "scenario_ground_truth",
        "evaluation_scenario",
        "scenario_id",
        "expected_evidence",
        "expected_alert",
    ]
    for key in forbidden_keys:
        assert key not in rca_context, f"Ground truth leakage: '{key}' found in RCA context!"

    # 3. Context isolation verification passes
    assert verify_rca_context_isolation(rca_context) is True


def test_context_isolation_raises_error_if_contaminated():
    """
    Verify that verify_rca_context_isolation catches and rejects any accidental
    leakage of ground truth into an RCA context.
    """
    clean_context = {
        "incident_id": "inc-clean-123",
        "service": "orders-service",
        "observed_evidence": [{"name": "order_failure_rate", "value": 0.12}],
    }
    assert verify_rca_context_isolation(clean_context) is True

    # Leaking expected_root_cause
    contaminated_1 = dict(clean_context)
    contaminated_1["expected_root_cause"] = "Postgres connection pool exhausted"
    with pytest.raises(RCAContextIsolationError) as exc:
        verify_rca_context_isolation(contaminated_1)
    assert "expected_root_cause" in str(exc.value)

    # Leaking injected_fault
    contaminated_2 = dict(clean_context)
    contaminated_2["injected_fault"] = "chaos_latency_inject"
    with pytest.raises(RCAContextIsolationError) as exc:
        verify_rca_context_isolation(contaminated_2)
    assert "injected_fault" in str(exc.value)


def test_strict_separation_from_incidents_alerts_and_evidence():
    """
    Requirement 3:
    Keep ground truth separate from:
    - incidents table/model
    - incident_alerts table/model
    - observed evidence table/model
    """
    incident_id = f"inc-sep-{uuid.uuid4().hex[:6]}"
    create_incident(
        incident_id=incident_id,
        service="payments-service",
        alert_name="HighPaymentFailureRate",
        severity="critical",
        title="Separation Test",
    )

    inc = get_incident_by_id(incident_id)
    # Incidents table must not contain ground truth columns
    assert "expected_root_cause" not in inc
    assert "injected_fault" not in inc
    assert "scenario_id" not in inc

    # Evidence API response must contain zero ground truth
    api_resp = client.get(f"/api/v1/incidents/{incident_id}/evidence")
    assert api_resp.status_code == 200
    evidence_payload = api_resp.json()
    assert "expected_root_cause" not in evidence_payload
    assert "injected_fault" not in evidence_payload


def test_evaluation_scoring_against_ground_truth():
    """
    Requirement 5:
    Ground truth is only for: evaluation, testing, scoring, and post-run analysis.
    Verifies that the evaluator scores candidate RCA predictions against Ground Truth.
    """
    scenario = get_scenario("scenario-payment-provider-failure-001")
    assert scenario is not None

    # Good prediction
    good_prediction = {
        "predicted_service": "payments-service",
        "predicted_root_cause": "Third-party payment gateway latency spike and HTTP 503 response errors",
        "identified_evidence": ["payment_failure_rate > 0.05", "payments_success_total dropping"],
        "supporting_evidence_ids": ["evi-gateway-503"],
    }
    scorecard_good = evaluate_rca_prediction(
        good_prediction,
        scenario,
        observed_evidence=[{
            "evidence_id": "evi-gateway-503",
            "evidence_type": "log",
            "source": "payments-service",
            "name": "payment_gateway_response",
            "value": {"status_code": 503},
        }],
    )
    assert scorecard_good.service_match is True
    assert scorecard_good.root_cause_keyword_match is True
    assert scorecard_good.passed is True
    assert scorecard_good.scenario_id == scenario.scenario_id

    # Incorrect prediction
    wrong_prediction = {
        "predicted_service": "orders-service",
        "predicted_root_cause": "Database connection deadlock in order service",
        "identified_evidence": ["order_cpu_high"],
    }
    scorecard_wrong = evaluate_rca_prediction(wrong_prediction, scenario)
    assert scorecard_wrong.service_match is False
    assert scorecard_wrong.root_cause_keyword_match is False
    assert scorecard_wrong.passed is False


def test_database_persistence_isolation_for_scenarios():
    """
    Verify that evaluation scenarios can be stored and retrieved from the isolated
    evaluation_scenarios table in PostgreSQL without touching incidents or evidence.
    """
    scenario = get_scenario("scenario-payment-provider-failure-001")
    assert scenario is not None

    saved = save_scenario_to_db(scenario)
    assert saved["scenario_id"] == scenario.scenario_id
    assert saved["affected_service"] == "payments-service"

    loaded = get_scenario_from_db(scenario.scenario_id)
    assert loaded is not None
    assert loaded.scenario_id == scenario.scenario_id
    assert loaded.expected_root_cause == scenario.expected_root_cause
    assert loaded.injected_fault == scenario.injected_fault
