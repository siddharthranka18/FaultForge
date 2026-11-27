"""
FaultForge — Evidence-Driven Diagnostic Tool Selection Regression Tests (Phase 7, Feature 2).

Verifies:
1. When database health is a relevant unresolved hypothesis, the agent can call /health/db rather than repeatedly calling /health.
2. A repeated identical successful tool call is avoided when a useful alternative is available.
3. Legitimate repeated checks remain possible when they serve a diagnostic purpose.
4. A successful Prometheus query returning no alerts is distinguished from a failed Prometheus query.
5. Prometheus connection failures and timeouts are represented as unavailable evidence, not zero values or confirmation of a hypothesis.
6. After a failed diagnostic check, the agent can choose another available diagnostic tool within its turn budget.
7. High latency alone does not automatically establish a database root cause or justify unjustifiably high confidence.
8. Insufficient or conflicting evidence results in appropriately qualified conclusions.
9. Evidence references, investigation traces, and persistence remain correct.
10. Ground-truth isolation remains intact.
11. Security restrictions continue rejecting prohibited tools and actions.
12. Existing single-shot and iterative investigation API contracts remain compatible.
"""

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest
import httpx

from app.db.repository import create_incident, create_incident_evidence
from app.investigation import (
    ConfidenceLevel,
    SupportingEvidenceItem,
    StructuredInvestigationOutput,
    DiagnosticTurnDecision,
    DiagnosticToolCall,
    DiagnosticObservation,
    InvestigationStep,
    InvestigationResult,
    DiagnosticAgent,
    DiagnosticToolRegistry,
    QueryPrometheusTool,
    CheckServiceHealthTool,
    CheckServiceAlertsTool,
    investigate_incident,
    validate_investigation_result,
    IncidentNotFoundError,
    GroundTruthLeakageError,
    DisallowedActionError,
    SecurityViolationError,
    ToolExecutionError,
    InvestigationValidationError,
    LLMProvider,
)
from app.investigation.prompts import AGENT_SYSTEM_INSTRUCTION, SYSTEM_INSTRUCTION, build_iterative_turn_prompt
from app.clients.prometheus import (
    PrometheusClient,
    PrometheusQueryResult,
    PrometheusStatus,
    PrometheusMetricSeries,
)


class MultiTurnMockLLMProvider(LLMProvider):
    """Mock LLM provider returning scripted turn decisions in sequence."""

    def __init__(self, turns: List[Dict[str, Any]], model_name: str = "mock-evidence-agent"):
        self._turns = list(turns)
        self._current_index = 0
        self._model_name = model_name
        self.call_count = 0
        self.prompts_received: List[str] = []

    @property
    def provider_name(self) -> str:
        return "mock-evidence-provider"

    @property
    def model_name(self) -> str:
        return self._model_name

    def generate_investigation(
        self,
        prompt: str,
        system_instruction: str,
        response_schema: Any,
    ) -> Dict[str, Any]:
        self.call_count += 1
        self.prompts_received.append(prompt)
        if self._current_index >= len(self._turns):
            return self._turns[-1]
        payload = self._turns[self._current_index]
        self._current_index += 1
        return payload

    def verify_model_availability(self) -> bool:
        return True


def create_test_incident(suffix: Optional[str] = None):
    """Helper to create a test incident with initial metric evidence."""
    uid = suffix or uuid.uuid4().hex[:6]
    service = f"payments-service-{uid}"
    incident_id = f"inc-diag-{uid}"

    create_incident(
        incident_id=incident_id,
        service=service,
        alert_name="HighPaymentLatency",
        severity="critical",
        title="Payment latency elevated to 4.5s",
        description="P99 latency elevated to 4500ms on payments-service",
    )

    ev_id = f"evi-lat-{uid}"
    create_incident_evidence(
        evidence_id=ev_id,
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_request_latency_p99",
        value=4.5,
        description="Observed P99 latency 4.5 seconds",
    )

    return incident_id, service, ev_id


# ============================================================================
# 1. Database hypothesis calls /health/db rather than repeatedly calling /health
# ============================================================================

def test_database_hypothesis_calls_health_db():
    """Verify that when database health is an unresolved hypothesis, the agent can call /health/db."""
    incident_id, service, ev1_id = create_test_incident()
    diag_id = f"evi-diag-hlth-{uuid.uuid4().hex[:8]}"

    # Turn 1: Agent suspects database connection issue and specifically calls /health/db
    turn1 = {
        "thought": "Payment latency is elevated. Testing database connectivity using /health/db to isolate database degradation.",
        "action": "execute_tool",
        "tool_call": {
            "tool_name": "check_service_health",
            "arguments": {"service_name": service, "endpoint": "/health/db"},
        },
        "revised_hypotheses": [
            "Database connection pool exhaustion on payments-service",
            "External payment gateway network latency",
        ],
        "final_investigation": None,
    }

    # Turn 2: Health check confirms database error HTTP 503; agent finalizes
    turn2 = {
        "thought": "Diagnostic check /health/db returned 503 database failure, confirming database pool exhaustion.",
        "action": "finalize",
        "tool_call": None,
        "revised_hypotheses": ["Database connection pool exhaustion"],
        "final_investigation": {
            "incident_id": incident_id,
            "suspected_root_cause": "Database connection pool exhaustion on payments-service",
            "supporting_evidence_ids": [ev1_id, diag_id],
            "supporting_evidence": [
                {"evidence_id": ev1_id, "observed_value": 4.5, "reasoning": "Elevated P99 latency"},
                {"evidence_id": diag_id, "observed_value": {"status_code": 503, "is_healthy": False, "latency_ms": 15.0}, "reasoning": "/health/db probe returned HTTP 503"},
            ],
            "alternative_hypotheses": ["External gateway latency (falsified by DB health probe)"],
            "confidence": "HIGH",
            "confidence_justification": "Corroborated by direct /health/db probe returning HTTP 503",
            "missing_evidence": [],
            "recommended_next_action": "Check active Postgres connections via pg_stat_activity",
        },
    }

    mock_provider = MultiTurnMockLLMProvider([turn1, turn2])

    mock_health = MagicMock()
    mock_health.is_read_only = True
    mock_health.name = "check_service_health"
    mock_health.description = "Health probe"
    mock_health.parameters_schema = {}
    mock_health.execute.return_value = DiagnosticObservation(
        evidence_id=diag_id,
        tool_name="check_service_health",
        arguments={"service_name": service, "endpoint": "/health/db"},
        success=True,
        result={"status": "unhealthy", "status_code": 503, "is_healthy": False, "error": "Database connection refused"},
        observed_value={"status_code": 503, "is_healthy": False, "latency_ms": 15.0},
        metric_name=f"{service}_health",
        source="service_health",
        timestamp=datetime.now(timezone.utc),
    )

    registry = DiagnosticToolRegistry()
    registry.register(mock_health)

    agent = DiagnosticAgent(
        provider=mock_provider,
        tool_registry=registry,
        max_turns=3,
        persist_evidence=False,
    )
    result = agent.investigate(incident_id=incident_id, strict=True)

    assert result.status == "success"
    assert result.iterations_count == 2
    step1 = result.investigation_trace[0]
    assert step1.action == "execute_tool"
    assert step1.tool_call.tool_name == "check_service_health"
    assert step1.tool_call.arguments.get("endpoint") == "/health/db"
    assert step1.observation.arguments.get("endpoint") == "/health/db"
    assert result.validation.is_valid is True


# ============================================================================
# 2. Repeated identical successful tool call is avoided when alternative available
# ============================================================================

def test_repeated_identical_successful_tool_call_avoided_when_alternative_available():
    """Verify that after a successful check, the agent selects an untested alternative check."""
    incident_id, service, ev1_id = create_test_incident()
    diag_id_1 = f"evi-diag-hlth-{uuid.uuid4().hex[:8]}"
    diag_id_2 = f"evi-diag-prom-{uuid.uuid4().hex[:8]}"

    # Turn 1: Check general /health
    turn1 = {
        "thought": "Checking general service liveness.",
        "action": "execute_tool",
        "tool_call": {
            "tool_name": "check_service_health",
            "arguments": {"service_name": service, "endpoint": "/health"},
        },
        "revised_hypotheses": ["Process crash", "Downstream latency"],
        "final_investigation": None,
    }

    # Turn 2: /health was healthy; agent avoids repeating /health and selects Prometheus metric check
    turn2 = {
        "thought": "General /health is healthy. Rather than repeating /health, querying Prometheus metrics to isolate error rate.",
        "action": "execute_tool",
        "tool_call": {
            "tool_name": "query_prometheus_metric",
            "arguments": {"query": "rate(http_requests_total[1m])"},
        },
        "revised_hypotheses": ["Downstream latency"],
        "final_investigation": None,
    }

    turn3 = {
        "thought": "Finalizing diagnosis.",
        "action": "finalize",
        "tool_call": None,
        "revised_hypotheses": [],
        "final_investigation": {
            "incident_id": incident_id,
            "suspected_root_cause": "Downstream API latency",
            "supporting_evidence_ids": [ev1_id, diag_id_1, diag_id_2],
            "supporting_evidence": [
                {"evidence_id": ev1_id, "observed_value": 4.5, "reasoning": "Latency spike"},
                {"evidence_id": diag_id_1, "observed_value": {"status_code": 200, "is_healthy": True, "latency_ms": 2.0}, "reasoning": "Service process is healthy"},
                {"evidence_id": diag_id_2, "observed_value": 12.0, "reasoning": "Request throughput normal"},
            ],
            "alternative_hypotheses": ["Process crash (ruled out by /health check)"],
            "confidence": "HIGH",
            "confidence_justification": "Corroborated by healthy service process and normal request rate",
            "missing_evidence": [],
            "recommended_next_action": "Inspect downstream API response times",
        },
    }

    mock_provider = MultiTurnMockLLMProvider([turn1, turn2, turn3])

    mock_health = MagicMock()
    mock_health.is_read_only = True
    mock_health.name = "check_service_health"
    mock_health.description = "Health probe"
    mock_health.parameters_schema = {}
    mock_health.execute.return_value = DiagnosticObservation(
        evidence_id=diag_id_1,
        tool_name="check_service_health",
        arguments={"service_name": service, "endpoint": "/health"},
        success=True,
        result={"status": "healthy", "status_code": 200, "is_healthy": True},
        observed_value={"status_code": 200, "is_healthy": True, "latency_ms": 2.0},
        metric_name=f"{service}_health",
        source="service_health",
        timestamp=datetime.now(timezone.utc),
    )

    mock_prom = MagicMock()
    mock_prom.is_read_only = True
    mock_prom.name = "query_prometheus_metric"
    mock_prom.description = "Prometheus query"
    mock_prom.parameters_schema = {}
    mock_prom.execute.return_value = DiagnosticObservation(
        evidence_id=diag_id_2,
        tool_name="query_prometheus_metric",
        arguments={"query": "rate(http_requests_total[1m])"},
        success=True,
        result={"status": "success", "first_value": 12.0},
        observed_value=12.0,
        metric_name="rate(http_requests_total[1m])",
        source="prometheus",
        timestamp=datetime.now(timezone.utc),
    )

    registry = DiagnosticToolRegistry()
    registry.register(mock_health)
    registry.register(mock_prom)

    agent = DiagnosticAgent(
        provider=mock_provider,
        tool_registry=registry,
        max_turns=4,
        persist_evidence=False,
    )
    result = agent.investigate(incident_id=incident_id, strict=True)

    assert result.status == "success"
    # Verify the two tool calls are distinct
    calls = [step.tool_call.tool_name for step in result.investigation_trace if step.tool_call]
    assert calls == ["check_service_health", "query_prometheus_metric"]
    assert len(set(calls)) == 2


# ============================================================================
# 3. Legitimate repeated checks remain possible for diagnostic purpose
# ============================================================================

def test_legitimate_repeated_check_allowed_for_diagnostic_purpose():
    """Verify that repeating a check to test recovery or state change executes properly."""
    incident_id, service, ev1_id = create_test_incident()
    diag_id_1 = f"evi-diag-prom-1-{uuid.uuid4().hex[:6]}"
    diag_id_2 = f"evi-diag-prom-2-{uuid.uuid4().hex[:6]}"

    # Turn 1: Check failure rate during incident
    turn1 = {
        "thought": "Checking current payment failure rate.",
        "action": "execute_tool",
        "tool_call": {
            "tool_name": "query_prometheus_metric",
            "arguments": {"query": "payment_failure_rate"},
        },
        "revised_hypotheses": ["Transient spike", "Persistent outage"],
        "final_investigation": None,
    }

    # Turn 2: Recheck same metric to test if transient spike has subsided
    turn2 = {
        "thought": "Rechecking payment_failure_rate to verify whether the condition was transient or is persisting.",
        "action": "execute_tool",
        "tool_call": {
            "tool_name": "query_prometheus_metric",
            "arguments": {"query": "payment_failure_rate"},
        },
        "revised_hypotheses": ["Transient spike (recovered)"],
        "final_investigation": None,
    }

    turn3 = {
        "thought": "Finalizing: second check showed recovery.",
        "action": "finalize",
        "tool_call": None,
        "revised_hypotheses": [],
        "final_investigation": {
            "incident_id": incident_id,
            "suspected_root_cause": "Transient network hiccup on payment gateway",
            "supporting_evidence_ids": [ev1_id, diag_id_1, diag_id_2],
            "supporting_evidence": [
                {"evidence_id": ev1_id, "observed_value": 4.5, "reasoning": "Initial alert"},
                {"evidence_id": diag_id_1, "observed_value": 0.45, "reasoning": "Elevated rate observed in Turn 1"},
                {"evidence_id": diag_id_2, "observed_value": 0.01, "reasoning": "Recovered rate observed in Turn 2"},
            ],
            "alternative_hypotheses": ["Persistent gateway outage (disproven by recovery check)"],
            "confidence": "HIGH",
            "confidence_justification": "Verified transient state by repeated check showing return to normal rate",
            "missing_evidence": [],
            "recommended_next_action": "Check gateway SLA logs",
        },
    }

    mock_provider = MultiTurnMockLLMProvider([turn1, turn2, turn3])

    obs1 = DiagnosticObservation(
        evidence_id=diag_id_1,
        tool_name="query_prometheus_metric",
        arguments={"query": "payment_failure_rate"},
        success=True,
        result={"first_value": 0.45},
        observed_value=0.45,
        metric_name="payment_failure_rate",
        source="prometheus",
        timestamp=datetime.now(timezone.utc),
    )
    obs2 = DiagnosticObservation(
        evidence_id=diag_id_2,
        tool_name="query_prometheus_metric",
        arguments={"query": "payment_failure_rate"},
        success=True,
        result={"first_value": 0.01},
        observed_value=0.01,
        metric_name="payment_failure_rate",
        source="prometheus",
        timestamp=datetime.now(timezone.utc),
    )

    mock_prom = MagicMock()
    mock_prom.is_read_only = True
    mock_prom.name = "query_prometheus_metric"
    mock_prom.description = "Prometheus query"
    mock_prom.parameters_schema = {}
    mock_prom.execute.side_effect = [obs1, obs2]

    registry = DiagnosticToolRegistry()
    registry.register(mock_prom)

    agent = DiagnosticAgent(
        provider=mock_provider,
        tool_registry=registry,
        max_turns=4,
        persist_evidence=False,
    )
    result = agent.investigate(incident_id=incident_id, strict=True)

    assert result.status == "success"
    assert result.iterations_count == 3
    # Both repeated calls were executed and recorded
    assert result.investigation_trace[0].observation.evidence_id == diag_id_1
    assert result.investigation_trace[0].observation.observed_value == 0.45
    assert result.investigation_trace[1].observation.evidence_id == diag_id_2
    assert result.investigation_trace[1].observation.observed_value == 0.01
    assert result.validation.is_valid is True


# ============================================================================
# 4. Successful Prometheus query returning no alerts distinguished from failed query
# ============================================================================

def test_successful_prometheus_query_returning_no_alerts_distinguished_from_failed():
    """Verify that 0 active alerts (success) is distinguished from a failed/unavailable Prometheus check."""
    query = 'ALERTS{service="payments-service",alertstate="firing"}'
    # Case A: Successful query with 0 active alerts
    client_empty = MagicMock(spec=PrometheusClient)
    client_empty.query_sync.return_value = PrometheusQueryResult(
        success=True,
        status=PrometheusStatus.SUCCESS,
        query=query,
        results=[],
    )

    tool_empty = CheckServiceAlertsTool(client=client_empty)
    obs_empty = tool_empty.execute(service_name="payments-service")
    client_empty.query_sync.assert_called_once_with(query=query)

    assert obs_empty.success is True
    assert obs_empty.result["status"] == "no_matches"
    assert obs_empty.result["firing_alerts_count"] == 0
    assert obs_empty.observed_value == 0
    assert obs_empty.error is None

    # Case B: Failed query (Prometheus 500 error)
    client_fail = MagicMock(spec=PrometheusClient)
    client_fail.query_sync.return_value = PrometheusQueryResult(
        success=False,
        status=PrometheusStatus.ERROR,
        query=query,
        error_message="Prometheus internal server error: context deadline exceeded",
    )

    tool_fail = CheckServiceAlertsTool(client=client_fail)
    obs_fail = tool_fail.execute(service_name="payments-service")

    assert obs_fail.success is False
    assert obs_fail.result["status"] == "failed"
    assert obs_fail.observed_value is None  # MUST NOT be 0!
    assert "deadline exceeded" in obs_fail.error

    # Ensure clear behavioral distinction
    assert obs_empty.success != obs_fail.success
    assert obs_empty.observed_value != obs_fail.observed_value


def test_prometheus_failed_scrape_is_distinct_from_no_matching_series():
    query = 'up{job="payments-service"}'
    client = MagicMock(spec=PrometheusClient)
    client.query_sync.side_effect = [
        PrometheusQueryResult(success=True, status=PrometheusStatus.SUCCESS, query=query),
        PrometheusQueryResult(
            success=True,
            status=PrometheusStatus.SUCCESS,
            query=query,
            results=[PrometheusMetricSeries(metric={"__name__": "up", "job": "payments-service"}, value=0)],
        ),
    ]
    tool = QueryPrometheusTool(client=client)

    missing = tool.execute(query=query)
    down = tool.execute(query=query)

    assert missing.result["status"] == "no_matches"
    assert missing.observed_value is None
    assert "scrape_targets" not in missing.result
    assert down.success and down.observed_value == 0
    assert down.result["scrape_targets"] == {"scrape_succeeded": 0, "scrape_failed": 1}


def test_iterative_prompt_uses_the_configured_notification_scrape_job():
    prompt = build_iterative_turn_prompt(
        context={"incident_id": "inc-1", "service": "notification-worker"},
        trace=[],
        available_tools=[],
        current_turn=1,
        max_turns=2,
        accumulated_evidence=[],
    )
    assert 'up{job="notification-service"}' in prompt
    for instructions in (SYSTEM_INSTRUCTION, AGENT_SYSTEM_INSTRUCTION):
        assert "INCONCLUSIVE" in instructions
        assert "observed symptoms" in instructions


# ============================================================================
# 5. Prometheus connection failures and timeouts are unavailable evidence (not zero)
# ============================================================================

def test_prometheus_connection_failure_and_timeout_as_unavailable_evidence():
    """Verify connection failures and timeouts are treated as unavailable evidence, never as zero."""
    client_mock = MagicMock(spec=PrometheusClient)

    # 1. Connection failure
    client_mock.query_sync.return_value = PrometheusQueryResult(
        success=False,
        status=PrometheusStatus.UNAVAILABLE,
        query="payment_failure_rate",
        error_message="Prometheus connection failed: [Errno 111] Connection refused",
    )

    prom_tool = QueryPrometheusTool(client=client_mock)
    obs_conn = prom_tool.execute(query="payment_failure_rate")

    assert obs_conn.success is False
    assert obs_conn.result["status"] == "unavailable"
    assert obs_conn.observed_value is None  # MUST NOT be 0.0
    assert "Connection refused" in obs_conn.error

    evi_dict = obs_conn.to_evidence_dict()
    assert evi_dict["metadata"]["success"] is False
    assert "failed or unavailable" in evi_dict["description"].lower()

    # 2. Timeout
    client_mock.query_sync.return_value = PrometheusQueryResult(
        success=False,
        status=PrometheusStatus.TIMEOUT,
        query="payment_failure_rate",
        error_message="Prometheus query timed out after 3.0s",
    )

    obs_timeout = prom_tool.execute(query="payment_failure_rate")
    assert obs_timeout.success is False
    assert obs_timeout.result["status"] == "timeout"
    assert obs_timeout.observed_value is None  # MUST NOT be 0.0

    # 3. Validator rejects citing this failed check as supporting evidence
    output = StructuredInvestigationOutput(
        incident_id="inc-1",
        suspected_root_cause="Service is fine because metrics are 0",
        supporting_evidence_ids=[obs_conn.evidence_id],
        supporting_evidence=[
            SupportingEvidenceItem(evidence_id=obs_conn.evidence_id, observed_value=None, reasoning="Prometheus check")
        ],
        alternative_hypotheses=[],
        confidence=ConfidenceLevel.HIGH,
        confidence_justification="Metric checked",
        missing_evidence=[],
        recommended_next_action="Monitor",
    )

    with pytest.raises(InvestigationValidationError) as exc_info:
        validate_investigation_result(
            output=output,
            supplied_evidence=[evi_dict],
            expected_incident_id="inc-1",
            strict=True,
        )
    assert "FAILED_CHECK_AS_SUPPORTING_EVIDENCE" in str(exc_info.value)


# ============================================================================
# 6. After failed diagnostic check, agent chooses alternative diagnostic tool
# ============================================================================

def test_after_failed_diagnostic_check_agent_chooses_alternative_tool():
    """Verify that after a failed diagnostic check, the agent continues with an alternative tool."""
    incident_id, service, ev1_id = create_test_incident()
    failed_diag_id = f"evi-diag-prom-fail-{uuid.uuid4().hex[:6]}"
    succ_diag_id = f"evi-diag-hlth-succ-{uuid.uuid4().hex[:6]}"

    # Turn 1: Try Prometheus query -> fails (Prometheus unavailable)
    turn1 = {
        "thought": "Querying Prometheus for payment error rate.",
        "action": "execute_tool",
        "tool_call": {
            "tool_name": "query_prometheus_metric",
            "arguments": {"query": "payment_failure_rate"},
        },
        "revised_hypotheses": ["Prometheus down", "Service error"],
        "final_investigation": None,
    }

    # Turn 2: Prometheus failed; agent adapts and checks service health directly
    turn2 = {
        "thought": "Prometheus is unavailable. Adapting strategy: testing service database health directly via /health/db.",
        "action": "execute_tool",
        "tool_call": {
            "tool_name": "check_service_health",
            "arguments": {"service_name": service, "endpoint": "/health/db"},
        },
        "revised_hypotheses": ["Database degradation on payments-service"],
        "final_investigation": None,
    }

    # Turn 3: Finalize using the health check evidence
    turn3 = {
        "thought": "Service health check confirmed database connection failure (503). Finalizing diagnosis.",
        "action": "finalize",
        "tool_call": None,
        "revised_hypotheses": ["Database connection failure"],
        "final_investigation": {
            "incident_id": incident_id,
            "suspected_root_cause": "Database connection pool exhaustion on payments-service",
            "supporting_evidence_ids": [ev1_id, succ_diag_id],
            "supporting_evidence": [
                {"evidence_id": ev1_id, "observed_value": 4.5, "reasoning": "Initial high latency"},
                {"evidence_id": succ_diag_id, "observed_value": {"status_code": 503, "is_healthy": False, "latency_ms": 10.0}, "reasoning": "/health/db returned 503"},
            ],
            "alternative_hypotheses": [],
            "confidence": "HIGH",
            "confidence_justification": "Corroborated by /health/db probe returning HTTP 503",
            "missing_evidence": ["Prometheus metrics (Prometheus endpoint was unreachable)"],
            "recommended_next_action": "Check Postgres database server logs and active connections",
        },
    }

    mock_provider = MultiTurnMockLLMProvider([turn1, turn2, turn3])

    obs_failed = DiagnosticObservation(
        evidence_id=failed_diag_id,
        tool_name="query_prometheus_metric",
        arguments={"query": "payment_failure_rate"},
        success=False,
        result={"status": "unavailable", "error": "Prometheus connection refused"},
        observed_value=None,
        error="Prometheus connection refused",
        source="prometheus",
        timestamp=datetime.now(timezone.utc),
    )

    obs_success = DiagnosticObservation(
        evidence_id=succ_diag_id,
        tool_name="check_service_health",
        arguments={"service_name": service, "endpoint": "/health/db"},
        success=True,
        result={"status": "unhealthy", "status_code": 503, "is_healthy": False},
        observed_value={"status_code": 503, "is_healthy": False, "latency_ms": 10.0},
        source="service_health",
        timestamp=datetime.now(timezone.utc),
    )

    mock_prom = MagicMock()
    mock_prom.is_read_only = True
    mock_prom.name = "query_prometheus_metric"
    mock_prom.description = "PromQL"
    mock_prom.parameters_schema = {}
    mock_prom.execute.return_value = obs_failed

    mock_health = MagicMock()
    mock_health.is_read_only = True
    mock_health.name = "check_service_health"
    mock_health.description = "Health"
    mock_health.parameters_schema = {}
    mock_health.execute.return_value = obs_success

    registry = DiagnosticToolRegistry()
    registry.register(mock_prom)
    registry.register(mock_health)

    agent = DiagnosticAgent(
        provider=mock_provider,
        tool_registry=registry,
        max_turns=4,
        persist_evidence=False,
    )
    result = agent.investigate(incident_id=incident_id, strict=True)

    assert result.status == "success"
    assert result.iterations_count == 3
    assert result.investigation_trace[0].action == "execute_tool"
    assert result.investigation_trace[0].observation.success is False
    assert result.investigation_trace[1].action == "execute_tool"
    assert result.investigation_trace[1].observation.success is True
    assert result.investigation_trace[2].action == "finalize"
    assert succ_diag_id in result.investigation.supporting_evidence_ids
    assert result.validation.is_valid is True


# ============================================================================
# 7. High latency alone does not establish database root cause or justify HIGH confidence
# ============================================================================

def test_high_latency_alone_does_not_justify_high_confidence_database_root_cause():
    """Verify validator flags HIGH confidence for a database root cause supported only by latency."""
    incident_id, service, ev1_id = create_test_incident()

    # Model claims HIGH confidence for database connection pool exhaustion supported ONLY by latency
    output_unjustified = StructuredInvestigationOutput(
        incident_id=incident_id,
        suspected_root_cause="PostgreSQL connection pool exhaustion on payments-service",
        supporting_evidence_ids=[ev1_id],
        supporting_evidence=[
            SupportingEvidenceItem(evidence_id=ev1_id, observed_value=4.5, reasoning="High latency")
        ],
        alternative_hypotheses=[],
        confidence=ConfidenceLevel.HIGH,  # UNJUSTIFIED: latency alone does not establish DB root cause!
        confidence_justification="P99 latency is 4.5s",
        missing_evidence=[],
        recommended_next_action="Check database",
    )

    evidence_context = [
        {"evidence_id": ev1_id, "name": "payment_request_latency_p99", "value": 4.5, "description": "High latency"}
    ]

    with pytest.raises(InvestigationValidationError) as exc_info:
        validate_investigation_result(
            output=output_unjustified,
            supplied_evidence=evidence_context,
            expected_incident_id=incident_id,
            strict=True,
        )
    assert "UNJUSTIFIED_HIGH_CONFIDENCE" in str(exc_info.value)

    # When confidence is appropriately calibrated to MEDIUM, validation succeeds
    output_calibrated = output_unjustified.model_copy(update={"confidence": ConfidenceLevel.MEDIUM})
    summary = validate_investigation_result(
        output=output_calibrated,
        supplied_evidence=evidence_context,
        expected_incident_id=incident_id,
        strict=True,
    )
    assert summary.is_valid is True


# ============================================================================
# 8. Insufficient or conflicting evidence results in appropriately qualified conclusions
# ============================================================================

def test_insufficient_evidence_requires_qualified_confidence():
    """Verify that when all checks fail, HIGH confidence is rejected while LOW/MEDIUM is valid."""
    incident_id = "inc-fail-context-1"
    failed_ev_id = "evi-failed-check-1"

    failed_evidence = [
        {
            "evidence_id": failed_ev_id,
            "name": "check_service_health",
            "value": None,
            "metadata": {"success": False, "error": "Connection refused"},
            "description": "Diagnostic check failed: Connection refused",
        }
    ]

    # Model claims HIGH confidence despite all checks failing
    output_high = StructuredInvestigationOutput(
        incident_id=incident_id,
        suspected_root_cause="Service crashed",
        supporting_evidence_ids=[],
        supporting_evidence=[],
        alternative_hypotheses=["Network timeout"],
        confidence=ConfidenceLevel.HIGH,
        confidence_justification="Assuming crash because check failed",
        missing_evidence=["Health check was unreachable"],
        recommended_next_action="Check container status",
    )

    with pytest.raises(InvestigationValidationError) as exc_info:
        validate_investigation_result(
            output=output_high,
            supplied_evidence=failed_evidence,
            expected_incident_id=incident_id,
            strict=True,
        )
    assert "UNJUSTIFIED_HIGH_CONFIDENCE" in str(exc_info.value)

    # Appropriately qualified LOW confidence is valid
    output_low = output_high.model_copy(update={"confidence": ConfidenceLevel.LOW})
    summary = validate_investigation_result(
        output=output_low,
        supplied_evidence=failed_evidence,
        expected_incident_id=incident_id,
        strict=True,
    )
    assert summary.is_valid is True


# ============================================================================
# 9. Evidence references, investigation traces, and persistence remain correct
# ============================================================================

def test_evidence_traces_and_persistence_remain_correct():
    """Verify evidence references, chronological trace steps, and DB persistence."""
    incident_id, service, ev1_id = create_test_incident()
    diag_id = f"evi-diag-hlth-{uuid.uuid4().hex[:8]}"

    turn1 = {
        "thought": "Probing /health/db to check database connectivity.",
        "action": "execute_tool",
        "tool_call": {"tool_name": "check_service_health", "arguments": {"service_name": service, "endpoint": "/health/db"}},
        "revised_hypotheses": ["DB failure"],
        "final_investigation": None,
    }
    turn2 = {
        "thought": "Database check confirmed failure.",
        "action": "finalize",
        "tool_call": None,
        "revised_hypotheses": [],
        "final_investigation": {
            "incident_id": incident_id,
            "suspected_root_cause": "Database connection pool exhaustion on payments-service",
            "supporting_evidence_ids": [ev1_id, diag_id],
            "supporting_evidence": [
                {"evidence_id": ev1_id, "observed_value": 4.5, "reasoning": "High latency"},
                {"evidence_id": diag_id, "observed_value": {"status_code": 503, "is_healthy": False, "latency_ms": 8.0}, "reasoning": "Database check failed"},
            ],
            "alternative_hypotheses": [],
            "confidence": "HIGH",
            "confidence_justification": "Corroborated by /health/db response",
            "missing_evidence": [],
            "recommended_next_action": "Check pg_stat_activity",
        },
    }

    mock_provider = MultiTurnMockLLMProvider([turn1, turn2])

    obs = DiagnosticObservation(
        evidence_id=diag_id,
        tool_name="check_service_health",
        arguments={"service_name": service, "endpoint": "/health/db"},
        success=True,
        result={"status_code": 503, "is_healthy": False},
        observed_value={"status_code": 503, "is_healthy": False, "latency_ms": 8.0},
        metric_name=f"{service}_health",
        source="service_health",
        timestamp=datetime.now(timezone.utc),
    )

    mock_health = MagicMock()
    mock_health.is_read_only = True
    mock_health.name = "check_service_health"
    mock_health.description = "Health"
    mock_health.parameters_schema = {}
    mock_health.execute.return_value = obs

    registry = DiagnosticToolRegistry()
    registry.register(mock_health)

    agent = DiagnosticAgent(
        provider=mock_provider,
        tool_registry=registry,
        max_turns=3,
        persist_evidence=True,
    )

    with patch.object(agent, "_persist_observation_to_db") as mock_persist:
        result = agent.investigate(incident_id=incident_id, strict=True)

    assert result.status == "success"
    mock_persist.assert_called_once_with(incident_id, obs)
    assert len(result.investigation_trace) == 2
    assert result.investigation_trace[0].action == "execute_tool"
    assert result.investigation_trace[1].action == "finalize"
    assert result.validation.is_valid is True
    assert result.validation.validated_evidence_count == 2


# ============================================================================
# 10. Ground-truth isolation remains intact
# ============================================================================

def test_ground_truth_isolation_strictly_enforced():
    """Verify that any presence of ground truth keys in context raises GroundTruthLeakageError."""
    incident_id, service, ev1_id = create_test_incident()

    contaminated_context = {
        "incident_id": incident_id,
        "service": service,
        "observed_evidence": [{"evidence_id": ev1_id, "value": 4.5}],
        "injected_fault": "database_connection_pool_starvation",  # Forbidden key
    }

    agent = DiagnosticAgent(provider=MultiTurnMockLLMProvider([]), max_turns=2)
    with pytest.raises(GroundTruthLeakageError):
        agent.investigate(incident_id=incident_id, strict=True, context=contaminated_context)


# ============================================================================
# 11. Security restrictions continue rejecting prohibited tools and actions
# ============================================================================

def test_security_restrictions_reject_prohibited_tools_and_actions():
    """Verify shell, command execution, and mutation attempts are strictly blocked."""
    registry = DiagnosticToolRegistry()
    registry.register(QueryPrometheusTool(client=MagicMock()))
    registry.register(CheckServiceHealthTool())

    # Prohibited shell actions
    for cmd in ("bash", "sh", "exec", "powershell", "run_command"):
        with pytest.raises(SecurityViolationError):
            registry.validate_action_safety(cmd)

    # Prohibited remediation actions
    for act in ("restart_service", "reboot_node", "delete_pod", "rollback_deployment"):
        with pytest.raises(SecurityViolationError):
            registry.validate_action_safety(act)

    # Health endpoint allowlist
    health_tool = CheckServiceHealthTool()
    with pytest.raises(DisallowedActionError):
        health_tool.execute(service_name="payments-service", endpoint="/api/v1/delete")


# ============================================================================
# 12. Existing single-shot and iterative investigation API contracts compatible
# ============================================================================

def test_single_shot_and_iterative_api_contracts_compatible():
    """Verify both single-shot and iterative modes satisfy InvestigationResult contract."""
    incident_id, service, ev1_id = create_test_incident()

    diagnosis = {
        "incident_id": incident_id,
        "suspected_root_cause": "External gateway timeout",
        "supporting_evidence_ids": [ev1_id],
        "supporting_evidence": [
            {"evidence_id": ev1_id, "observed_value": 4.5, "reasoning": "High latency"}
        ],
        "alternative_hypotheses": [],
        "confidence": "HIGH",
        "confidence_justification": "Corroborated by telemetry",
        "missing_evidence": [],
        "recommended_next_action": "Check gateway",
    }

    mock_provider = MultiTurnMockLLMProvider([diagnosis])

    # Single-shot mode
    single_res = investigate_incident(
        incident_id=incident_id,
        provider=mock_provider,
        strict=True,
        iterative=False,
    )
    assert isinstance(single_res, InvestigationResult)
    assert single_res.investigation_mode == "single-shot"
    assert single_res.iterations_count == 1
    assert single_res.status == "success"

    # Iterative mode
    iterative_decision = {
        "thought": "Immediate diagnosis",
        "action": "finalize",
        "tool_call": None,
        "revised_hypotheses": [],
        "final_investigation": diagnosis,
    }
    mock_iter_provider = MultiTurnMockLLMProvider([iterative_decision])
    iter_res = investigate_incident(
        incident_id=incident_id,
        provider=mock_iter_provider,
        strict=True,
        iterative=True,
        max_turns=3,
    )
    assert isinstance(iter_res, InvestigationResult)
    assert iter_res.investigation_mode == "iterative"
    assert iter_res.status == "success"
    assert iter_res.investigation.suspected_root_cause == single_res.investigation.suspected_root_cause
