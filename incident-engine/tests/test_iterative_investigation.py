import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.db.repository import (
    create_incident,
    create_incident_evidence,
    get_incident_by_id,
    get_evidence_by_incident_id,
)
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
from app.clients.prometheus import PrometheusQueryResult, PrometheusStatus, PrometheusMetricSeries

client = TestClient(app)


# ============================================================================
# Helpers and Multi-Turn Mock Provider
# ============================================================================

class MultiTurnMockLLMProvider(LLMProvider):
    """
    Mock LLM provider that returns scripted turn decisions in sequence.
    Allows exact testing of multi-turn diagnostic reasoning loops without external API calls.
    """

    def __init__(self, turns: List[Dict[str, Any]], model_name: str = "mock-gemini-agent"):
        self._turns = list(turns)
        self._current_index = 0
        self._model_name = model_name

    @property
    def provider_name(self) -> str:
        return "mock-iterative-provider"

    @property
    def model_name(self) -> str:
        return self._model_name

    def generate_investigation(
        self,
        prompt: str,
        system_instruction: str,
        response_schema: Any,
    ) -> Dict[str, Any]:
        if self._current_index >= len(self._turns):
            # If turns exhausted, return the last turn payload
            return self._turns[-1]
        payload = self._turns[self._current_index]
        self._current_index += 1
        return payload

    def verify_model_availability(self) -> bool:
        return True


def create_test_incident(suffix: Optional[str] = None):
    """Create a test incident with initial alert telemetry snapshot."""
    uid = suffix or uuid.uuid4().hex[:6]
    service = f"payments-service-{uid}"
    incident_id = f"inc-diag-{uid}"

    create_incident(
        incident_id=incident_id,
        service=service,
        alert_name="HighPaymentFailureRate",
        severity="critical",
        title="Payment failures exceeded safe threshold",
        description="Payment failure rate observed at 0.28 failures/sec",
    )

    ev1_id = f"evi-init-failrate-{uid}"
    create_incident_evidence(
        evidence_id=ev1_id,
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failure_rate",
        value=0.28,
        description="Observed initial failure rate 0.28/s",
    )

    return incident_id, service, ev1_id


# ============================================================================
# 1. Restricted Read-Only Diagnostic Tools Tests
# ============================================================================

def test_query_prometheus_tool_executes_safely():
    """Verify QueryPrometheusTool performs read-only metric queries safely and returns structured observation."""
    mock_prom = MagicMock()
    mock_result = PrometheusQueryResult(
        query="rate(payment_failures_total[1m])",
        success=True,
        status=PrometheusStatus.SUCCESS,
        status_code=200,
        latency_ms=12.5,
        results=[
            PrometheusMetricSeries(
                metric={"__name__": "payment_failures_total", "service": "payments-service"},
                value=42.0,
                raw_value="42",
                timestamp=1700000000.0,
            )
        ],
    )
    mock_prom.query_sync.return_value = mock_result

    tool = QueryPrometheusTool(client=mock_prom)
    assert tool.is_read_only is True
    assert tool.name == "query_prometheus_metric"

    obs = tool.execute(query="rate(payment_failures_total[1m])")
    assert obs.success is True
    assert obs.tool_name == "query_prometheus_metric"
    assert obs.evidence_id.startswith("evi-diag-prom-")
    assert obs.observed_value == 42.0
    assert obs.source == "prometheus"

    # Convert to standard evidence dictionary format
    evi_dict = obs.to_evidence_dict()
    assert evi_dict["evidence_id"] == obs.evidence_id
    assert evi_dict["evidence_type"] == "diagnostic_check"
    assert evi_dict["value"] == 42.0


def test_query_prometheus_tool_rejects_injection_and_unsafe_queries():
    """Verify QueryPrometheusTool rejects unsafe injection patterns or commands."""
    tool = QueryPrometheusTool()
    with pytest.raises(DisallowedActionError) as exc_info:
        tool.execute(query="rate(payment_failures_total[1m]); drop table incidents;")
    assert "disallowed token" in str(exc_info.value).lower()


def test_check_service_health_tool_executes_safely():
    """Verify CheckServiceHealthTool performs read-only HTTP GET and returns structured observation."""
    tool = CheckServiceHealthTool()
    assert tool.is_read_only is True
    assert tool.name == "check_service_health"

    # Mock httpx GET
    with patch("httpx.Client.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"status": "ok", "service": "payments-service", "database": "connected"}
        mock_get.return_value = mock_resp

        obs = tool.execute(service_name="payments-service", endpoint="/health/db")
        assert obs.success is True
        assert obs.tool_name == "check_service_health"
        assert obs.evidence_id.startswith("evi-diag-hlth-")
        assert obs.observed_value["status_code"] == 200
        assert obs.observed_value["is_healthy"] is True


def test_check_service_health_tool_rejects_non_whitelisted_endpoints():
    """Verify CheckServiceHealthTool rejects arbitrary or mutating endpoints."""
    tool = CheckServiceHealthTool()
    with pytest.raises(DisallowedActionError) as exc_info:
        tool.execute(service_name="payments-service", endpoint="/admin/reboot")
    assert "not permitted" in str(exc_info.value).lower()


# ============================================================================
# 2. Strict Security Boundaries: Zero Shell Access & Zero Remediation
# ============================================================================

def test_registry_strictly_blocks_unrestricted_shell_access():
    """Verify that any attempt to execute shell or terminal commands is strictly blocked as a SecurityViolationError."""
    registry = DiagnosticToolRegistry()
    registry.register(QueryPrometheusTool())
    registry.register(CheckServiceHealthTool())

    forbidden_shell_commands = [
        "bash", "sh", "powershell", "cmd", "exec_command", "run_shell", "terminal_command"
    ]

    for shell_cmd in forbidden_shell_commands:
        with pytest.raises(SecurityViolationError) as exc_info:
            registry.execute(shell_cmd, {"command": "uptime"})
        assert "SECURITY VIOLATION" in str(exc_info.value)
        assert "shell" in str(exc_info.value).lower()


def test_registry_strictly_blocks_remediation_actions():
    """Verify that any attempt to perform remediation (restart, rollback, delete) is strictly blocked."""
    registry = DiagnosticToolRegistry()
    registry.register(QueryPrometheusTool())
    registry.register(CheckServiceHealthTool())

    forbidden_remediation_actions = [
        "restart_service", "reboot_node", "rollback_deployment", "delete_pod", "patch_config", "scale_service"
    ]

    for rem_action in forbidden_remediation_actions:
        with pytest.raises(SecurityViolationError) as exc_info:
            registry.execute(rem_action, {"service": "payments-service"})
        assert "REMEDIATION VIOLATION" in str(exc_info.value)
        assert "remediation" in str(exc_info.value).lower()


def test_registry_blocks_unknown_tools():
    """Verify that non-whitelisted actions raise DisallowedActionError."""
    registry = DiagnosticToolRegistry()
    registry.register(QueryPrometheusTool())

    with pytest.raises(DisallowedActionError) as exc_info:
        registry.execute("unknown_arbitrary_action", {})
    assert "not in the permitted diagnostic tool whitelist" in str(exc_info.value)


# ============================================================================
# 3. Multi-Turn Iterative Reasoning & Hypothesis Revision
# ============================================================================

def test_iterative_agent_gathers_diagnostic_evidence_and_revises_hypothesis():
    """
    Test multi-turn diagnostic workflow:
    - Turn 1: Initial hypothesis is payment gateway timeout; agent checks /health/db on payments-service.
    - Observation: Health check returns 503 (Database connection failed).
    - Turn 2: Agent inspects observation, revises hypothesis to DB connection pool exhaustion, and finalizes diagnosis
      grounded in the newly collected diagnostic evidence ID!
    """
    incident_id, service, ev1_id = create_test_incident()

    # Pre-calculated diagnostic evidence ID for mock observation
    expected_diag_id = f"evi-diag-hlth-{uuid.uuid4().hex[:8]}"

    # Turn 1 Decision: Execute tool to check service database health
    turn1_decision = {
        "thought": "Initial failure rate spike could be gateway timeout or internal DB failure. Checking payments-service database health.",
        "action": "execute_tool",
        "tool_call": {
            "tool_name": "check_service_health",
            "arguments": {"service_name": "payments-service", "endpoint": "/health/db"},
        },
        "revised_hypotheses": [
            "External payment gateway timeout",
            "PostgreSQL database connection pool exhaustion",
        ],
        "final_investigation": None,
    }

    # Turn 2 Decision: Finalize diagnosis citing both the initial evidence AND the newly gathered diagnostic observation!
    turn2_decision = {
        "thought": "The health check returned database connectivity failure. This falsifies the gateway hypothesis and confirms database pool exhaustion.",
        "action": "finalize",
        "tool_call": None,
        "revised_hypotheses": [
            "PostgreSQL database connection pool exhaustion on payments-service",
        ],
        "final_investigation": {
            "incident_id": incident_id,
            "suspected_root_cause": "PostgreSQL database connection pool exhaustion on payments-service",
            "supporting_evidence_ids": [ev1_id, expected_diag_id],
            "supporting_evidence": [
                {
                    "evidence_id": ev1_id,
                    "observed_value": 0.28,
                    "reasoning": "Spike in failure rate prompted investigation",
                },
                {
                    "evidence_id": expected_diag_id,
                    "observed_value": {"status_code": 503, "is_healthy": False, "latency_ms": 25.0},
                    "reasoning": "Diagnostic check /health/db revealed HTTP 503 database disconnection",
                },
            ],
            "alternative_hypotheses": [
                "External payment gateway outage (ruled out by database health failure)",
            ],
            "confidence": "HIGH",
            "confidence_justification": "Corroborated by active 503 DB health probe response and elevated failure rate",
            "missing_evidence": [],
            "recommended_next_action": "Check active Postgres connections via pg_stat_activity on database host",
        },
    }

    mock_provider = MultiTurnMockLLMProvider([turn1_decision, turn2_decision])

    # Mock the health tool execution so it returns the exact diagnostic evidence ID
    mock_health_tool = MagicMock()
    mock_health_tool.is_read_only = True
    mock_health_tool.name = "check_service_health"
    mock_health_tool.description = "Health probe"
    mock_health_tool.parameters_schema = {}
    mock_health_tool.execute.return_value = DiagnosticObservation(
        evidence_id=expected_diag_id,
        tool_name="check_service_health",
        arguments={"service_name": "payments-service", "endpoint": "/health/db"},
        success=True,
        result={"status_code": 503, "is_healthy": False, "error": "Database connection failed"},
        observed_value={"status_code": 503, "is_healthy": False, "latency_ms": 25.0},
        metric_name="payments-service_health",
        source="service_health",
        timestamp=datetime.now(timezone.utc),
    )

    registry = DiagnosticToolRegistry()
    registry.register(mock_health_tool)

    agent = DiagnosticAgent(
        provider=mock_provider,
        tool_registry=registry,
        max_turns=3,
        persist_evidence=True,
    )

    result = agent.investigate(incident_id=incident_id, strict=True)

    assert result.status == "success"
    assert result.investigation_mode == "iterative"
    assert result.iterations_count == 2
    assert "check_service_health" in result.diagnostic_checks_performed
    assert len(result.investigation_trace) == 2

    # Check trace steps
    step1 = result.investigation_trace[0]
    assert step1.turn == 1
    assert step1.action == "execute_tool"
    assert step1.tool_call.tool_name == "check_service_health"
    assert step1.observation.evidence_id == expected_diag_id

    step2 = result.investigation_trace[1]
    assert step2.turn == 2
    assert step2.action == "finalize"

    # Verify final investigation is grounded in the newly collected diagnostic evidence ID
    assert result.investigation.suspected_root_cause == "PostgreSQL database connection pool exhaustion on payments-service"
    assert expected_diag_id in result.investigation.supporting_evidence_ids
    assert result.validation.is_valid is True
    assert result.validation.validated_evidence_count == 2
    assert result.validation.fabricated_evidence_count == 0


# ============================================================================
# 4. Grounding Validation on Diagnostic Evidence
# ============================================================================

def test_fabricated_diagnostic_evidence_id_is_rejected():
    """Verify that referencing a diagnostic evidence ID that was NEVER gathered by tools is rejected as fabricated."""
    incident_id, service, ev1_id = create_test_incident()

    fake_diag_id = "evi-diag-hallucinated-fake-123"

    turn1_finalize_with_fake = {
        "thought": "Concurring immediately without running tools.",
        "action": "finalize",
        "tool_call": None,
        "revised_hypotheses": [],
        "final_investigation": {
            "incident_id": incident_id,
            "suspected_root_cause": "Network partition",
            "supporting_evidence_ids": [fake_diag_id],
            "supporting_evidence": [
                {
                    "evidence_id": fake_diag_id,
                    "observed_value": "imaginary",
                    "reasoning": "Made up",
                }
            ],
            "alternative_hypotheses": [],
            "confidence": "HIGH",
            "confidence_justification": "Fake data",
            "missing_evidence": [],
            "recommended_next_action": "Check route table",
        },
    }

    mock_provider = MultiTurnMockLLMProvider([turn1_finalize_with_fake])
    agent = DiagnosticAgent(provider=mock_provider, max_turns=2)

    with pytest.raises(InvestigationValidationError) as exc_info:
        agent.investigate(incident_id=incident_id, strict=True)
    assert "FABRICATED_EVIDENCE_ID" in str(exc_info.value)


# ============================================================================
# 5. Bounded Iterations Enforcement
# ============================================================================

def test_iterative_agent_respects_max_turns_limit():
    """Verify agent loop terminates cleanly within max_turns limit and synthesizes final diagnosis."""
    incident_id, service, ev1_id = create_test_incident()

    # Agent perpetually requests tools without finalizing
    infinite_tool_turn = {
        "thought": "Need more data, querying metric.",
        "action": "execute_tool",
        "tool_call": {
            "tool_name": "query_prometheus_metric",
            "arguments": {"query": "payment_failure_rate"},
        },
        "revised_hypotheses": ["Plausible hypothesis A"],
        "final_investigation": None,
    }

    # Final forced synthesis payload
    final_synthesis_payload = {
        "incident_id": incident_id,
        "suspected_root_cause": "Elevated payment failures observed in Prometheus telemetry",
        "supporting_evidence_ids": [ev1_id],
        "supporting_evidence": [
            {
                "evidence_id": ev1_id,
                "observed_value": 0.28,
                "reasoning": "Corroborated by initial telemetry",
            }
        ],
        "alternative_hypotheses": [],
        "confidence": "MEDIUM",
        "confidence_justification": "Max turns reached with partial observations",
        "missing_evidence": ["Postgres slow query logs"],
        "recommended_next_action": "Manually inspect payment gateway status",
    }

    mock_prom = MagicMock()
    mock_prom.query_sync.return_value = PrometheusQueryResult(
        query="payment_failure_rate",
        success=True,
        status=PrometheusStatus.SUCCESS,
        status_code=200,
        latency_ms=10.0,
        results=[
            PrometheusMetricSeries(
                metric={"__name__": "payment_failure_rate"},
                value=0.28,
            )
        ],
    )

    registry = DiagnosticToolRegistry()
    registry.register(QueryPrometheusTool(client=mock_prom))

    # Supply 2 infinite turns, then final synthesis payload
    mock_provider = MultiTurnMockLLMProvider([
        infinite_tool_turn,
        infinite_tool_turn,
        final_synthesis_payload,
    ])

    agent = DiagnosticAgent(
        provider=mock_provider,
        tool_registry=registry,
        max_turns=2,
    )

    result = agent.investigate(incident_id=incident_id, strict=True)

    assert result.status == "success"
    assert result.iterations_count == 2
    assert result.investigation is not None
    assert result.investigation.confidence == ConfidenceLevel.MEDIUM


# ============================================================================
# 6. Backward Compatibility: Single-Shot Mode
# ============================================================================

def test_investigate_incident_backward_compatibility_single_shot():
    """Verify that calling investigate_incident with iterative=False runs single-shot without tool execution."""
    incident_id, service, ev1_id = create_test_incident()

    single_shot_payload = {
        "incident_id": incident_id,
        "suspected_root_cause": "External gateway timeout",
        "supporting_evidence_ids": [ev1_id],
        "supporting_evidence": [
            {
                "evidence_id": ev1_id,
                "observed_value": 0.28,
                "reasoning": "Direct evidence",
            }
        ],
        "alternative_hypotheses": [],
        "confidence": "HIGH",
        "confidence_justification": "Clear signal",
        "missing_evidence": [],
        "recommended_next_action": "Check gateway",
    }

    mock_provider = MultiTurnMockLLMProvider([single_shot_payload])

    result = investigate_incident(
        incident_id=incident_id,
        provider=mock_provider,
        strict=True,
        iterative=False,
    )

    assert result.status == "success"
    assert result.investigation_mode == "single-shot"
    assert result.iterations_count == 1
    assert len(result.diagnostic_checks_performed) == 0


# ============================================================================
# 7. FastAPI Endpoint Integration
# ============================================================================

def test_api_investigate_endpoint_supports_iterative_param():
    """Verify POST /api/v1/incidents/{incident_id}/investigate accepts iterative and max_turns query parameters."""
    incident_id, service, ev1_id = create_test_incident()

    final_payload = {
        "incident_id": incident_id,
        "suspected_root_cause": "Payment processor failure",
        "supporting_evidence_ids": [ev1_id],
        "supporting_evidence": [
            {
                "evidence_id": ev1_id,
                "observed_value": 0.28,
                "reasoning": "Failure spike",
            }
        ],
        "alternative_hypotheses": [],
        "confidence": "HIGH",
        "confidence_justification": "Telemetry evidence",
        "missing_evidence": [],
        "recommended_next_action": "Verify upstream status",
    }

    mock_provider = MultiTurnMockLLMProvider([
        {
            "thought": "Immediate finalization",
            "action": "finalize",
            "tool_call": None,
            "revised_hypotheses": [],
            "final_investigation": final_payload,
        }
    ])

    with patch("app.main.investigate_incident") as mock_investigate:
        mock_investigate.return_value = InvestigationResult(
            status="success",
            incident_id=incident_id,
            investigation=StructuredInvestigationOutput.model_validate(final_payload),
            investigation_mode="iterative",
            iterations_count=1,
            provider="mock-provider",
            model="mock-model",
            observed_evidence_count=1,
        )

        response = client.post(
            f"/api/v1/incidents/{incident_id}/investigate?iterative=true&max_turns=3&strict=true"
        )
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "success"
        assert data["investigation_mode"] == "iterative"
        mock_investigate.assert_called_once_with(
            incident_id=incident_id,
            strict=True,
            iterative=True,
            max_turns=3,
        )


# ============================================================================
# Focused Tests for Phase 8 Diagnostic Quality & Semantics
# ============================================================================

def test_tools_reject_empty_arguments():
    """Verify that all diagnostic tools reject empty arguments without crashing."""
    health_tool = CheckServiceHealthTool()
    alerts_tool = CheckServiceAlertsTool()
    prom_tool = QueryPrometheusTool()

    # 1. Health tool called with empty dict
    obs_hlth = health_tool.execute()
    assert obs_hlth.success is False
    assert obs_hlth.result["status"] == "invalid_arguments"
    assert "service_name" in obs_hlth.error

    # 2. Alerts tool called with empty dict
    obs_alrt = alerts_tool.execute()
    assert obs_alrt.success is False
    assert obs_alrt.result["status"] == "invalid_arguments"
    assert "service_name" in obs_alrt.error

    # 3. Prometheus metric tool called with empty dict
    obs_prom = prom_tool.execute()
    assert obs_prom.success is False
    assert obs_prom.result["status"] == "invalid_arguments"
    assert "query" in obs_prom.error


def test_agent_does_not_silently_default_tool_arguments():
    """
    Verify that DiagnosticAgent does NOT silently inject service_name
    when the agent passes empty arguments in tool_call.
    """
    incident_id, service, ev1_id = create_test_incident()

    # Agent requests check_service_health with empty arguments
    mock_provider = MultiTurnMockLLMProvider([
        {
            "thought": "Probing health with empty arguments",
            "action": "execute_tool",
            "tool_call": {
                "tool_name": "check_service_health",
                "arguments": {},  # Model failed to supply service_name!
            },
            "revised_hypotheses": ["Service down"],
            "final_investigation": None,
        },
        {
            "thought": "Finalize after seeing invalid argument error",
            "action": "finalize",
            "tool_call": None,
            "revised_hypotheses": [],
            "final_investigation": {
                "incident_id": incident_id,
                "suspected_root_cause": "Inconclusive due to invalid check",
                "supporting_evidence_ids": [ev1_id],
                "supporting_evidence": [{"evidence_id": ev1_id, "observed_value": 0.28, "reasoning": "Observed"}],
                "alternative_hypotheses": [],
                "confidence": "LOW",
                "confidence_justification": "Evidence is inconclusive",
                "missing_evidence": ["Health status not obtained"],
                "recommended_next_action": "Check configuration",
            },
        },
    ])

    registry = DiagnosticToolRegistry()
    registry.register(CheckServiceHealthTool())

    agent = DiagnosticAgent(
        provider=mock_provider,
        tool_registry=registry,
        max_turns=3,
        persist_evidence=False,
    )

    context = {
        "incident_id": incident_id,
        "service": "payments-service",
        "alert_name": "HighPaymentFailureRate",
        "observed_evidence": [{"evidence_id": ev1_id, "name": "fail_rate", "value": 0.28}],
    }
    result = agent.investigate(incident_id=incident_id, strict=True, context=context)

    # In turn 1 trace: arguments must remain empty and observation must be failure
    step_1 = result.investigation_trace[0]
    assert step_1.tool_call.arguments == {}
    assert step_1.observation.success is False
    assert step_1.observation.result["status"] == "invalid_arguments"
    assert "service_name" in step_1.observation.error


def test_health_tool_probe_failure_vs_service_failure():
    """
    Verify that connection failure (probe reachability issue) is explicitly
    distinguished from verified service unhealthiness (HTTP 500/503).
    """
    import httpx

    tool = CheckServiceHealthTool()

    # Case A: Connection refused (probe reachability failure)
    with patch("httpx.Client.get", side_effect=httpx.ConnectError("Connection refused")):
        obs_conn = tool.execute(service_name="payments-service", endpoint="/health")
        assert obs_conn.success is False
        assert obs_conn.result["status"] == "probe_connection_failed"
        assert obs_conn.result["is_healthy"] is False
        assert obs_conn.observed_value["probe_status"] == "connection_refused"
        assert obs_conn.observed_value["probe_reachable"] is False
        assert "Diagnostic probe connection refused" in obs_conn.error

    # Case B: HTTP 503 response from reachable service (service dependency failure)
    mock_resp_503 = MagicMock()
    mock_resp_503.status_code = 503
    mock_resp_503.json.return_value = {"status": "error", "database": "disconnected"}
    with patch("httpx.Client.get", return_value=mock_resp_503):
        obs_503 = tool.execute(service_name="payments-service", endpoint="/health/db")
        assert obs_503.success is True  # Probe reached service successfully
        assert obs_503.result["status"] == "unhealthy"
        assert obs_503.result["is_healthy"] is False
        assert obs_503.observed_value["status_code"] == 503
        assert obs_503.observed_value["is_healthy"] is False


def test_alerts_tool_query_failure_vs_empty_alerts():
    """
    Verify that an alert query returning 0 active alerts is distinguishable
    from an unavailable or failed Prometheus query.
    """
    # Case A: Successful query returning 0 active alerts
    mock_client_empty = MagicMock()
    mock_client_empty.query_sync.return_value = PrometheusQueryResult(
        success=True,
        status=PrometheusStatus.SUCCESS,
        query='ALERTS{service="payments-service"}',
        results=[],
    )
    tool_empty = CheckServiceAlertsTool(client=mock_client_empty)
    obs_empty = tool_empty.execute(service_name="payments-service")
    assert obs_empty.success is True
    assert obs_empty.result["status"] == "no_matches"
    assert obs_empty.observed_value == 0
    assert obs_empty.error is None

    # Case B: Prometheus unavailable / connection refused
    mock_client_failed = MagicMock()
    mock_client_failed.query_sync.return_value = PrometheusQueryResult(
        success=False,
        status=PrometheusStatus.UNAVAILABLE,
        query='ALERTS{service="payments-service"}',
        results=[],
        error_message="Connection failed: [WinError 10061] target machine actively refused it",
    )
    tool_failed = CheckServiceAlertsTool(client=mock_client_failed)
    obs_failed = tool_failed.execute(service_name="payments-service")
    assert obs_failed.success is False
    assert obs_failed.result["status"] == "unavailable"
    assert obs_failed.observed_value is None
    assert "Connection failed" in obs_failed.error


def test_service_alias_handling_notification_worker():
    """
    Verify that 'notification-worker' is recognized and mapped to 'notification-service'
    in both CheckServiceHealthTool and CheckServiceAlertsTool.
    """
    # 1. Health tool accepts notification-worker
    health_tool = CheckServiceHealthTool()
    with patch("httpx.Client.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"status": "ok", "service": "notification-worker"}
        mock_get.return_value = mock_resp

        obs_hlth = health_tool.execute(service_name="notification-worker", endpoint="/health")
        assert obs_hlth.success is True
        assert obs_hlth.result["service"] == "notification-worker"
        assert obs_hlth.result["is_healthy"] is True

    # 2. Alerts tool normalizes notification-worker to notification-service
    query = 'ALERTS{service="notification-service",alertstate="firing"}'
    mock_client = MagicMock()
    mock_client.query_sync.return_value = PrometheusQueryResult(
        success=True,
        status=PrometheusStatus.SUCCESS,
        query=query,
        results=[],
    )
    alerts_tool = CheckServiceAlertsTool(client=mock_client)
    obs_alrt = alerts_tool.execute(service_name="notification-worker")
    assert obs_alrt.success is True
    # Verify the query was made for canonical 'notification-service'
    mock_client.query_sync.assert_called_once_with(query=query)
    assert obs_alrt.result["service"] == "notification-service"


def test_gemini_schema_preserves_tool_arguments_properties():
    """
    Verify that when DiagnosticTurnDecision is sanitized for Google Gemini Developer API,
    DiagnosticToolArguments retains declared properties ('service_name', 'endpoint', 'query')
    without 'additionalProperties'. This guarantees Gemini's constrained decoding grammar
    permits non-empty tool argument generation.
    """
    from app.investigation.providers.gemini import sanitize_schema_for_gemini
    from app.investigation.models import DiagnosticTurnDecision, DiagnosticToolCall, DiagnosticToolArguments

    sanitized = sanitize_schema_for_gemini(DiagnosticTurnDecision)

    # Must contain $defs
    assert "$defs" in sanitized
    defs = sanitized["$defs"]
    assert "DiagnosticToolArguments" in defs

    args_def = defs["DiagnosticToolArguments"]
    assert args_def.get("type") == "object"
    # Crucial: additionalProperties must be stripped for Developer API
    assert "additionalProperties" not in args_def
    assert "additional_properties" not in args_def

    # Crucial: properties must declare service_name, endpoint, and query
    props = args_def.get("properties", {})
    assert "service_name" in props
    assert "endpoint" in props
    assert "query" in props

    # DiagnosticToolCall must reference DiagnosticToolArguments
    call_def = defs["DiagnosticToolCall"]
    assert call_def["properties"]["arguments"]["$ref"] == "#/$defs/DiagnosticToolArguments"


def test_diagnostic_tool_arguments_dict_compatibility():
    """
    Verify that DiagnosticToolArguments behaves seamlessly like a dictionary
    for backwards compatibility, while providing clean exclusion of None fields.
    """
    from app.investigation.models import DiagnosticToolArguments, DiagnosticToolCall

    # 1. Empty arguments
    empty_args = DiagnosticToolArguments()
    assert empty_args.to_dict() == {}
    assert dict(empty_args) == {}
    assert empty_args == {}
    assert {} == empty_args
    assert "service_name" not in empty_args
    assert empty_args.get("service_name") is None

    # 2. Populated arguments
    args = DiagnosticToolArguments(service_name="payments-service", endpoint="/health/db")
    assert args.to_dict() == {"service_name": "payments-service", "endpoint": "/health/db"}
    assert dict(args) == {"service_name": "payments-service", "endpoint": "/health/db"}
    assert args.get("service_name") == "payments-service"
    assert args["endpoint"] == "/health/db"
    assert "service_name" in args
    assert "query" not in args
    assert args == {"service_name": "payments-service", "endpoint": "/health/db"}

    # 3. Pydantic DiagnosticToolCall parses raw dict into DiagnosticToolArguments
    call = DiagnosticToolCall(tool_name="check_service_health", arguments={"service_name": "orders-service"})
    assert isinstance(call.arguments, DiagnosticToolArguments)
    assert call.arguments.to_dict() == {"service_name": "orders-service"}
    assert call.arguments.get("service_name") == "orders-service"


def test_empty_or_malformed_arguments_lead_to_corrective_feedback():
    """
    Verify that executing tools with empty or malformed arguments produces structured
    failures with informative errors that are fed back into prompt diagnostic history.
    """
    from app.investigation.tools.health_tool import CheckServiceHealthTool
    from app.investigation.tools.alerts_tool import CheckServiceAlertsTool
    from app.investigation.tools.prometheus_tool import QueryPrometheusTool
    from app.investigation.prompts import build_iterative_turn_prompt
    from app.investigation.models import InvestigationStep, DiagnosticToolCall, DiagnosticToolArguments

    hlth = CheckServiceHealthTool()
    alrt = CheckServiceAlertsTool()
    prom = QueryPrometheusTool()

    # Empty health call
    obs_hlth = hlth.execute(**{})
    assert obs_hlth.success is False
    assert obs_hlth.result["status"] == "invalid_arguments"
    assert "service_name" in obs_hlth.error

    # Empty alerts call
    obs_alrt = alrt.execute(**{})
    assert obs_alrt.success is False
    assert obs_alrt.result["status"] == "invalid_arguments"
    assert "service_name" in obs_alrt.error

    # Empty prometheus query
    obs_prom = prom.execute(**{})
    assert obs_prom.success is False
    assert obs_prom.result["status"] == "invalid_arguments"
    assert "query" in obs_prom.error

    # Verify corrective feedback appears in iterative prompt history
    step = InvestigationStep(
        turn=1,
        thought="Attempted health check",
        action="execute_tool",
        tool_call=DiagnosticToolCall(tool_name="check_service_health", arguments=DiagnosticToolArguments()),
        observation=obs_hlth,
    )
    prompt = build_iterative_turn_prompt(
        current_turn=2,
        max_turns=3,
        context={"incident_id": "inc-corr-1", "service": "payments-service"},
        accumulated_evidence=[obs_hlth.to_evidence_dict()],
        trace=[step],
        available_tools=[],
    )
    assert "invalid_arguments" in prompt
    assert "Missing required argument 'service_name'" in prompt



def test_invalid_tool_calls_disallow_unjustified_high_confidence():
    """
    Verify that when all attempted diagnostic checks fail (e.g. invalid arguments or unreachable),
    HIGH confidence is rejected by the validator in strict mode and flagged in non-strict mode,
    while calibrated LOW or MEDIUM confidence is permitted.
    """
    import pytest
    from app.investigation.models import StructuredInvestigationOutput, ConfidenceLevel
    from app.investigation.validator import validate_investigation_result
    from app.investigation.exceptions import InvestigationValidationError

    # Context with 1 initial metric and 1 failed diagnostic check (invalid arguments)
    evidence_context = [
        {
            "evidence_id": "evi-met-1",
            "evidence_type": "metric",
            "name": "payment_failure_rate",
            "value": 0.28,
            "metadata": {"success": True},
            "description": "Payment failure rate elevated",
        },
        {
            "evidence_id": "evi-diag-1",
            "evidence_type": "diagnostic_check",
            "name": "check_service_health",
            "value": None,
            "metadata": {"success": False, "status": "invalid_arguments", "error": "Missing service_name"},
            "description": "Failed diagnostic check",
        },
    ]

    output_high = StructuredInvestigationOutput(
        incident_id="inc-test-conf-1",
        suspected_root_cause="payments-service crashed",
        supporting_evidence_ids=["evi-met-1"],
        supporting_evidence=[],
        alternative_hypotheses=[],
        confidence=ConfidenceLevel.HIGH,
        confidence_justification="Assuming crash despite diagnostic check failing",
        missing_evidence=["Health check had invalid arguments"],
        recommended_next_action="Rerun check with valid service_name",
    )

    # In strict mode, HIGH confidence must be rejected
    with pytest.raises(InvestigationValidationError) as exc_info:
        validate_investigation_result(
            output=output_high,
            supplied_evidence=evidence_context,
            expected_incident_id="inc-test-conf-1",
            strict=True,
        )
    assert "UNJUSTIFIED_HIGH_CONFIDENCE" in str(exc_info.value)

    # In non-strict mode, it must be flagged
    summary = validate_investigation_result(
        output=output_high,
        supplied_evidence=evidence_context,
        expected_incident_id="inc-test-conf-1",
        strict=False,
    )
    assert summary.is_valid is False
    assert any("UNJUSTIFIED_HIGH_CONFIDENCE" in f for f in summary.flags)

    # Calibrated LOW confidence passes validation
    output_low = output_high.model_copy(update={"confidence": ConfidenceLevel.LOW})
    summary_low = validate_investigation_result(
        output=output_low,
        supplied_evidence=evidence_context,
        expected_incident_id="inc-test-conf-1",
        strict=True,
    )
    assert summary_low.is_valid is True


