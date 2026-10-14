"""
Tests for LangGraph-based iterative diagnostic investigation agent.

Verifies that the investigation executes through a compiled LangGraph graph,
tool requests follow correct conditional routes, observations are available to
subsequent model turns, the turn limit prevents infinite loops, unknown/unsafe
tools are blocked, ground-truth isolation is enforced, evidence is persisted
correctly, and provider/tool failures are handled safely.
"""
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest

from app.db.repository import (
    create_incident,
    create_incident_evidence,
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
    InvestigationGraphState,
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


# ============================================================================
# Helpers and Multi-Turn Mock Provider
# ============================================================================

class MultiTurnMockLLMProvider(LLMProvider):
    """
    Mock LLM provider that returns scripted turn decisions in sequence.
    Tracks how many times generate_investigation was called.
    """

    def __init__(self, turns: List[Dict[str, Any]], model_name: str = "mock-gemini-agent"):
        self._turns = list(turns)
        self._current_index = 0
        self._model_name = model_name
        self.call_count = 0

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
        self.call_count += 1
        if self._current_index >= len(self._turns):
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
    incident_id = f"inc-graph-{uid}"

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


def make_mock_health_tool(diag_id: str) -> MagicMock:
    """Create a mock health tool with controlled observation output."""
    mock_tool = MagicMock()
    mock_tool.is_read_only = True
    mock_tool.name = "check_service_health"
    mock_tool.description = "Health probe"
    mock_tool.parameters_schema = {}
    mock_tool.execute.return_value = DiagnosticObservation(
        evidence_id=diag_id,
        tool_name="check_service_health",
        arguments={"service_name": "payments-service", "endpoint": "/health/db"},
        success=True,
        result={"status_code": 503, "is_healthy": False, "error": "Database connection failed"},
        observed_value={"status_code": 503, "is_healthy": False, "latency_ms": 25.0},
        metric_name="payments-service_health",
        source="service_health",
        timestamp=datetime.now(timezone.utc),
    )
    return mock_tool


def make_mock_prom_tool(diag_id: str, value: float = 0.28) -> MagicMock:
    """Create a mock prometheus tool with controlled observation output."""
    mock_tool = MagicMock()
    mock_tool.is_read_only = True
    mock_tool.name = "query_prometheus_metric"
    mock_tool.description = "PromQL query"
    mock_tool.parameters_schema = {}
    mock_tool.execute.return_value = DiagnosticObservation(
        evidence_id=diag_id,
        tool_name="query_prometheus_metric",
        arguments={"query": "payment_failure_rate"},
        success=True,
        result={"value": value},
        observed_value=value,
        metric_name="payment_failure_rate",
        source="prometheus",
        timestamp=datetime.now(timezone.utc),
    )
    return mock_tool


# ============================================================================
# 1. Investigation executes through a compiled LangGraph graph
# ============================================================================

def test_agent_uses_compiled_langgraph():
    """Verify DiagnosticAgent internally uses a compiled LangGraph StateGraph."""
    agent = DiagnosticAgent(
        provider=MultiTurnMockLLMProvider([]),
        max_turns=2,
    )
    # The agent should have a _graph attribute which is a compiled graph
    assert hasattr(agent, "_graph"), "Agent must have a compiled _graph attribute"
    # Compiled LangGraph graphs have an invoke method
    assert callable(getattr(agent._graph, "invoke", None)), "Agent._graph must have an invoke() method"
    # The agent should have a _build_graph method
    assert callable(getattr(agent, "_build_graph", None)), "Agent must have a _build_graph() method"


def test_agent_graph_has_expected_nodes():
    """Verify the compiled graph contains all expected nodes."""
    agent = DiagnosticAgent(
        provider=MultiTurnMockLLMProvider([]),
        max_turns=2,
    )
    graph = agent._graph
    # LangGraph compiled graphs expose node names
    node_names = set(graph.get_graph().nodes.keys())
    expected_nodes = {"investigate", "execute_tool", "finalize", "force_finalize"}
    assert expected_nodes.issubset(node_names), (
        f"Graph nodes {node_names} missing expected nodes {expected_nodes - node_names}"
    )


# ============================================================================
# 2. Tool request follows correct conditional route
# ============================================================================

def test_tool_request_follows_execute_tool_route():
    """Verify that a tool request decision routes through execute_tool node."""
    incident_id, service, ev1_id = create_test_incident()

    diag_id = f"evi-diag-hlth-{uuid.uuid4().hex[:8]}"

    turn1 = {
        "thought": "Checking health to gather diagnostic evidence.",
        "action": "execute_tool",
        "tool_call": {
            "tool_name": "check_service_health",
            "arguments": {"service_name": service, "endpoint": "/health/db"},
        },
        "revised_hypotheses": ["DB connection issue"],
        "final_investigation": None,
    }

    turn2 = {
        "thought": "Evidence confirms DB issue. Finalizing.",
        "action": "finalize",
        "tool_call": None,
        "revised_hypotheses": ["DB pool exhaustion"],
        "final_investigation": {
            "incident_id": incident_id,
            "suspected_root_cause": "Database connection pool exhaustion",
            "supporting_evidence_ids": [ev1_id, diag_id],
            "supporting_evidence": [
                {"evidence_id": ev1_id, "observed_value": 0.28, "reasoning": "Initial evidence"},
                {"evidence_id": diag_id, "observed_value": {"status_code": 503, "is_healthy": False, "latency_ms": 25.0}, "reasoning": "Health check failure"},
            ],
            "alternative_hypotheses": [],
            "confidence": "HIGH",
            "confidence_justification": "Corroborated by diagnostic check",
            "missing_evidence": [],
            "recommended_next_action": "Check pg_stat_activity",
        },
    }

    mock_provider = MultiTurnMockLLMProvider([turn1, turn2])
    mock_health = make_mock_health_tool(diag_id)

    registry = DiagnosticToolRegistry()
    registry.register(mock_health)

    agent = DiagnosticAgent(
        provider=mock_provider,
        tool_registry=registry,
        max_turns=4,
        persist_evidence=False,
    )
    result = agent.investigate(incident_id=incident_id, strict=True)

    assert result.status == "success"
    assert result.investigation_mode == "iterative"
    assert result.iterations_count == 2
    assert len(result.investigation_trace) == 2

    # Tool was called
    assert result.investigation_trace[0].action == "execute_tool"
    assert result.investigation_trace[0].tool_call.tool_name == "check_service_health"
    assert result.investigation_trace[0].observation.evidence_id == diag_id

    # Finalization followed
    assert result.investigation_trace[1].action == "finalize"
    mock_health.execute.assert_called_once()


# ============================================================================
# 3. Tool result becomes available to next model turn
# ============================================================================

def test_tool_result_available_in_next_turn():
    """Verify that tool observation is included in accumulated evidence for the next turn prompt."""
    incident_id, service, ev1_id = create_test_incident()
    diag_id = f"evi-diag-prom-{uuid.uuid4().hex[:8]}"

    turn1 = {
        "thought": "Query prometheus for failure rate metric.",
        "action": "execute_tool",
        "tool_call": {
            "tool_name": "query_prometheus_metric",
            "arguments": {"query": "payment_failure_rate"},
        },
        "revised_hypotheses": ["Gateway timeout"],
        "final_investigation": None,
    }

    turn2 = {
        "thought": "Prometheus data confirms elevated rate. Finalizing.",
        "action": "finalize",
        "tool_call": None,
        "revised_hypotheses": ["Confirmed gateway timeout"],
        "final_investigation": {
            "incident_id": incident_id,
            "suspected_root_cause": "Payment gateway timeout",
            "supporting_evidence_ids": [ev1_id, diag_id],
            "supporting_evidence": [
                {"evidence_id": ev1_id, "observed_value": 0.28, "reasoning": "Initial metric"},
                {"evidence_id": diag_id, "observed_value": 0.28, "reasoning": "Prometheus diagnostic check"},
            ],
            "alternative_hypotheses": [],
            "confidence": "HIGH",
            "confidence_justification": "Corroborated by prometheus query",
            "missing_evidence": [],
            "recommended_next_action": "Inspect gateway logs",
        },
    }

    prompts_seen = []
    original_turns = [turn1, turn2]

    class TrackingProvider(MultiTurnMockLLMProvider):
        def generate_investigation(self, prompt, system_instruction, response_schema):
            prompts_seen.append(prompt)
            return super().generate_investigation(prompt, system_instruction, response_schema)

    mock_provider = TrackingProvider(original_turns)
    mock_prom = make_mock_prom_tool(diag_id)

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
    # The second prompt should contain the diagnostic evidence ID from the first tool call
    assert len(prompts_seen) >= 2
    assert diag_id in prompts_seen[1], "Diagnostic evidence ID should be visible in the next turn's prompt"


# ============================================================================
# 4. Multiple tools can be invoked across turns
# ============================================================================

def test_multiple_tools_across_turns():
    """Verify that multiple different tools can be invoked across separate turns."""
    incident_id, service, ev1_id = create_test_incident()
    diag_id_1 = f"evi-diag-hlth-{uuid.uuid4().hex[:8]}"
    diag_id_2 = f"evi-diag-prom-{uuid.uuid4().hex[:8]}"

    turn1 = {
        "thought": "Check health first.",
        "action": "execute_tool",
        "tool_call": {"tool_name": "check_service_health", "arguments": {"service_name": service, "endpoint": "/health/db"}},
        "revised_hypotheses": ["DB issue"],
        "final_investigation": None,
    }
    turn2 = {
        "thought": "Now query prometheus.",
        "action": "execute_tool",
        "tool_call": {"tool_name": "query_prometheus_metric", "arguments": {"query": "payment_failure_rate"}},
        "revised_hypotheses": ["Confirmed DB issue"],
        "final_investigation": None,
    }
    turn3 = {
        "thought": "Finalizing with all evidence.",
        "action": "finalize",
        "tool_call": None,
        "revised_hypotheses": [],
        "final_investigation": {
            "incident_id": incident_id,
            "suspected_root_cause": "Database connection pool exhaustion",
            "supporting_evidence_ids": [ev1_id, diag_id_1, diag_id_2],
            "supporting_evidence": [
                {"evidence_id": ev1_id, "observed_value": 0.28, "reasoning": "Initial"},
                {"evidence_id": diag_id_1, "observed_value": {"status_code": 503, "is_healthy": False, "latency_ms": 25.0}, "reasoning": "Health check"},
                {"evidence_id": diag_id_2, "observed_value": 0.28, "reasoning": "Prometheus check"},
            ],
            "alternative_hypotheses": [],
            "confidence": "HIGH",
            "confidence_justification": "Multiple corroborating sources",
            "missing_evidence": [],
            "recommended_next_action": "Check pg_stat_activity",
        },
    }

    mock_provider = MultiTurnMockLLMProvider([turn1, turn2, turn3])
    mock_health = make_mock_health_tool(diag_id_1)
    mock_prom = make_mock_prom_tool(diag_id_2)

    registry = DiagnosticToolRegistry()
    registry.register(mock_health)
    registry.register(mock_prom)

    agent = DiagnosticAgent(
        provider=mock_provider,
        tool_registry=registry,
        max_turns=5,
        persist_evidence=False,
    )
    result = agent.investigate(incident_id=incident_id, strict=True)

    assert result.status == "success"
    assert result.iterations_count == 3
    assert "check_service_health" in result.diagnostic_checks_performed
    assert "query_prometheus_metric" in result.diagnostic_checks_performed
    assert len(result.newly_gathered_evidence) == 2


# ============================================================================
# 5. Explicit finalization ends the graph
# ============================================================================

def test_explicit_finalization_ends_graph():
    """Verify that action='finalize' on the first turn correctly terminates the graph."""
    incident_id, service, ev1_id = create_test_incident()

    turn1 = {
        "thought": "Sufficient evidence to diagnose immediately.",
        "action": "finalize",
        "tool_call": None,
        "revised_hypotheses": [],
        "final_investigation": {
            "incident_id": incident_id,
            "suspected_root_cause": "Payment gateway timeout",
            "supporting_evidence_ids": [ev1_id],
            "supporting_evidence": [
                {"evidence_id": ev1_id, "observed_value": 0.28, "reasoning": "Direct evidence"},
            ],
            "alternative_hypotheses": [],
            "confidence": "HIGH",
            "confidence_justification": "Clear signal",
            "missing_evidence": [],
            "recommended_next_action": "Check gateway",
        },
    }

    mock_provider = MultiTurnMockLLMProvider([turn1])
    agent = DiagnosticAgent(
        provider=mock_provider,
        max_turns=4,
        persist_evidence=False,
    )
    result = agent.investigate(incident_id=incident_id, strict=True)

    assert result.status == "success"
    assert result.iterations_count == 1
    assert result.investigation_trace[0].action == "finalize"
    # Provider should only have been called once (for the finalize turn)
    assert mock_provider.call_count == 1


# ============================================================================
# 6. Turn limit prevents infinite tool requests
# ============================================================================

def test_turn_limit_prevents_infinite_tool_requests():
    """Verify the graph enforces max_turns even if model perpetually requests tools."""
    incident_id, service, ev1_id = create_test_incident()
    diag_id = f"evi-diag-prom-{uuid.uuid4().hex[:8]}"

    infinite_tool_turn = {
        "thought": "Need more data.",
        "action": "execute_tool",
        "tool_call": {"tool_name": "query_prometheus_metric", "arguments": {"query": "payment_failure_rate"}},
        "revised_hypotheses": ["Hypothesis A"],
        "final_investigation": None,
    }

    forced_synthesis = {
        "incident_id": incident_id,
        "suspected_root_cause": "Elevated failures (forced synthesis)",
        "supporting_evidence_ids": [ev1_id],
        "supporting_evidence": [
            {"evidence_id": ev1_id, "observed_value": 0.28, "reasoning": "Initial evidence"},
        ],
        "alternative_hypotheses": [],
        "confidence": "MEDIUM",
        "confidence_justification": "Max turns reached",
        "missing_evidence": ["Additional logs"],
        "recommended_next_action": "Manual inspection",
    }

    mock_provider = MultiTurnMockLLMProvider([
        infinite_tool_turn,
        infinite_tool_turn,
        forced_synthesis,  # This is the forced synthesis response
    ])

    mock_prom = make_mock_prom_tool(diag_id)
    registry = DiagnosticToolRegistry()
    registry.register(mock_prom)

    agent = DiagnosticAgent(
        provider=mock_provider,
        tool_registry=registry,
        max_turns=2,
        persist_evidence=False,
    )
    result = agent.investigate(incident_id=incident_id, strict=True)

    assert result.status == "success"
    assert result.investigation is not None
    assert result.investigation.confidence == ConfidenceLevel.MEDIUM
    # Should have at most 2 tool execution trace steps
    tool_steps = [s for s in result.investigation_trace if s.action == "execute_tool"]
    assert len(tool_steps) <= 2


# ============================================================================
# 7. Unknown and unsafe tools remain blocked
# ============================================================================

def test_unknown_tool_blocked_in_graph():
    """Verify unknown tools are blocked during graph execution."""
    incident_id, service, ev1_id = create_test_incident()

    turn1 = {
        "thought": "Let me run an unknown tool.",
        "action": "execute_tool",
        "tool_call": {"tool_name": "unknown_arbitrary_action", "arguments": {}},
        "revised_hypotheses": [],
        "final_investigation": None,
    }

    mock_provider = MultiTurnMockLLMProvider([turn1])

    # Register only the standard tools
    registry = DiagnosticToolRegistry()
    registry.register(QueryPrometheusTool(client=MagicMock()))

    agent = DiagnosticAgent(
        provider=mock_provider,
        tool_registry=registry,
        max_turns=3,
        persist_evidence=False,
    )

    with pytest.raises(DisallowedActionError) as exc_info:
        agent.investigate(incident_id=incident_id, strict=True)
    assert "not in the permitted diagnostic tool whitelist" in str(exc_info.value)


def test_shell_command_blocked_in_graph():
    """Verify shell/exec commands are blocked during graph execution."""
    incident_id, service, ev1_id = create_test_incident()

    turn1 = {
        "thought": "Let me run a shell command.",
        "action": "execute_tool",
        "tool_call": {"tool_name": "bash", "arguments": {"command": "rm -rf /"}},
        "revised_hypotheses": [],
        "final_investigation": None,
    }

    mock_provider = MultiTurnMockLLMProvider([turn1])
    registry = DiagnosticToolRegistry()
    registry.register(QueryPrometheusTool(client=MagicMock()))

    agent = DiagnosticAgent(
        provider=mock_provider,
        tool_registry=registry,
        max_turns=3,
        persist_evidence=False,
    )

    with pytest.raises(SecurityViolationError) as exc_info:
        agent.investigate(incident_id=incident_id, strict=True)
    assert "SECURITY VIOLATION" in str(exc_info.value)


def test_remediation_action_blocked_in_graph():
    """Verify remediation actions are blocked during graph execution."""
    incident_id, service, ev1_id = create_test_incident()

    turn1 = {
        "thought": "Let me restart the service.",
        "action": "execute_tool",
        "tool_call": {"tool_name": "restart_service", "arguments": {"service": service}},
        "revised_hypotheses": [],
        "final_investigation": None,
    }

    mock_provider = MultiTurnMockLLMProvider([turn1])
    registry = DiagnosticToolRegistry()
    registry.register(QueryPrometheusTool(client=MagicMock()))

    agent = DiagnosticAgent(
        provider=mock_provider,
        tool_registry=registry,
        max_turns=3,
        persist_evidence=False,
    )

    with pytest.raises(SecurityViolationError) as exc_info:
        agent.investigate(incident_id=incident_id, strict=True)
    assert "REMEDIATION VIOLATION" in str(exc_info.value)


# ============================================================================
# 8. Ground-truth isolation remains intact
# ============================================================================

def test_ground_truth_isolation_in_graph():
    """Verify ground-truth keys cause GroundTruthLeakageError when present in context."""
    incident_id, service, ev1_id = create_test_incident()

    contaminated_context = {
        "incident_id": incident_id,
        "service": service,
        "alert_name": "HighPaymentFailureRate",
        "severity": "critical",
        "description": "Test",
        "observed_evidence": [{"evidence_id": ev1_id, "value": 0.28}],
        "expected_root_cause": "SECRET ANSWER",  # Forbidden ground truth key
    }

    turn1 = {
        "thought": "Finalizing.",
        "action": "finalize",
        "tool_call": None,
        "revised_hypotheses": [],
        "final_investigation": {
            "incident_id": incident_id,
            "suspected_root_cause": "Any",
            "supporting_evidence_ids": [],
            "supporting_evidence": [],
            "alternative_hypotheses": [],
            "confidence": "LOW",
            "confidence_justification": "Test",
            "missing_evidence": [],
            "recommended_next_action": "Test",
        },
    }

    mock_provider = MultiTurnMockLLMProvider([turn1])
    agent = DiagnosticAgent(
        provider=mock_provider,
        max_turns=2,
        persist_evidence=False,
    )

    with pytest.raises(GroundTruthLeakageError):
        agent.investigate(incident_id=incident_id, strict=True, context=contaminated_context)


# ============================================================================
# 9. Evidence persisted exactly as expected
# ============================================================================

def test_evidence_persistence_through_graph():
    """Verify evidence is persisted to DB via _persist_observation_to_db during graph execution."""
    incident_id, service, ev1_id = create_test_incident()
    diag_id = f"evi-diag-hlth-{uuid.uuid4().hex[:8]}"

    turn1 = {
        "thought": "Check health.",
        "action": "execute_tool",
        "tool_call": {"tool_name": "check_service_health", "arguments": {"service_name": service, "endpoint": "/health/db"}},
        "revised_hypotheses": ["DB issue"],
        "final_investigation": None,
    }
    turn2 = {
        "thought": "Finalizing.",
        "action": "finalize",
        "tool_call": None,
        "revised_hypotheses": [],
        "final_investigation": {
            "incident_id": incident_id,
            "suspected_root_cause": "DB exhaustion",
            "supporting_evidence_ids": [ev1_id, diag_id],
            "supporting_evidence": [
                {"evidence_id": ev1_id, "observed_value": 0.28, "reasoning": "Initial"},
                {"evidence_id": diag_id, "observed_value": {"status_code": 503, "is_healthy": False, "latency_ms": 25.0}, "reasoning": "Health check"},
            ],
            "alternative_hypotheses": [],
            "confidence": "HIGH",
            "confidence_justification": "Corroborated",
            "missing_evidence": [],
            "recommended_next_action": "Check pg_stat_activity",
        },
    }

    mock_provider = MultiTurnMockLLMProvider([turn1, turn2])
    mock_health = make_mock_health_tool(diag_id)
    registry = DiagnosticToolRegistry()
    registry.register(mock_health)

    agent = DiagnosticAgent(
        provider=mock_provider,
        tool_registry=registry,
        max_turns=4,
        persist_evidence=True,
    )

    with patch.object(agent, "_persist_observation_to_db") as mock_persist:
        result = agent.investigate(incident_id=incident_id, strict=True)

    assert result.status == "success"
    mock_persist.assert_called_once()
    persist_call_args = mock_persist.call_args
    assert persist_call_args[0][0] == incident_id  # incident_id
    assert persist_call_args[0][1].evidence_id == diag_id  # observation

    # Verify evidence references remain valid
    assert diag_id in result.investigation.supporting_evidence_ids
    assert result.validation.is_valid is True
    assert result.validation.validated_evidence_count == 2


# ============================================================================
# 10. Provider failures and tool failures terminate or recover safely
# ============================================================================

def test_provider_failure_propagates_from_graph():
    """Verify that a provider error during investigation propagates cleanly."""
    from app.investigation.exceptions import ProviderResponseError

    incident_id, service, ev1_id = create_test_incident()

    class FailingProvider(LLMProvider):
        @property
        def provider_name(self):
            return "failing-provider"

        @property
        def model_name(self):
            return "fail-model"

        def generate_investigation(self, prompt, system_instruction, response_schema):
            raise ProviderResponseError("Simulated provider failure")

        def verify_model_availability(self):
            return True

    agent = DiagnosticAgent(
        provider=FailingProvider(),
        max_turns=2,
        persist_evidence=False,
    )

    with pytest.raises(ProviderResponseError) as exc_info:
        agent.investigate(incident_id=incident_id, strict=True)
    assert "Simulated provider failure" in str(exc_info.value)


def test_tool_execution_failure_propagates_from_graph():
    """Verify that a tool execution failure propagates as ToolExecutionError."""
    incident_id, service, ev1_id = create_test_incident()

    turn1 = {
        "thought": "Check health.",
        "action": "execute_tool",
        "tool_call": {"tool_name": "check_service_health", "arguments": {"service_name": service}},
        "revised_hypotheses": [],
        "final_investigation": None,
    }

    mock_provider = MultiTurnMockLLMProvider([turn1])

    failing_tool = MagicMock()
    failing_tool.is_read_only = True
    failing_tool.name = "check_service_health"
    failing_tool.description = "Health probe"
    failing_tool.parameters_schema = {}
    failing_tool.execute.side_effect = Exception("Connection refused to health endpoint")

    registry = DiagnosticToolRegistry()
    registry.register(failing_tool)

    agent = DiagnosticAgent(
        provider=mock_provider,
        tool_registry=registry,
        max_turns=3,
        persist_evidence=False,
    )

    with pytest.raises(ToolExecutionError) as exc_info:
        agent.investigate(incident_id=incident_id, strict=True)
    assert "Connection refused" in str(exc_info.value)


# ============================================================================
# 11. Existing single-shot and iterative behavior preserved
# ============================================================================

def test_single_shot_mode_unaffected_by_graph_changes():
    """Verify single-shot investigation still works unchanged via investigate_incident(iterative=False)."""
    incident_id, service, ev1_id = create_test_incident()

    payload = {
        "incident_id": incident_id,
        "suspected_root_cause": "External gateway timeout",
        "supporting_evidence_ids": [ev1_id],
        "supporting_evidence": [
            {"evidence_id": ev1_id, "observed_value": 0.28, "reasoning": "Direct evidence"},
        ],
        "alternative_hypotheses": [],
        "confidence": "HIGH",
        "confidence_justification": "Clear signal",
        "missing_evidence": [],
        "recommended_next_action": "Check gateway",
    }

    mock_provider = MultiTurnMockLLMProvider([payload])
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


def test_iterative_mode_through_service_uses_graph():
    """Verify investigate_incident(iterative=True) dispatches through DiagnosticAgent with LangGraph."""
    incident_id, service, ev1_id = create_test_incident()
    diag_id = f"evi-diag-hlth-{uuid.uuid4().hex[:8]}"

    turn1 = {
        "thought": "Checking health.",
        "action": "execute_tool",
        "tool_call": {"tool_name": "check_service_health", "arguments": {"service_name": service, "endpoint": "/health/db"}},
        "revised_hypotheses": ["DB issue"],
        "final_investigation": None,
    }
    turn2 = {
        "thought": "Finalizing.",
        "action": "finalize",
        "tool_call": None,
        "revised_hypotheses": [],
        "final_investigation": {
            "incident_id": incident_id,
            "suspected_root_cause": "DB pool exhaustion",
            "supporting_evidence_ids": [ev1_id, diag_id],
            "supporting_evidence": [
                {"evidence_id": ev1_id, "observed_value": 0.28, "reasoning": "Initial"},
                {"evidence_id": diag_id, "observed_value": {"status_code": 503, "is_healthy": False, "latency_ms": 25.0}, "reasoning": "Health check"},
            ],
            "alternative_hypotheses": [],
            "confidence": "HIGH",
            "confidence_justification": "Corroborated",
            "missing_evidence": [],
            "recommended_next_action": "Check pg_stat_activity",
        },
    }

    mock_provider = MultiTurnMockLLMProvider([turn1, turn2])
    mock_health = make_mock_health_tool(diag_id)
    registry = DiagnosticToolRegistry()
    registry.register(mock_health)

    result = investigate_incident(
        incident_id=incident_id,
        provider=mock_provider,
        strict=True,
        iterative=True,
        max_turns=4,
        tool_registry=registry,
    )

    assert result.status == "success"
    assert result.investigation_mode == "iterative"
    assert result.iterations_count == 2
    assert "check_service_health" in result.diagnostic_checks_performed


# ============================================================================
# 12. Direct final output from provider handled correctly
# ============================================================================

def test_direct_final_output_from_provider():
    """Verify the graph handles providers that return StructuredInvestigationOutput directly."""
    incident_id, service, ev1_id = create_test_incident()

    direct_output = {
        "incident_id": incident_id,
        "suspected_root_cause": "Direct diagnosis from model",
        "supporting_evidence_ids": [ev1_id],
        "supporting_evidence": [
            {"evidence_id": ev1_id, "observed_value": 0.28, "reasoning": "Direct evidence"},
        ],
        "alternative_hypotheses": ["Alt hypothesis"],
        "confidence": "HIGH",
        "confidence_justification": "Clear signal",
        "missing_evidence": [],
        "recommended_next_action": "Verify gateway",
    }

    mock_provider = MultiTurnMockLLMProvider([direct_output])
    agent = DiagnosticAgent(
        provider=mock_provider,
        max_turns=4,
        persist_evidence=False,
    )
    result = agent.investigate(incident_id=incident_id, strict=True)

    assert result.status == "success"
    assert result.investigation.suspected_root_cause == "Direct diagnosis from model"
    assert result.iterations_count == 1


# ============================================================================
# 13. Invalid action raises DisallowedActionError
# ============================================================================

def test_invalid_action_raises_error_in_graph():
    """Verify invalid action values in decision raise DisallowedActionError."""
    incident_id, service, ev1_id = create_test_incident()

    turn1 = {
        "thought": "Doing something weird.",
        "action": "invalid_action_xyz",
        "tool_call": None,
        "revised_hypotheses": [],
        "final_investigation": None,
    }

    mock_provider = MultiTurnMockLLMProvider([turn1])
    agent = DiagnosticAgent(
        provider=mock_provider,
        max_turns=3,
        persist_evidence=False,
    )

    with pytest.raises(DisallowedActionError) as exc_info:
        agent.investigate(incident_id=incident_id, strict=True)
    assert "Invalid action" in str(exc_info.value)


# ============================================================================
# 14. Non-strict mode records blocked steps and continues
# ============================================================================

def test_non_strict_blocked_tool_continues_in_graph():
    """Verify that in non-strict mode, blocked tools are recorded and investigation continues."""
    incident_id, service, ev1_id = create_test_incident()

    turn1 = {
        "thought": "Try unknown tool.",
        "action": "execute_tool",
        "tool_call": {"tool_name": "unknown_tool_xyz", "arguments": {}},
        "revised_hypotheses": [],
        "final_investigation": None,
    }
    turn2 = {
        "thought": "Finalizing after blocked attempt.",
        "action": "finalize",
        "tool_call": None,
        "revised_hypotheses": [],
        "final_investigation": {
            "incident_id": incident_id,
            "suspected_root_cause": "Fallback diagnosis",
            "supporting_evidence_ids": [ev1_id],
            "supporting_evidence": [
                {"evidence_id": ev1_id, "observed_value": 0.28, "reasoning": "Initial"},
            ],
            "alternative_hypotheses": [],
            "confidence": "MEDIUM",
            "confidence_justification": "Limited evidence after blocked tool",
            "missing_evidence": ["Additional diagnostics"],
            "recommended_next_action": "Manual inspection",
        },
    }

    mock_provider = MultiTurnMockLLMProvider([turn1, turn2])

    # Registry with a real tool but the agent requests an unknown one
    mock_prom = MagicMock()
    mock_prom.query_sync.return_value = PrometheusQueryResult(
        query="test", success=True, status=PrometheusStatus.SUCCESS, status_code=200, latency_ms=5.0, results=[],
    )
    registry = DiagnosticToolRegistry()
    registry.register(QueryPrometheusTool(client=mock_prom))

    agent = DiagnosticAgent(
        provider=mock_provider,
        tool_registry=registry,
        max_turns=4,
        persist_evidence=False,
    )
    result = agent.investigate(incident_id=incident_id, strict=False)

    assert result.status == "success"
    # Should have a blocked step and a finalize step
    blocked_steps = [s for s in result.investigation_trace if s.action == "blocked"]
    assert len(blocked_steps) == 1
    finalize_steps = [s for s in result.investigation_trace if s.action == "finalize"]
    assert len(finalize_steps) == 1
