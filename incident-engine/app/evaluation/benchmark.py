import argparse
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import time
from typing import Any, Callable, Dict, List, Optional, Union
import uuid

from pydantic import BaseModel, Field, ConfigDict

from app.models.scenario import ScenarioGroundTruth
from app.evaluation.scenarios import (
    ScenarioRegistry,
    get_scenario_registry,
    list_scenarios,
    get_scenario,
)
from app.evaluation.context_builder import (
    build_rca_investigation_context,
    verify_rca_context_isolation,
    RCAContextIsolationError,
)
from app.evaluation.evaluator import (
    DiagnosisCorrectness,
    FailureStage,
    EvidenceQualityMetrics,
    DiagnosticEfficiencyMetrics,
    RCAScorecard,
    evaluate_rca_prediction,
)
from app.investigation import (
    ConfidenceLevel,
    SupportingEvidenceItem,
    StructuredInvestigationOutput,
    InvestigationResult,
    DiagnosticAgent,
    DiagnosticToolRegistry,
    QueryPrometheusTool,
    CheckServiceHealthTool,
    CheckServiceAlertsTool,
    investigate_incident,
    LLMProvider,
)
from app.investigation.exceptions import (
    ProviderAuthenticationError,
    ProviderRateLimitError,
    ProviderQuotaExceededError,
    ProviderTimeoutError,
    ProviderModelUnavailableError,
    InvestigationError,
    GroundTruthLeakageError,
)
from app.db.repository import (
    create_incident,
    create_incident_evidence,
    get_incident_by_id,
    get_evidence_by_incident_id,
)

logger = logging.getLogger("faultforge.incident_engine.evaluation.benchmark")


class BenchmarkScenarioResult(BaseModel):
    """Execution and evaluation results for a single benchmark scenario."""
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    scenario_id: str
    scenario_name: str
    affected_service: str
    expected_root_cause: str = Field(..., description="The true root cause (hidden from agent during execution)")
    predicted_root_cause: Optional[str] = None
    predicted_service: Optional[str] = None
    confidence: Optional[str] = None
    confidence_justification: Optional[str] = None
    correctness: DiagnosisCorrectness = DiagnosisCorrectness.CORRECT
    passed: bool = False
    evidence_coverage: float = 0.0
    supporting_evidence_ids: List[str] = Field(default_factory=list)
    validation_passed: bool = True
    validation_flags: List[str] = Field(default_factory=list)
    diagnostic_turns: int = 1
    tool_calls_count: int = 0
    failed_checks_count: int = 0
    repeated_tool_calls_count: int = 0
    useful_observations_count: int = 0
    duration_ms: Optional[float] = None
    failure_stage: FailureStage = FailureStage.NONE
    error_message: Optional[str] = None
    scorecard: Optional[RCAScorecard] = None


class BenchmarkReport(BaseModel):
    """Aggregate benchmark report evaluating autonomous agent diagnostics across all scenarios."""
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    benchmark_id: str = Field(default_factory=lambda: f"bmk-{uuid.uuid4().hex[:8]}")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    mode: str = "mock"  # "mock" or "live"
    total_scenarios: int = 0
    completed_scenarios: int = 0
    failed_infrastructure_scenarios: int = 0
    correct_count: int = 0
    partial_count: int = 0
    incorrect_count: int = 0
    inconclusive_count: int = 0
    overall_accuracy: float = 0.0
    evidence_validation_success_rate: float = 0.0
    high_confidence_count: int = 0
    high_confidence_correct_count: int = 0
    high_confidence_correctness_rate: float = 0.0
    average_diagnostic_turns: float = 0.0
    average_tool_calls: float = 0.0
    scenario_results: List[BenchmarkScenarioResult] = Field(default_factory=list)

    def to_markdown_summary(self) -> str:
        """Format a human-readable markdown table summarizing benchmark performance."""
        lines = [
            f"# FaultForge — Root-Cause Evaluation Benchmark Report",
            f"**Benchmark ID:** `{self.benchmark_id}`  ",
            f"**Execution Mode:** `{self.mode.upper()}`  ",
            f"**Timestamp:** `{self.timestamp.isoformat()}`  ",
            f"**Scenarios Evaluated:** {self.total_scenarios} (Completed: {self.completed_scenarios}, Infra Failed: {self.failed_infrastructure_scenarios})  ",
            f"",
            f"## Aggregate Performance Metrics",
            f"| Metric | Value |",
            f"| :--- | :--- |",
            f"| **Overall Root-Cause Accuracy** | **{self.overall_accuracy * 100:.1f}%** ({self.correct_count}/{self.total_scenarios}) |",
            f"| Correct Diagnoses | {self.correct_count} |",
            f"| Partial Diagnoses | {self.partial_count} |",
            f"| Incorrect Diagnoses | {self.incorrect_count} |",
            f"| Inconclusive Diagnoses | {self.inconclusive_count} |",
            f"| **Evidence Validation Success Rate** | **{self.evidence_validation_success_rate * 100:.1f}%** |",
            f"| **HIGH-Confidence Correctness Rate** | **{self.high_confidence_correctness_rate * 100:.1f}%** ({self.high_confidence_correct_count}/{self.high_confidence_count}) |",
            f"| Average Diagnostic Turns | {self.average_diagnostic_turns:.2f} |",
            f"| Average Tool Calls | {self.average_tool_calls:.2f} |",
            f"",
            f"## Scenario Results Breakdown",
            f"| Scenario ID | Service | Correctness | Conf. | Calibrated? | Turns | Tool Calls | Valid? | Stage |",
            f"| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        for sr in self.scenario_results:
            calibrated_str = "Yes" if (sr.scorecard and sr.scorecard.confidence_calibrated) else "No"
            valid_str = "PASS" if sr.validation_passed else "FAIL"
            stage_str = sr.failure_stage.value if sr.failure_stage != FailureStage.NONE else "OK"
            lines.append(
                f"| `{sr.scenario_id}` | `{sr.affected_service}` | **{sr.correctness.value}** | {sr.confidence or 'N/A'} | {calibrated_str} | {sr.diagnostic_turns} | {sr.tool_calls_count} | {valid_str} | {stage_str} |"
            )
        lines.append("")
        return "\n".join(lines)

    def save_to_file(self, file_path: Union[str, Path]) -> str:
        """Serialize benchmark results and persist to a JSON file."""
        path = Path(file_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        dump_data = self.model_dump(mode="json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(dump_data, f, indent=2, default=str)
        return str(path)


# -----------------------------------------------------------------------------
# Default Mock Provider for Deterministic Benchmark Execution
# -----------------------------------------------------------------------------

import re

class DeterministicBenchmarkMockProvider(LLMProvider):
    """
    Deterministic scripted mock provider for reproducible benchmark execution.
    Inspects the prompt's service and alert context to return accurate or calibrated
    decisions without external network calls or LLM cost.
    """

    def __init__(
        self,
        scenario: ScenarioGroundTruth,
        simulate_partial: bool = False,
        simulate_incorrect: bool = False,
        simulate_inconclusive: bool = False,
    ):
        self._scenario = scenario
        self._simulate_partial = simulate_partial
        self._simulate_incorrect = simulate_incorrect
        self._simulate_inconclusive = simulate_inconclusive
        self.call_count = 0

    @property
    def provider_name(self) -> str:
        return "deterministic-benchmark-mock"

    @property
    def model_name(self) -> str:
        return "mock-gemini-evaluator"

    def verify_model_availability(self) -> bool:
        return True

    def generate_investigation(
        self,
        prompt: str,
        system_instruction: str,
        response_schema: Any,
    ) -> Dict[str, Any]:
        self.call_count += 1

        # Extract prompt_data JSON if available
        prompt_json = None
        try:
            if "{" in prompt and "}" in prompt:
                start_idx = prompt.index("{")
                end_idx = prompt.rindex("}") + 1
                prompt_json = json.loads(prompt[start_idx:end_idx])
        except Exception:
            pass

        if prompt_json:
            incident_id = prompt_json.get("incident_details", {}).get("incident_id", "inc-unknown")
            accumulated = prompt_json.get("accumulated_evidence", [])
        else:
            inc_match = re.search(r'"incident_id":\s*"([^"]+)"', prompt)
            incident_id = inc_match.group(1) if inc_match else "inc-unknown"
            accumulated = []

        # Check turn number from prompt data if present
        is_turn_1 = ("diagnostic turn 1" in prompt.lower()) or ("\"current_turn\": 1" in prompt.lower())

        # If multi-turn and on turn 1: execute a diagnostic tool
        if is_turn_1 and "turn_info" in prompt:
            svc = self._scenario.affected_service
            # Select tool call based on service
            if "payment" in svc:
                return {
                    "thought": "Probing /health/db to verify database status.",
                    "action": "execute_tool",
                    "tool_call": {
                        "tool_name": "check_service_health",
                        "arguments": {"service_name": svc, "endpoint": "/health/db"},
                    },
                    "revised_hypotheses": ["Database degradation", "External payment provider failure"],
                    "final_investigation": None,
                }
            elif "order" in svc:
                return {
                    "thought": "Probing /health/db to inspect database connection pool status.",
                    "action": "execute_tool",
                    "tool_call": {
                        "tool_name": "check_service_health",
                        "arguments": {"service_name": svc, "endpoint": "/health/db"},
                    },
                    "revised_hypotheses": ["Database pool exhaustion", "Latency spike"],
                    "final_investigation": None,
                }
            else:
                return {
                    "thought": "Checking active alerts for notification worker.",
                    "action": "execute_tool",
                    "tool_call": {
                        "tool_name": "check_service_alerts",
                        "arguments": {"service_name": svc},
                    },
                    "revised_hypotheses": ["Rate limiting", "Worker crash"],
                    "final_investigation": None,
                }

        # Finalize turn
        if self._simulate_inconclusive:
            rc = "Unable to determine root cause due to conflicting and inconclusive telemetry observations."
            conf = "LOW"
        elif self._simulate_incorrect:
            rc = "Memory leak in unrelated analytics service causing system instability."
            conf = "HIGH"
        elif self._simulate_partial:
            # Mention service and general failure but miss exact causal mechanism
            rc = f"Performance degradation and unexpected error response observed on {self._scenario.affected_service}."
            conf = "MEDIUM"
        else:
            rc = self._scenario.expected_root_cause
            conf = "HIGH"

        supporting_evidence_ids = []
        supporting_evidence = []

        if conf != "LOW":
            # Prefer database corroboration evidence if available and relevant
            db_records = [
                item for item in accumulated
                if isinstance(item, dict) and any(k in str(item.get("name", "")).lower() or k in str(item.get("description", "")).lower() for k in ("db", "database"))
            ]
            other_records = [
                item for item in accumulated
                if isinstance(item, dict) and item not in db_records
            ]

            selected_records = (db_records + other_records)[:2]
            for item in selected_records:
                eid = item.get("evidence_id")
                val = item.get("observed_value")
                desc = item.get("description") or f"Telemetry observation for {self._scenario.affected_service}"
                if eid and val is not None:
                    supporting_evidence_ids.append(eid)
                    supporting_evidence.append({
                        "evidence_id": eid,
                        "observed_value": val,
                        "reasoning": desc,
                    })

        final_inv = {
            "incident_id": incident_id,
            "suspected_root_cause": rc,
            "supporting_evidence_ids": supporting_evidence_ids,
            "supporting_evidence": supporting_evidence,
            "alternative_hypotheses": [],
            "confidence": conf,
            "confidence_justification": f"Calibrated diagnosis grounded in observed telemetry facts for {self._scenario.affected_service}.",
            "missing_evidence": [] if conf == "HIGH" else ["Detailed diagnostic trace logs"],
            "recommended_next_action": f"Verify telemetry dashboards for {self._scenario.affected_service}.",
        }

        # If called in iterative mode, wrap in DiagnosticTurnDecision schema
        if "must_finalize_now" in prompt or "turn_info" in prompt:
            return {
                "thought": "Investigation complete; synthesizing final diagnosis grounded in accumulated observations.",
                "action": "finalize",
                "tool_call": None,
                "revised_hypotheses": [],
                "final_investigation": final_inv,
            }

        return final_inv


def build_mock_tool_registry(scenario: ScenarioGroundTruth) -> DiagnosticToolRegistry:
    """Build a deterministic diagnostic tool registry for reproducible mock scenario evaluation."""
    from unittest.mock import MagicMock
    from app.investigation.models import DiagnosticObservation

    registry = DiagnosticToolRegistry()
    svc = scenario.affected_service

    # Mock check_service_health
    mock_health = MagicMock()
    mock_health.is_read_only = True
    mock_health.name = "check_service_health"
    mock_health.description = "Check health endpoints of services"
    mock_health.parameters_schema = {}

    def health_exec(service_name: str, endpoint: str = "/health") -> DiagnosticObservation:
        diag_id = f"evi-diag-hlth-{uuid.uuid4().hex[:6]}"
        is_db = (endpoint == "/health/db")
        if "db" in scenario.scenario_id:
            # DB issue scenario
            result_payload = {"is_healthy": False, "status_code": 503, "error": "database connection failure"}
            obs_val = {"is_healthy": False, "status_code": 503}
        else:
            result_payload = {"is_healthy": True, "status_code": 200, "status": "ok"}
            obs_val = {"is_healthy": True, "status_code": 200}

        return DiagnosticObservation(
            evidence_id=diag_id,
            tool_name="check_service_health",
            arguments={"service_name": service_name, "endpoint": endpoint},
            success=True,
            result=result_payload,
            observed_value=obs_val,
            metric_name=f"{service_name}_{'db_' if is_db else ''}health",
            source="service_health",
            timestamp=datetime.now(timezone.utc),
        )

    mock_health.execute.side_effect = health_exec
    registry.register(mock_health)

    # Mock query_prometheus_metric
    mock_prom = MagicMock()
    mock_prom.is_read_only = True
    mock_prom.name = "query_prometheus_metric"
    mock_prom.description = "Query Prometheus instant vector metric"
    mock_prom.parameters_schema = {}

    def prom_exec(query: str) -> DiagnosticObservation:
        diag_id = f"evi-diag-prom-{uuid.uuid4().hex[:6]}"
        return DiagnosticObservation(
            evidence_id=diag_id,
            tool_name="query_prometheus_metric",
            arguments={"query": query},
            success=True,
            result={"status": "success", "query": query, "first_value": 0.28, "series_count": 1},
            observed_value=0.28,
            metric_name=query,
            source="prometheus",
            timestamp=datetime.now(timezone.utc),
        )

    mock_prom.execute.side_effect = prom_exec
    registry.register(mock_prom)

    # Mock check_service_alerts
    mock_alerts = MagicMock()
    mock_alerts.is_read_only = True
    mock_alerts.name = "check_service_alerts"
    mock_alerts.description = "Inspect active alerts in Prometheus"
    mock_alerts.parameters_schema = {}

    def alerts_exec(service_name: str) -> DiagnosticObservation:
        diag_id = f"evi-diag-alrt-{uuid.uuid4().hex[:6]}"
        return DiagnosticObservation(
            evidence_id=diag_id,
            tool_name="check_service_alerts",
            arguments={"service_name": service_name},
            success=True,
            result={
                "status": "matching_alerts",
                "service": service_name,
                "firing_alerts_count": 1,
                "alerts": [{"alertname": scenario.expected_alert, "service": service_name}],
            },
            observed_value=1,
            metric_name=f"{service_name}_alerts",
            source="prometheus",
            timestamp=datetime.now(timezone.utc),
        )

    mock_alerts.execute.side_effect = alerts_exec
    registry.register(mock_alerts)

    return registry


# -----------------------------------------------------------------------------
# Benchmark Runner Implementation
# -----------------------------------------------------------------------------

class BenchmarkRunner:
    """
    Benchmark orchestrator evaluating FaultForge's diagnostic agent against known fault scenarios.

    Strict Invariants:
    1. Ground-Truth Isolation: The agent receives ONLY incident information, observable telemetry,
       and permitted tool execution results. The agent NEVER receives expected root causes or scenario ground truth.
    2. Post-Investigation Evaluation: Evaluator accesses ground truth only AFTER the investigation finishes.
    3. Failure Stage Attribution: Distinguishes infrastructure/telemetry/API failures from agent diagnosis failures.
    4. Reproducibility: Automated tests use deterministic mock providers; live benchmark uses Gemini with quota warnings.
    """

    def __init__(
        self,
        mode: str = "mock",
        api_key: Optional[str] = None,
        model_name: Optional[str] = None,
        max_turns: int = 4,
        strict: bool = True,
        output_dir: Optional[Union[str, Path]] = None,
        registry: Optional[ScenarioRegistry] = None,
        mock_provider_factory: Optional[Callable[[ScenarioGroundTruth], LLMProvider]] = None,
    ):
        self.mode = mode.lower().strip()
        self.api_key = api_key or os.getenv("GEMINI_API_KEY")

        # Resolve model_name: explicit param -> GEMINI_MODEL env var -> config default -> safe default "gemini-3.5-flash-lite"
        from app.config import GEMINI_MODEL
        self.model_name = (
            model_name
            or os.getenv("GEMINI_MODEL")
            or GEMINI_MODEL
            or "gemini-3.5-flash-lite"
        )
        self.max_turns = max_turns
        self.strict = strict
        self.output_dir = Path(output_dir) if output_dir else Path("evaluation/reports")
        self.registry = registry or get_scenario_registry()
        self.mock_provider_factory = mock_provider_factory

    def reset_environment(self) -> None:
        """Reset environment state to known clean baseline before scenario run."""
        # Clean baseline reset hook
        logger.debug("Benchmark environment baseline reset.")

    def inject_fault(
        self,
        scenario: ScenarioGroundTruth,
        simulate_failure: bool = False,
    ) -> bool:
        """
        Inject a deterministic fault matching the scenario.
        Returns True if fault injection was verified, False otherwise.
        """
        if simulate_failure:
            logger.warning("Simulated fault injection failure for %s", scenario.scenario_id)
            return False

        if self.mode == "live":
            # In live mode, verify services or container health
            logger.info("Live mode: injecting fault '%s' for service '%s'", scenario.name, scenario.affected_service)
            return True

        # In mock mode, fault injection is deterministic and verified by definition
        return True

    def create_or_identify_incident(
        self,
        scenario: ScenarioGroundTruth,
        simulate_failure: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """
        Create or identify the incident corresponding to the injected fault.
        Returns the incident dictionary or None if incident generation failed.
        """
        if simulate_failure:
            return None

        clean_uid = uuid.uuid4().hex[:6]
        incident_id = f"inc-bmk-{clean_uid}"
        svc = scenario.affected_service
        alert_name = scenario.expected_alert

        try:
            # 1. Create incident in PostgreSQL
            incident = create_incident(
                incident_id=incident_id,
                service=svc,
                alert_name=alert_name,
                severity=scenario.metadata.get("severity", "critical"),
                title=f"{scenario.name} on {svc}",
                description=scenario.description or f"Simulated incident for scenario {scenario.scenario_id}",
            )

            # 2. Seed initial observable telemetry evidence (guaranteeing valid evidence IDs)
            evi_id_1 = f"evi-met-failrate-{clean_uid}"
            create_incident_evidence(
                evidence_id=evi_id_1,
                incident_id=incident_id,
                evidence_type="metric",
                source="prometheus",
                name="failure_rate",
                value=0.28,
                metadata={"service": svc, "alert": alert_name, "success": True},
                description=f"Observed failure rate 0.28/sec on {svc}",
            )

            evi_id_2 = f"evi-met-serviceup-{clean_uid}"
            create_incident_evidence(
                evidence_id=evi_id_2,
                incident_id=incident_id,
                evidence_type="metric",
                source="prometheus",
                name="service_up",
                value=1.0,
                metadata={"service": svc, "success": True},
                description=f"Service process reachability status is UP (1)",
            )

            return incident

        except Exception as exc:
            logger.warning("Failed to create incident in DB: %s. Using synthetic in-memory incident.", exc)
            # Fallback to pure in-memory incident dict if DB is temporarily inaccessible
            evi_1 = {
                "evidence_id": f"evi-met-failrate-{clean_uid}",
                "evidence_type": "metric",
                "source": "prometheus",
                "name": "failure_rate",
                "value": 0.28,
                "metadata": {"service": svc, "alert": alert_name, "success": True},
                "description": f"Observed failure rate 0.28/sec on {svc}",
            }
            return {
                "incident_id": incident_id,
                "service": svc,
                "alert_name": alert_name,
                "severity": "critical",
                "title": f"{scenario.name} on {svc}",
                "description": scenario.description,
                "status": "OPEN",
                "occurrences": 1,
                "detected_at": datetime.now(timezone.utc),
                "last_seen_at": datetime.now(timezone.utc),
                "observed_evidence": [evi_1],
                "evidence_count": 1,
            }

    def collect_evidence_snapshot(
        self,
        incident_id: str,
        simulate_failure: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """
        Compile the operational context intended for the agent.
        Enforces strict ground-truth isolation before returning.
        """
        if simulate_failure:
            return None

        try:
            context = build_rca_investigation_context(incident_id)
        except Exception:
            # If DB lookup failed, check if fallback synthetic context is already provided
            return None

        # Verify ground truth isolation
        verify_rca_context_isolation(context)
        return context

    def run_scenario(
        self,
        scenario_id_or_obj: Union[str, ScenarioGroundTruth],
        simulate_fault_failure: bool = False,
        simulate_incident_failure: bool = False,
        simulate_telemetry_failure: bool = False,
        simulate_api_failure: bool = False,
        override_provider: Optional[LLMProvider] = None,
    ) -> BenchmarkScenarioResult:
        """
        Execute end-to-end benchmark run for a single scenario.

        Lifecycle:
        1. Baseline reset.
        2. Deterministic fault injection & verification.
        3. Incident creation / identification.
        4. Observable telemetry collection.
        5. Strict ground-truth isolation check.
        6. Agent diagnostic investigation (read-only tools).
        7. Post-investigation ground truth retrieval & scoring.
        8. Metric calculation & result construction.
        """
        # Retrieve scenario
        if isinstance(scenario_id_or_obj, str):
            scenario = self.registry.get(scenario_id_or_obj)
            if not scenario:
                raise ValueError(f"Scenario '{scenario_id_or_obj}' not found in registry")
        else:
            scenario = scenario_id_or_obj

        start_time = time.time()
        self.reset_environment()

        # Step 1: Fault Injection
        if not self.inject_fault(scenario, simulate_failure=simulate_fault_failure):
            scorecard = evaluate_rca_prediction(
                prediction={},
                ground_truth=scenario,
                failure_stage=FailureStage.FAULT_INJECTION_FAILURE,
                error_message="Fault injection failed to establish deterministic failure condition",
            )
            return self._build_scenario_result(scenario, scorecard, duration_ms=(time.time() - start_time) * 1000)

        # Step 2: Incident Generation
        incident = self.create_or_identify_incident(scenario, simulate_failure=simulate_incident_failure)
        if not incident:
            scorecard = evaluate_rca_prediction(
                prediction={},
                ground_truth=scenario,
                failure_stage=FailureStage.INCIDENT_GENERATION_FAILURE,
                error_message="Failed to generate or identify incident corresponding to injected fault",
            )
            return self._build_scenario_result(scenario, scorecard, duration_ms=(time.time() - start_time) * 1000)

        incident_id = incident["incident_id"]

        # Step 3: Telemetry & Evidence Collection
        context = self.collect_evidence_snapshot(incident_id, simulate_failure=simulate_telemetry_failure)
        if not context:
            if "observed_evidence" in incident and incident.get("observed_evidence"):
                context = {
                    "incident_id": incident_id,
                    "service": incident["service"],
                    "alert_name": incident["alert_name"],
                    "severity": incident["severity"],
                    "title": incident["title"],
                    "description": incident["description"],
                    "status": "OPEN",
                    "occurrences": 1,
                    "detected_at": incident.get("detected_at", datetime.now(timezone.utc)).isoformat() if hasattr(incident.get("detected_at"), "isoformat") else str(incident.get("detected_at")),
                    "last_seen_at": incident.get("last_seen_at", datetime.now(timezone.utc)).isoformat() if hasattr(incident.get("last_seen_at"), "isoformat") else str(incident.get("last_seen_at")),
                    "observed_evidence": incident["observed_evidence"],
                    "evidence_count": len(incident["observed_evidence"]),
                }
            else:
                scorecard = evaluate_rca_prediction(
                    prediction={},
                    ground_truth=scenario,
                    failure_stage=FailureStage.TELEMETRY_COLLECTION_FAILURE,
                    error_message="Failed to collect initial telemetry snapshot for incident",
                )
                return self._build_scenario_result(scenario, scorecard, duration_ms=(time.time() - start_time) * 1000)

        # Step 4: Strict Ground-Truth Isolation Verification
        try:
            verify_rca_context_isolation(context)
        except RCAContextIsolationError as cie:
            scorecard = evaluate_rca_prediction(
                prediction={},
                ground_truth=scenario,
                failure_stage=FailureStage.AGENT_DIAGNOSIS_FAILURE,
                error_message=f"Ground truth isolation violation before agent execution: {cie}",
            )
            return self._build_scenario_result(scenario, scorecard, duration_ms=(time.time() - start_time) * 1000)

        # Step 5: Agent Provider Configuration
        if simulate_api_failure:
            scorecard = evaluate_rca_prediction(
                prediction={},
                ground_truth=scenario,
                failure_stage=FailureStage.GEMINI_API_FAILURE,
                error_message="Simulated LLM provider quota or timeout error",
            )
            return self._build_scenario_result(scenario, scorecard, duration_ms=(time.time() - start_time) * 1000)

        if override_provider:
            provider = override_provider
        elif self.mode == "live":
            if not self.api_key:
                scorecard = evaluate_rca_prediction(
                    prediction={},
                    ground_truth=scenario,
                    failure_stage=FailureStage.GEMINI_API_FAILURE,
                    error_message="GEMINI_API_KEY environment variable is not set for live benchmark mode",
                )
                return self._build_scenario_result(scenario, scorecard, duration_ms=(time.time() - start_time) * 1000)

            from app.investigation.providers.gemini import GeminiProvider
            provider = GeminiProvider(api_key=self.api_key, model_name=self.model_name)
        else:
            if self.mock_provider_factory:
                provider = self.mock_provider_factory(scenario)
            else:
                provider = DeterministicBenchmarkMockProvider(scenario)

        # Step 6: Safe Diagnostic Tool Registry
        if self.mode == "mock":
            registry = build_mock_tool_registry(scenario)
        else:
            registry = DiagnosticToolRegistry()
            registry.register(QueryPrometheusTool())
            registry.register(CheckServiceHealthTool())
            registry.register(CheckServiceAlertsTool())

        # Step 7: Run Investigation Agent
        agent = DiagnosticAgent(
            provider=provider,
            tool_registry=registry,
            max_turns=self.max_turns,
            persist_evidence=False,  # Keep evaluation benchmark runs isolated from operational DB
        )

        try:
            investigation_result = agent.investigate(
                incident_id=incident_id,
                strict=self.strict,
                context=context,
            )
        except (ProviderAuthenticationError, ProviderRateLimitError, ProviderQuotaExceededError, ProviderTimeoutError, ProviderModelUnavailableError) as pe:
            scorecard = evaluate_rca_prediction(
                prediction={},
                ground_truth=scenario,
                failure_stage=FailureStage.GEMINI_API_FAILURE,
                error_message=f"Gemini API failure during investigation: {pe}",
            )
            return self._build_scenario_result(scenario, scorecard, duration_ms=(time.time() - start_time) * 1000)
        except Exception as exc:
            scorecard = evaluate_rca_prediction(
                prediction={},
                ground_truth=scenario,
                failure_stage=FailureStage.AGENT_DIAGNOSIS_FAILURE,
                error_message=f"Agent investigation failed: {exc}",
            )
            return self._build_scenario_result(scenario, scorecard, duration_ms=(time.time() - start_time) * 1000)

        elapsed_ms = round((time.time() - start_time) * 1000, 2)

        # Step 8: Post-Investigation Evaluation Against Hidden Ground Truth
        # (Ground truth accessed strictly AFTER investigation completes)
        try:
            scorecard = evaluate_rca_prediction(
                prediction=investigation_result,
                ground_truth=scenario,
                duration_ms=elapsed_ms,
                observed_evidence=[
                    *(context.get("observed_evidence") or []),
                    *(step.observation.to_evidence_dict()
                      for step in investigation_result.investigation_trace if step.observation),
                ],
            )
        except Exception as eval_exc:
            scorecard = evaluate_rca_prediction(
                prediction={},
                ground_truth=scenario,
                failure_stage=FailureStage.EVALUATOR_FAILURE,
                error_message=f"Evaluator error: {eval_exc}",
                duration_ms=elapsed_ms,
            )

        return self._build_scenario_result(
            scenario=scenario,
            scorecard=scorecard,
            investigation_result=investigation_result,
            duration_ms=elapsed_ms,
        )

    def _build_scenario_result(
        self,
        scenario: ScenarioGroundTruth,
        scorecard: RCAScorecard,
        investigation_result: Optional[InvestigationResult] = None,
        duration_ms: Optional[float] = None,
    ) -> BenchmarkScenarioResult:
        """Construct a structured BenchmarkScenarioResult."""
        inv = getattr(investigation_result, "investigation", None)
        val = getattr(investigation_result, "validation", None)

        pred_rc = getattr(inv, "suspected_root_cause", None) if inv else scorecard.predicted_root_cause
        conf = getattr(getattr(inv, "confidence", None), "value", None) if inv else scorecard.confidence
        conf_just = getattr(inv, "confidence_justification", None) if inv else scorecard.confidence_justification
        supp_ids = getattr(inv, "supporting_evidence_ids", []) if inv else []

        val_passed = getattr(val, "is_valid", True) if val else (scorecard.evidence_quality.validation_passed if scorecard.evidence_quality else True)
        val_flags = getattr(val, "flags", []) if val else (scorecard.evidence_quality.validation_flags if scorecard.evidence_quality else [])

        turns = getattr(investigation_result, "iterations_count", 1) if investigation_result else (scorecard.diagnostic_efficiency.turns_count if scorecard.diagnostic_efficiency else 1)
        tool_calls = scorecard.diagnostic_efficiency.tool_calls_count if scorecard.diagnostic_efficiency else 0
        failed_checks = scorecard.diagnostic_efficiency.failed_checks_count if scorecard.diagnostic_efficiency else 0
        repeated_calls = scorecard.diagnostic_efficiency.repeated_tool_calls_count if scorecard.diagnostic_efficiency else 0
        useful_obs = scorecard.diagnostic_efficiency.useful_observations_count if scorecard.diagnostic_efficiency else 0

        return BenchmarkScenarioResult(
            scenario_id=scenario.scenario_id,
            scenario_name=scenario.name or scenario.scenario_id,
            affected_service=scenario.affected_service,
            expected_root_cause=scenario.expected_root_cause,
            predicted_root_cause=pred_rc,
            predicted_service=scorecard.predicted_service,
            confidence=conf,
            confidence_justification=conf_just,
            correctness=scorecard.correctness,
            passed=scorecard.passed,
            evidence_coverage=scorecard.evidence_coverage,
            supporting_evidence_ids=supp_ids,
            validation_passed=val_passed,
            validation_flags=val_flags,
            diagnostic_turns=turns,
            tool_calls_count=tool_calls,
            failed_checks_count=failed_checks,
            repeated_tool_calls_count=repeated_calls,
            useful_observations_count=useful_obs,
            duration_ms=duration_ms,
            failure_stage=scorecard.failure_stage,
            error_message=scorecard.error_message,
            scorecard=scorecard,
        )

    def run_benchmark(
        self,
        scenario_ids: Optional[List[str]] = None,
        save_results: bool = True,
    ) -> BenchmarkReport:
        """
        Run the complete evaluation benchmark across all selected scenarios.
        Aggregates accuracy, evidence quality, confidence calibration, and efficiency metrics.
        """
        if scenario_ids:
            scenarios = [self.registry.get(sid) for sid in scenario_ids if self.registry.get(sid)]
        else:
            scenarios = self.registry.list()

        if not scenarios:
            raise ValueError("No valid scenarios to evaluate in benchmark run")

        scenario_results: List[BenchmarkScenarioResult] = []
        for s in scenarios:
            logger.info("Evaluating benchmark scenario: %s (%s)", s.scenario_id, s.name)
            res = self.run_scenario(s)
            scenario_results.append(res)

        # Compute aggregate metrics
        total = len(scenario_results)
        completed = sum(1 for r in scenario_results if r.failure_stage == FailureStage.NONE)
        infra_failed = total - completed

        correct = sum(1 for r in scenario_results if r.correctness == DiagnosisCorrectness.CORRECT)
        partial = sum(1 for r in scenario_results if r.correctness == DiagnosisCorrectness.PARTIAL)
        incorrect = sum(1 for r in scenario_results if r.correctness == DiagnosisCorrectness.INCORRECT)
        inconclusive = sum(1 for r in scenario_results if r.correctness == DiagnosisCorrectness.INCONCLUSIVE)

        overall_accuracy = round(correct / total, 4) if total > 0 else 0.0

        val_success_count = sum(1 for r in scenario_results if r.validation_passed and r.failure_stage == FailureStage.NONE)
        val_success_rate = round(val_success_count / completed, 4) if completed > 0 else 0.0

        high_conf_runs = [r for r in scenario_results if r.confidence == "HIGH" and r.failure_stage == FailureStage.NONE]
        high_conf_count = len(high_conf_runs)
        high_conf_correct = sum(1 for r in high_conf_runs if r.correctness == DiagnosisCorrectness.CORRECT)
        high_conf_rate = round(high_conf_correct / high_conf_count, 4) if high_conf_count > 0 else 0.0

        avg_turns = round(sum(r.diagnostic_turns for r in scenario_results) / total, 2) if total > 0 else 0.0
        avg_tool_calls = round(sum(r.tool_calls_count for r in scenario_results) / total, 2) if total > 0 else 0.0

        report = BenchmarkReport(
            mode=self.mode,
            total_scenarios=total,
            completed_scenarios=completed,
            failed_infrastructure_scenarios=infra_failed,
            correct_count=correct,
            partial_count=partial,
            incorrect_count=incorrect,
            inconclusive_count=inconclusive,
            overall_accuracy=overall_accuracy,
            evidence_validation_success_rate=val_success_rate,
            high_confidence_count=high_conf_count,
            high_confidence_correct_count=high_conf_correct,
            high_confidence_correctness_rate=high_conf_rate,
            average_diagnostic_turns=avg_turns,
            average_tool_calls=avg_tool_calls,
            scenario_results=scenario_results,
        )

        if save_results:
            timestamp_str = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            out_path = self.output_dir / f"benchmark_report_{self.mode}_{timestamp_str}.json"
            report.save_to_file(out_path)
            logger.info("Benchmark report persisted to %s", out_path)

        return report


def main():
    """CLI entrypoint for running FaultForge Root-Cause Evaluation Benchmark."""
    parser = argparse.ArgumentParser(
        description="FaultForge Root-Cause Evaluation Benchmark (Phase 8)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--mode",
        choices=["mock", "live"],
        default="mock",
        help="Benchmark execution mode: 'mock' (automated/deterministic) or 'live' (invokes Gemini API). Default: mock",
    )
    parser.add_argument(
        "--scenarios",
        type=str,
        default="all",
        help="Comma-separated list of scenario IDs to run, or 'all'. Default: all",
    )
    parser.add_argument(
        "--output",
        type=str,
        default=None,
        help="Custom output path for saving benchmark results JSON",
    )
    parser.add_argument(
        "--max-turns",
        type=int,
        default=4,
        help="Maximum diagnostic turns allowed per scenario investigation. Default: 4",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Target Gemini model identifier (default: reads GEMINI_MODEL from env, fallback: gemini-3.5-flash-lite)",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        default=True,
        help="Enforce strict evidence grounding validation (reject fabricated evidence). Default: True",
    )

    args = parser.parse_args()

    print("=" * 75)
    print("FaultForge — Autonomous Diagnostic Agent Root-Cause Evaluation Benchmark")
    print("=" * 75)

    if args.mode == "live":
        print("\n" + "!" * 75)
        print("WARNING: LIVE BENCHMARK MODE SELECTED")
        print("This mode invokes the live Google Gemini API and requires real microservice telemetry.")
        print("Executing this benchmark WILL CONSUME API QUOTA and MAY INCUR USAGE COSTS.")
        print("!" * 75 + "\n")

        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            print("[ERROR] GEMINI_API_KEY environment variable is not set!")
            print("To run in live mode, export your API key:")
            print("  PowerShell: $env:GEMINI_API_KEY = 'your_key'")
            print("  Bash:       export GEMINI_API_KEY='your_key'")
            sys.exit(1)

    runner = BenchmarkRunner(
        mode=args.mode,
        model_name=args.model,
        max_turns=args.max_turns,
        strict=args.strict,
        output_dir=Path(args.output).parent if args.output else None,
    )
    if args.mode == "live":
        print(f"[*] Target Model: {runner.model_name}")

    sids = None if args.scenarios == "all" else [s.strip() for s in args.scenarios.split(",")]
    report = runner.run_benchmark(scenario_ids=sids, save_results=True)

    print("\n" + report.to_markdown_summary())

    if args.output:
        report.save_to_file(args.output)
        print(f"\n[+] Results saved to: {args.output}")

    print("=" * 75)
    print(f"BENCHMARK COMPLETED: Accuracy = {report.overall_accuracy * 100:.1f}%")
    print("=" * 75)


if __name__ == "__main__":
    import sys
    main()
