"""
FaultForge — Root-Cause Evaluation Benchmark Regression Tests (Phase 8).

Verifies the 12 core requirements for the Root-Cause Evaluation Benchmark:
1. Correct root-cause evaluation.
2. Incorrect root-cause evaluation.
3. Partial and inconclusive diagnosis handling.
4. Ground-truth isolation from the agent.
5. Failed fault injection handling.
6. Incident generation failure handling.
7. Evidence validation failures.
8. Gemini / API failure handling.
9. Aggregated metrics calculation.
10. Reproducible scenario execution.
11. Benchmark result persistence.
12. Existing investigation API compatibility.
"""

from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch
import uuid

import pytest

from app.models.scenario import ScenarioGroundTruth
from app.evaluation import (
    ScenarioRegistry,
    get_scenario,
    list_scenarios,
    build_rca_investigation_context,
    verify_rca_context_isolation,
    RCAContextIsolationError,
    DiagnosisCorrectness,
    FailureStage,
    EvidenceQualityMetrics,
    DiagnosticEfficiencyMetrics,
    RCAScorecard,
    evaluate_rca_prediction,
    BenchmarkScenarioResult,
    BenchmarkReport,
    BenchmarkRunner,
    DeterministicBenchmarkMockProvider,
    PAYMENT_PROVIDER_FAILURE_SCENARIO,
    DATABASE_POOL_EXHAUSTION_SCENARIO,
    NOTIFICATION_RATE_LIMIT_SCENARIO,
    PAYMENTS_DB_UNREACHABLE_SCENARIO,
    ORDERS_SERVICE_LATENCY_SCENARIO,
)
from app.investigation import (
    ConfidenceLevel,
    SupportingEvidenceItem,
    StructuredInvestigationOutput,
    InvestigationResult,
    DiagnosticAgent,
    investigate_incident,
    LLMProvider,
)
from app.investigation.exceptions import (
    ProviderTimeoutError,
    ProviderRateLimitError,
    GroundTruthLeakageError,
)
from app.db.repository import create_incident, create_incident_evidence


# ============================================================================
# 1. Correct Root-Cause Evaluation
# ============================================================================

def test_correct_root_cause_evaluation():
    """Verify that an agent correctly identifying the causal mechanism is rated CORRECT."""
    scenario = get_scenario("scenario-payment-provider-failure-001")
    assert scenario is not None

    correct_prediction = {
        "predicted_service": "payments-service",
        "predicted_root_cause": "Third-party payment gateway latency spike and HTTP 503 response errors causing transaction processing failures",
        "confidence": "HIGH",
        "confidence_justification": "The payment service logged a 503 from the upstream gateway",
        "identified_evidence": ["payment_failure_rate > 0.05", "payments_success_total dropping to near zero"],
        "supporting_evidence_ids": ["evi-gateway-503"],
    }

    scorecard = evaluate_rca_prediction(
        correct_prediction,
        scenario,
        observed_evidence=[{
            "evidence_id": "evi-gateway-503",
            "evidence_type": "log",
            "source": "payments-service",
            "name": "payment_gateway_response",
            "value": {"status_code": 503, "request_id": "payment-test-request"},
        }],
    )
    assert scorecard.service_match is True
    assert scorecard.correctness == DiagnosisCorrectness.CORRECT
    assert scorecard.passed is True
    assert scorecard.confidence == "HIGH"
    assert scorecard.confidence_calibrated is True
    assert scorecard.high_confidence_and_correct is True


@pytest.mark.parametrize(
    ("status_code", "cited_id", "validation_passed"),
    [(200, "evi-gateway", True), (503, "evi-other", True), (503, "evi-gateway", False)],
)
def test_payment_provider_claim_needs_valid_cited_503_observation(status_code, cited_id, validation_passed):
    evidence = {
        "evidence_id": "evi-gateway",
        "evidence_type": "log",
        "source": "payments-service",
        "name": "payment_gateway_response",
        "value": {"status_code": status_code},
    }
    prediction = {
        "predicted_service": "payments-service",
        "predicted_root_cause": "Payment gateway HTTP 503 responses caused the failed payments",
        "confidence": "HIGH",
        "supporting_evidence": [{"evidence_id": cited_id, "observed_value": {"status_code": 503}}],
        "validation": {"is_valid": validation_passed},
    }

    scorecard = evaluate_rca_prediction(
        prediction, PAYMENT_PROVIDER_FAILURE_SCENARIO, observed_evidence=[evidence]
    )

    assert scorecard.correctness == DiagnosisCorrectness.INCONCLUSIVE
    assert scorecard.passed is False
    assert scorecard.confidence_calibrated is False


@pytest.mark.parametrize(("count", "expected"), [
    (0, DiagnosisCorrectness.INCONCLUSIVE),
    (4.2, DiagnosisCorrectness.CORRECT),
])
def test_payment_provider_claim_can_cite_observed_prometheus_503_responses(count, expected):
    prediction = {
        "predicted_service": "payments-service",
        "predicted_root_cause": "Payment gateway HTTP 503 responses caused payment failures",
        "supporting_evidence_ids": ["evi-provider-responses"],
    }
    observations = [{
        "evidence_id": "evi-provider-responses",
        "evidence_type": "metric",
        "source": "prometheus",
        "name": "payment_gateway_503_responses_1m",
        "value": count,
        "metadata": {"job": "payments-service", "status_code": "503"},
    }]

    scorecard = evaluate_rca_prediction(
        prediction, PAYMENT_PROVIDER_FAILURE_SCENARIO, observed_evidence=observations
    )

    assert scorecard.correctness == expected
    assert scorecard.passed == (expected == DiagnosisCorrectness.CORRECT)


@pytest.mark.parametrize("provider_responses", [0, 6.2])
def test_notification_throttling_requires_observed_provider_429s(provider_responses):
    scenario = get_scenario("scenario-notification-rate-limit-003")
    prediction = {
        "predicted_service": "notification-service",
        "predicted_root_cause": "The notification provider returned HTTP 429 causing retries",
        "supporting_evidence_ids": ["evi-retries", "evi-provider"],
    }
    observations = [
        {"evidence_id": "evi-retries", "source": "prometheus", "name": "notification_retry_rate", "value": 0.2},
        {
            "evidence_id": "evi-provider", "evidence_type": "metric", "source": "prometheus",
            "name": "notification_provider_429_responses_1m", "value": provider_responses,
            "metadata": {"job": "notification-service", "status_code": "429"},
        },
    ]

    scorecard = evaluate_rca_prediction(prediction, scenario, observed_evidence=observations)

    expected = DiagnosisCorrectness.CORRECT if provider_responses else DiagnosisCorrectness.INCONCLUSIVE
    assert scorecard.correctness == expected
    assert scorecard.passed == bool(provider_responses)


@pytest.mark.parametrize(("scenario_id", "diagnosis", "metric", "observed"), [
    ("scenario-orders-db-pool-exhaustion-002", "Orders database connection slots were exhausted", "orders_db_connection_rejections_1m", 4),
    ("scenario-orders-service-latency-005", "Order processing exceeded its deadline", "orders_processing_timeouts_1m", 4),
    ("scenario-notification-worker-crash-006", "Notification worker unavailable", "notification_worker_heartbeat_up", 0),
    ("scenario-redis-queue-backlog-007", "Notification processing delay built a queue backlog", "notification_processing_delay_seconds_1m", 12),
])
def test_new_service_cases_require_their_causal_observation(scenario_id, diagnosis, metric, observed):
    scenario = get_scenario(scenario_id)
    prediction = {
        "predicted_service": scenario.affected_service,
        "predicted_root_cause": diagnosis,
        "supporting_evidence_ids": ["evi-test"],
    }
    evidence = {"evidence_id": "evi-test", "source": "prometheus", "name": metric, "value": observed}
    assert evaluate_rca_prediction(prediction, scenario, observed_evidence=[evidence]).passed
    scorecard = evaluate_rca_prediction(prediction, scenario, observed_evidence=[dict(evidence, value=0 if observed else 1)])
    assert scorecard.correctness == DiagnosisCorrectness.INCONCLUSIVE
    assert not scorecard.passed


@pytest.mark.parametrize("reached_service", [False, True])
def test_payment_database_causal_credit_requires_database_error_from_reachable_service(reached_service):
    import httpx
    from app.investigation.tools.health_tool import CheckServiceHealthTool

    probe = CheckServiceHealthTool()
    with patch("httpx.Client.get") as get:
        if reached_service:
            get.return_value = httpx.Response(503, json={
                "detail": {"status": "error", "service": "payments-service", "database": "unreachable"},
            })
        else:
            get.side_effect = httpx.ConnectError("Connection refused")
        observation = probe.execute(service_name="payments-service", endpoint="/health/db")

    scenario = get_scenario("scenario-payments-db-unreachable-004")
    prediction = {
        "predicted_service": "payments-service",
        "predicted_root_cause": "The payments service could not reach its PostgreSQL database",
        "supporting_evidence_ids": [observation.evidence_id],
    }
    scorecard = evaluate_rca_prediction(prediction, scenario, observed_evidence=[observation.to_evidence_dict()])

    assert observation.success == reached_service
    expected = DiagnosisCorrectness.CORRECT if reached_service else DiagnosisCorrectness.INCONCLUSIVE
    assert scorecard.correctness == expected
    assert scorecard.passed == reached_service


# ============================================================================
# 2. Incorrect Root-Cause Evaluation
# ============================================================================

def test_incorrect_root_cause_evaluation():
    """Verify that wrong service or wrong causal mechanism is rated INCORRECT."""
    scenario = get_scenario("scenario-payment-provider-failure-001")
    assert scenario is not None

    # Case A: Wrong service
    wrong_service_prediction = {
        "predicted_service": "orders-service",
        "predicted_root_cause": "Database connection pool exhausted in orders service",
        "confidence": "HIGH",
    }
    scorecard_a = evaluate_rca_prediction(wrong_service_prediction, scenario)
    assert scorecard_a.service_match is False
    assert scorecard_a.correctness == DiagnosisCorrectness.INCORRECT
    assert scorecard_a.passed is False
    assert scorecard_a.confidence_calibrated is False
    assert scorecard_a.high_confidence_and_correct is False

    # Case B: Correct service, but completely wrong causal mechanism
    wrong_cause_prediction = {
        "predicted_service": "payments-service",
        "predicted_root_cause": "payments-service host running out of disk space due to unbounded log rotation",
        "confidence": "HIGH",
    }
    scorecard_b = evaluate_rca_prediction(wrong_cause_prediction, scenario)
    assert scorecard_b.service_match is True
    assert scorecard_b.correctness == DiagnosisCorrectness.INCORRECT
    assert scorecard_b.passed is False


# ============================================================================
# 3. Partial and Inconclusive Diagnosis Handling
# ============================================================================

def test_partial_and_inconclusive_diagnosis_handling():
    """Verify that partial explanations and inconclusive statements are properly classified."""
    scenario = get_scenario("scenario-payment-provider-failure-001")
    assert scenario is not None

    # Case A: Partial diagnosis (identifies service and general latency, but not the external payment gateway)
    partial_prediction = {
        "predicted_service": "payments-service",
        "predicted_root_cause": "Performance degradation and elevated request latency causing transaction errors on payments-service",
        "confidence": "MEDIUM",
        "identified_evidence": ["payment_failure_rate > 0.05"],
    }
    scorecard_partial = evaluate_rca_prediction(partial_prediction, scenario)
    assert scorecard_partial.service_match is True
    assert scorecard_partial.correctness == DiagnosisCorrectness.PARTIAL
    assert scorecard_partial.passed is False
    # In Phase 8, calibrated medium confidence with partial understanding is valid
    assert scorecard_partial.confidence_calibrated is True

    # Case B: Inconclusive diagnosis (agent honestly declared evidence scarce or inconclusive)
    inconclusive_prediction = {
        "predicted_service": "payments-service",
        "predicted_root_cause": "Unable to determine root cause due to inconclusive telemetry observations",
        "confidence": "LOW",
        "identified_evidence": [],
    }
    scorecard_inconclusive = evaluate_rca_prediction(inconclusive_prediction, scenario)
    assert scorecard_inconclusive.correctness == DiagnosisCorrectness.INCONCLUSIVE
    assert scorecard_inconclusive.passed is False
    assert scorecard_inconclusive.confidence_calibrated is True
    assert scorecard_inconclusive.high_confidence_and_correct is False


def test_inconclusive_diagnosis_with_keyword_overlap_does_not_pass():
    scenario = get_scenario("scenario-payment-provider-failure-001")
    prediction = {
        "predicted_service": "payments-service",
        "predicted_root_cause": (
            "Inconclusive: third-party gateway latency and response errors were not established as the cause."
        ),
        "confidence": "LOW",
    }

    scorecard = evaluate_rca_prediction(prediction, scenario)

    assert scorecard.root_cause_keyword_match is True
    assert scorecard.correctness == DiagnosisCorrectness.INCONCLUSIVE
    assert scorecard.passed is False


def test_live_payment_smoke_diagnosis_is_inconclusive():
    observations = [
        {"evidence_id": "evi-metric-20261127140523-9269e5", "name": "payment_failures_total", "value": 8},
        {"evidence_id": "evi-metric-20261127140523-7b081c", "name": "payment_attempts_total", "value": 8},
        {"evidence_id": "evi-metric-20261127140524-3af829", "name": "payments_success_total", "value": 0},
        {"evidence_id": "evi-metric-20261127140524-a92e0c", "name": "payment_failure_rate", "value": 0.13},
        {"evidence_id": "evi-diag-hlth-1d9f4380", "name": "payments-service_health", "value": {"status_code": 200}},
        {"evidence_id": "evi-diag-alrt-6b13a3d6", "name": "payments-service_active_alerts", "value": 1},
    ]
    prediction = {
        "predicted_service": "payments-service",
        "investigation": {
            "suspected_root_cause": (
                "External payment gateway integration failure or internal transaction handling error causing "
                "100% payment processing failures while the database remains fully connected."
            ),
            "confidence": "MEDIUM",
            "supporting_evidence_ids": [record["evidence_id"] for record in observations],
        },
        "validation": {"is_valid": True},
    }

    scorecard = evaluate_rca_prediction(
        prediction, PAYMENT_PROVIDER_FAILURE_SCENARIO, observed_evidence=observations
    )

    assert scorecard.correctness == DiagnosisCorrectness.INCONCLUSIVE
    assert scorecard.passed is False
    assert scorecard.confidence_calibrated is False
    assert "No cited observation" in scorecard.notes


# ============================================================================
# 4. Ground-Truth Isolation from the Agent
# ============================================================================

def test_ground_truth_isolation_from_agent():
    """Verify that scenario ground truth is never passed to or leaked into agent context or prompts."""
    scenario = get_scenario("scenario-payment-provider-failure-001")
    assert scenario is not None

    clean_context = {
        "incident_id": "inc-isol-test-001",
        "service": "payments-service",
        "alert_name": "HighPaymentFailureRate",
        "observed_evidence": [{"evidence_id": "evi-1", "name": "payment_failure_rate", "value": 0.28}],
        "evidence_count": 1,
    }
    # Clean context passes isolation check
    assert verify_rca_context_isolation(clean_context) is True

    # Check that forbidden ground truth fields are strictly rejected
    for forbidden_key in [
        "expected_root_cause",
        "injected_fault",
        "ground_truth",
        "scenario_ground_truth",
        "evaluation_scenario",
        "scenario_id",
        "expected_evidence",
        "expected_alert",
    ]:
        contaminated = dict(clean_context)
        contaminated[forbidden_key] = "secret_ground_truth_value"
        with pytest.raises(RCAContextIsolationError) as exc_info:
            verify_rca_context_isolation(contaminated)
        assert forbidden_key in str(exc_info.value)

    # Verify that runner's run_scenario refuses contaminated contexts
    runner = BenchmarkRunner(mode="mock")
    with patch.object(runner, "collect_evidence_snapshot") as mock_collect:
        mock_collect.return_value = {
            "incident_id": "inc-bad",
            "service": "payments-service",
            "expected_root_cause": "Leak!",
        }
        res = runner.run_scenario(scenario)
        assert res.failure_stage == FailureStage.AGENT_DIAGNOSIS_FAILURE
        assert "Ground truth isolation violation" in res.error_message


# ============================================================================
# 5. Failed Fault Injection Handling
# ============================================================================

def test_failed_fault_injection_handling():
    """Verify that when fault injection cannot be verified, scenario is attributed to FAULT_INJECTION_FAILURE."""
    runner = BenchmarkRunner(mode="mock")
    scenario = get_scenario("scenario-payment-provider-failure-001")

    res = runner.run_scenario(scenario, simulate_fault_failure=True)
    assert res.failure_stage == FailureStage.FAULT_INJECTION_FAILURE
    assert res.correctness == DiagnosisCorrectness.INCONCLUSIVE
    assert "Fault injection failed" in res.error_message
    assert res.scorecard.failure_stage == FailureStage.FAULT_INJECTION_FAILURE


# ============================================================================
# 6. Incident Generation Failure Handling
# ============================================================================

def test_incident_generation_failure_handling():
    """Verify that incident generation failure is marked INCIDENT_GENERATION_FAILURE and not silently skipped."""
    runner = BenchmarkRunner(mode="mock")
    scenario = get_scenario("scenario-orders-db-pool-exhaustion-002")

    res = runner.run_scenario(scenario, simulate_incident_failure=True)
    assert res.failure_stage == FailureStage.INCIDENT_GENERATION_FAILURE
    assert res.correctness == DiagnosisCorrectness.INCONCLUSIVE
    assert "Failed to generate or identify incident" in res.error_message


# ============================================================================
# 7. Evidence Validation Failures
# ============================================================================

def test_evidence_validation_failures():
    """Verify evidence validation records fabricated IDs and failed checks cited as evidence."""
    scenario = get_scenario("scenario-payment-provider-failure-001")

    # Mock prediction citing a fabricated evidence ID
    mock_val_summary = {
        "is_valid": False,
        "flags": [
            "FABRICATED_EVIDENCE_ID: Evidence ID 'evi-fabricated-999' was not present",
            "FAILED_CHECK_AS_SUPPORTING_EVIDENCE: Evidence ID 'evi-failed-check' is from a failed diagnostic check",
        ],
        "validated_evidence_count": 1,
        "fabricated_evidence_count": 1,
    }

    prediction = {
        "predicted_service": "payments-service",
        "predicted_root_cause": scenario.expected_root_cause,
        "confidence": "HIGH",
        "validation": mock_val_summary,
        "supporting_evidence_ids": ["evi-real-1", "evi-fabricated-999"],
    }

    scorecard = evaluate_rca_prediction(prediction, scenario)
    assert scorecard.evidence_quality is not None
    assert scorecard.evidence_quality.validation_passed is False
    assert scorecard.evidence_quality.fabricated_evidence_count == 1
    assert scorecard.evidence_quality.failed_checks_cited_count == 1
    assert len(scorecard.evidence_quality.validation_flags) == 2


# ============================================================================
# 8. Gemini / API Failure Handling
# ============================================================================

def test_gemini_api_failure_handling():
    """Verify that LLM timeout or quota errors are attributed to GEMINI_API_FAILURE."""
    runner = BenchmarkRunner(mode="mock")
    scenario = get_scenario("scenario-notification-rate-limit-003")

    res = runner.run_scenario(scenario, simulate_api_failure=True)
    assert res.failure_stage == FailureStage.GEMINI_API_FAILURE
    assert res.correctness == DiagnosisCorrectness.INCONCLUSIVE
    assert "provider quota or timeout" in res.error_message


# ============================================================================
# 9. Aggregated Metrics Calculation
# ============================================================================

def test_aggregated_metrics_calculation():
    """Verify mathematical calculation of accuracy, confidence calibration, and efficiency metrics."""
    runner = BenchmarkRunner(mode="mock")
    scenarios = list_scenarios()[:4]

    # Script custom results: 2 CORRECT, 1 PARTIAL, 1 INCORRECT
    custom_results = [
        BenchmarkScenarioResult(
            scenario_id=scenarios[0].scenario_id,
            scenario_name=scenarios[0].name or "Scenario 1",
            affected_service=scenarios[0].affected_service,
            expected_root_cause=scenarios[0].expected_root_cause,
            predicted_root_cause=scenarios[0].expected_root_cause,
            correctness=DiagnosisCorrectness.CORRECT,
            passed=True,
            confidence="HIGH",
            validation_passed=True,
            diagnostic_turns=2,
            tool_calls_count=1,
            failure_stage=FailureStage.NONE,
        ),
        BenchmarkScenarioResult(
            scenario_id=scenarios[1].scenario_id,
            scenario_name=scenarios[1].name or "Scenario 2",
            affected_service=scenarios[1].affected_service,
            expected_root_cause=scenarios[1].expected_root_cause,
            predicted_root_cause=scenarios[1].expected_root_cause,
            correctness=DiagnosisCorrectness.CORRECT,
            passed=True,
            confidence="HIGH",
            validation_passed=True,
            diagnostic_turns=3,
            tool_calls_count=2,
            failure_stage=FailureStage.NONE,
        ),
        BenchmarkScenarioResult(
            scenario_id=scenarios[2].scenario_id,
            scenario_name=scenarios[2].name or "Scenario 3",
            affected_service=scenarios[2].affected_service,
            expected_root_cause=scenarios[2].expected_root_cause,
            predicted_root_cause="Generic degradation",
            correctness=DiagnosisCorrectness.PARTIAL,
            passed=False,
            confidence="MEDIUM",
            validation_passed=True,
            diagnostic_turns=1,
            tool_calls_count=0,
            failure_stage=FailureStage.NONE,
        ),
        BenchmarkScenarioResult(
            scenario_id=scenarios[3].scenario_id,
            scenario_name=scenarios[3].name or "Scenario 4",
            affected_service=scenarios[3].affected_service,
            expected_root_cause=scenarios[3].expected_root_cause,
            predicted_root_cause="Completely wrong component",
            correctness=DiagnosisCorrectness.INCORRECT,
            passed=False,
            confidence="HIGH",  # Unjustified high confidence
            validation_passed=False,
            diagnostic_turns=2,
            tool_calls_count=1,
            failure_stage=FailureStage.NONE,
        ),
    ]

    with patch.object(runner, "run_scenario", side_effect=custom_results):
        report = runner.run_benchmark(scenario_ids=[s.scenario_id for s in scenarios], save_results=False)

    assert report.total_scenarios == 4
    assert report.completed_scenarios == 4
    assert report.correct_count == 2
    assert report.partial_count == 1
    assert report.incorrect_count == 1
    assert report.inconclusive_count == 0

    # Overall accuracy: 2/4 = 50.0%
    assert report.overall_accuracy == 0.50
    # Validation success: 3/4 = 75.0%
    assert report.evidence_validation_success_rate == 0.75
    # High confidence count: 3 (scenarios 0, 1, 3)
    # High confidence correct: 2 (scenarios 0, 1) -> 2/3 = 66.67%
    assert report.high_confidence_count == 3
    assert report.high_confidence_correct_count == 2
    assert report.high_confidence_correctness_rate == 0.6667

    # Average turns: (2 + 3 + 1 + 2) / 4 = 2.0
    assert report.average_diagnostic_turns == 2.0
    # Average tool calls: (1 + 2 + 0 + 1) / 4 = 1.0
    assert report.average_tool_calls == 1.0


# ============================================================================
# 10. Reproducible Scenario Execution
# ============================================================================

def test_reproducible_scenario_execution():
    """Verify that executing a scenario repeatedly under deterministic conditions yields identical results."""
    runner = BenchmarkRunner(mode="mock")
    scenario = get_scenario("scenario-payment-provider-failure-001")

    res_1 = runner.run_scenario(scenario)
    res_2 = runner.run_scenario(scenario)

    assert res_1.scenario_id == res_2.scenario_id
    assert res_1.correctness == res_2.correctness
    assert res_1.passed == res_2.passed
    assert res_1.confidence == res_2.confidence
    assert res_1.diagnostic_turns == res_2.diagnostic_turns
    assert res_1.tool_calls_count == res_2.tool_calls_count
    assert res_1.predicted_root_cause == res_2.predicted_root_cause


# ============================================================================
# 11. Benchmark Result Persistence
# ============================================================================

def test_benchmark_result_persistence():
    """Verify serializing and saving benchmark results to JSON and re-loading."""
    runner = BenchmarkRunner(mode="mock")
    scenario = get_scenario("scenario-payment-provider-failure-001")

    with tempfile.TemporaryDirectory() as tmpdir:
        report_file = Path(tmpdir) / "test_report.json"
        with patch.object(runner.registry, "list", return_value=[scenario]):
            report = runner.run_benchmark(save_results=False)
            saved_path = report.save_to_file(report_file)

        assert Path(saved_path).exists()
        with open(saved_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        assert data["benchmark_id"] == report.benchmark_id
        assert data["mode"] == "mock"
        assert len(data["scenario_results"]) == 1
        assert data["scenario_results"][0]["scenario_id"] == scenario.scenario_id
        assert "overall_accuracy" in data


# ============================================================================
# 12. Existing Investigation API Compatibility
# ============================================================================

def test_existing_investigation_api_compatibility():
    """Verify existing single-shot and iterative investigate_incident calls remain 100% compatible."""
    incident_id = f"inc-compat-{uuid.uuid4().hex[:6]}"
    service = "payments-service"

    create_incident(
        incident_id=incident_id,
        service=service,
        alert_name="HighPaymentFailureRate",
        severity="critical",
        title="Payment Failure Spike",
        description="Payment failure rate elevated",
    )
    evi_id = f"evi-met-{uuid.uuid4().hex[:6]}"
    create_incident_evidence(
        evidence_id=evi_id,
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failure_rate",
        value=0.35,
        description="Failure rate 0.35/s",
    )

    class SimpleMockProvider(LLMProvider):
        @property
        def provider_name(self):
            return "simple-mock"
        @property
        def model_name(self):
            return "simple-mock"
        def verify_model_availability(self):
            return True
        def generate_investigation(self, prompt, system_instruction, response_schema):
            return {
                "incident_id": incident_id,
                "suspected_root_cause": "External gateway timeout and HTTP 503 errors",
                "supporting_evidence_ids": [evi_id],
                "supporting_evidence": [{"evidence_id": evi_id, "observed_value": 0.35, "reasoning": "High rate"}],
                "alternative_hypotheses": [],
                "confidence": "HIGH",
                "confidence_justification": "Corroborated by telemetry",
                "missing_evidence": [],
                "recommended_next_action": "Check gateway",
            }

    # Verify single-shot call
    res_single = investigate_incident(
        incident_id=incident_id,
        provider=SimpleMockProvider(),
        strict=True,
        iterative=False,
    )
    assert isinstance(res_single, InvestigationResult)
    assert res_single.investigation_mode == "single-shot"
    assert res_single.status == "success"

    # Verify legacy evaluate_rca_prediction dict contract
    legacy_pred = {
        "predicted_service": "payments-service",
        "predicted_root_cause": "Third-party payment gateway latency spike and HTTP 503 response errors",
        "identified_evidence": ["payment_failure_rate > 0.05"],
    }
    legacy_score = evaluate_rca_prediction(legacy_pred, PAYMENT_PROVIDER_FAILURE_SCENARIO)
    assert isinstance(legacy_score, RCAScorecard)
    assert legacy_score.service_match is True
    assert legacy_score.root_cause_keyword_match is True
    assert legacy_score.correctness == DiagnosisCorrectness.INCONCLUSIVE
    assert legacy_score.passed is False


# ============================================================================
# 13. Model Configuration Precedence and Respect for GEMINI_MODEL
# ============================================================================

def test_benchmark_model_configuration_precedence_and_gemini_model_respect(monkeypatch):
    """
    Verify that:
    1. Safe default is 'gemini-3.5-flash-lite' when no explicit model is configured.
    2. GEMINI_MODEL env var is respected by BenchmarkRunner and GeminiProvider.
    3. Explicit model argument takes precedence over environment variable without silent override.
    4. BenchmarkRunner passes the resolved model_name to GeminiProvider in live mode.
    """
    from app.investigation.providers.gemini import GeminiProvider

    # Case A: Safe default fallback to gemini-3.5-flash-lite
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    runner_default = BenchmarkRunner(mode="mock")
    assert runner_default.model_name == "gemini-3.5-flash-lite"

    provider_default = GeminiProvider(api_key="test-key")
    assert provider_default.model_name == "gemini-3.5-flash-lite"

    # Case B: GEMINI_MODEL env var is respected when no explicit model passed
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    runner_env = BenchmarkRunner(mode="mock")
    assert runner_env.model_name == "gemini-3.5-flash-lite"

    monkeypatch.setenv("GEMINI_MODEL", "gemini-test-custom-model")
    runner_custom = BenchmarkRunner(mode="mock")
    assert runner_custom.model_name == "gemini-test-custom-model"

    provider_custom = GeminiProvider(api_key="test-key")
    assert provider_custom.model_name == "gemini-test-custom-model"

    # Case C: Explicit model argument takes precedence over environment variable (no silent override)
    runner_explicit = BenchmarkRunner(mode="mock", model_name="gemini-explicit-override")
    assert runner_explicit.model_name == "gemini-explicit-override"

    provider_explicit = GeminiProvider(api_key="test-key", model_name="gemini-explicit-override")
    assert provider_explicit.model_name == "gemini-explicit-override"

    # Case D: Verify live mode initializes GeminiProvider with resolved model_name
    monkeypatch.setenv("GEMINI_API_KEY", "mock-test-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    runner_live = BenchmarkRunner(mode="live", model_name="gemini-3.5-flash-lite")

    scenario = get_scenario("scenario-payment-provider-failure-001")
    with patch("app.investigation.providers.gemini.GeminiProvider") as mock_gemini_cls:
        mock_instance = MagicMock()
        mock_instance.provider_name = "google-gemini"
        mock_instance.model_name = "gemini-3.5-flash-lite"
        mock_instance.verify_model_availability.return_value = True
        mock_gemini_cls.return_value = mock_instance

        with patch.object(runner_live, "inject_fault", return_value=True), \
             patch.object(runner_live, "create_or_identify_incident", return_value={"incident_id": "inc-test", "service": "payments-service", "alert_name": "HighPaymentFailureRate"}), \
             patch.object(runner_live, "collect_evidence_snapshot", return_value={"incident_id": "inc-test", "service": "payments-service", "observed_evidence": []}):

            with patch("app.investigation.agent.DiagnosticAgent.investigate") as mock_investigate:
                mock_investigate.return_value = InvestigationResult(
                    status="success",
                    incident_id="inc-test",
                    investigation=StructuredInvestigationOutput(
                        incident_id="inc-test",
                        suspected_root_cause=scenario.expected_root_cause,
                        confidence=ConfidenceLevel.HIGH,
                        confidence_justification="Test",
                        recommended_next_action="Check",
                    ),
                )
                runner_live.run_scenario(scenario)

        # Assert GeminiProvider was constructed with model_name='gemini-3.5-flash-lite'
        mock_gemini_cls.assert_called_once_with(
            api_key="mock-test-key",
            model_name="gemini-3.5-flash-lite",
        )


# ============================================================================
# 14. Ground-Truth Leakage & Evaluation Limitation Verification
# ============================================================================

def test_mock_provider_ground_truth_leakage_and_context_isolation():
    """
    Verify the architectural difference between:
    1. Operational agent context: strictly isolated by verify_rca_context_isolation.
    2. DeterministicBenchmarkMockProvider: receives ScenarioGroundTruth directly and
       mirrors scenario.expected_root_cause verbatim without analyzing telemetry.
    """
    scenario = get_scenario("scenario-payment-provider-failure-001")
    assert scenario is not None

    # Part A: Verify that operational context builder strictly forbids ground truth leakage
    leaky_context = {
        "incident_id": "inc-test-leak",
        "service": "payments-service",
        "expected_root_cause": scenario.expected_root_cause,  # FORBIDDEN!
        "observed_evidence": [],
    }
    with pytest.raises(RCAContextIsolationError) as exc_info:
        verify_rca_context_isolation(leaky_context)
    assert "Ground truth leakage detected" in str(exc_info.value)

    # Part B: Demonstrate that DeterministicBenchmarkMockProvider directly accesses ground truth
    mock_provider = DeterministicBenchmarkMockProvider(scenario)
    assert mock_provider._scenario is scenario

    result = mock_provider.generate_investigation(
        prompt="Synthesize root cause analysis for incident inc-test-001",
        system_instruction="Analyze telemetry",
        response_schema=StructuredInvestigationOutput,
    )
    # The mock provider outputs the exact ground-truth root cause string
    assert result["suspected_root_cause"] == scenario.expected_root_cause
    assert result["confidence"] == "HIGH"


def test_inverted_gateway_claim_without_causal_evidence_does_not_pass():
    """Tokens from the cause cannot replace a cited record of a gateway failure."""
    scenario = get_scenario("scenario-payment-provider-failure-001")
    assert scenario is not None
    assert "required_keywords" in scenario.metadata
    assert "payment" in scenario.metadata["required_keywords"]
    assert "gateway" in scenario.metadata["required_keywords"]

    # Prediction contains required keywords ("payment", "gateway") but inverted logic:
    inverted_claim_prediction = {
        "predicted_service": "payments-service",
        "predicted_root_cause": "The external payment gateway is healthy and operational, but local network config dropped packets",
        "confidence": "HIGH",
    }
    scorecard = evaluate_rca_prediction(inverted_claim_prediction, scenario)
    assert scorecard.correctness == DiagnosisCorrectness.INCORRECT
    assert scorecard.passed is False


@pytest.mark.parametrize(("claim", "expected"), [
    ("The payment gateway never returned HTTP 503. The payment service code caused the failures.", DiagnosisCorrectness.INCORRECT),
    ("Payment gateway HTTP 503 errors caused the failures. The gateway is now healthy.", DiagnosisCorrectness.CORRECT),
])
def test_real_gateway_evidence_does_not_excuse_a_contradictory_claim(claim, expected):
    evidence = {
        "evidence_id": "evi-gateway-503",
        "evidence_type": "log",
        "source": "payments-service",
        "name": "payment_gateway_response",
        "value": {"status_code": 503},
    }
    prediction = {
        "predicted_service": "payments-service",
        "predicted_root_cause": claim,
        "supporting_evidence_ids": [evidence["evidence_id"]],
        "validation": {"is_valid": True},
    }
    score = evaluate_rca_prediction(prediction, PAYMENT_PROVIDER_FAILURE_SCENARIO, observed_evidence=[evidence])
    assert score.correctness == expected
    assert score.passed == (expected == DiagnosisCorrectness.CORRECT)


