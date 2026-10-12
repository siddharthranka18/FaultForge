import logging
from typing import Any, Dict, List, Optional
from datetime import datetime, timezone

from app.evaluation.context_builder import (
    build_rca_investigation_context,
    RCAContextIsolationError,
)
from app.investigation.exceptions import (
    IncidentNotFoundError,
    GroundTruthLeakageError,
    InvestigationError,
    DisallowedActionError,
    SecurityViolationError,
    ToolExecutionError,
)
from app.investigation.models import (
    InvestigationResult,
    StructuredInvestigationOutput,
    DiagnosticTurnDecision,
    InvestigationStep,
    SupportingEvidenceItem,
    ValidationSummary,
)
from app.investigation.prompts import (
    AGENT_SYSTEM_INSTRUCTION,
    SYSTEM_INSTRUCTION,
    build_iterative_turn_prompt,
)
from app.investigation.providers.base import LLMProvider
from app.investigation.providers.gemini import GeminiProvider
from app.investigation.tools.registry import (
    DiagnosticToolRegistry,
    get_default_tool_registry,
)
from app.investigation.validator import validate_investigation_result

logger = logging.getLogger("faultforge.incident_engine.investigation.agent")


class DiagnosticAgent:
    """
    Autonomous Iterative Investigation Agent for FaultForge (Phase 7, Feature 2).
    Operates in a multi-turn reasoning loop:
    1. Evaluates initial incident alerts and telemetry evidence.
    2. Proactively requests restricted, read-only diagnostic checks (querying Prometheus, checking service health).
    3. Enforces strict safety guardrails (ZERO remediation authority, ZERO unrestricted shell access).
    4. Inspects live diagnostic observations and dynamically updates/revises candidate hypotheses.
    5. Delivers a final Root Cause Analysis grounded in both initial and newly discovered evidence.
    """

    def __init__(
        self,
        provider: Optional[LLMProvider] = None,
        tool_registry: Optional[DiagnosticToolRegistry] = None,
        max_turns: int = 4,
        persist_evidence: bool = True,
    ):
        self._provider = provider
        self._tool_registry = tool_registry
        self._max_turns = max(1, min(max_turns, 10))
        self._persist_evidence = persist_evidence

    @property
    def provider(self) -> LLMProvider:
        if self._provider is None:
            self._provider = GeminiProvider()
        return self._provider

    @property
    def tool_registry(self) -> DiagnosticToolRegistry:
        if self._tool_registry is None:
            self._tool_registry = get_default_tool_registry()
        return self._tool_registry

    @property
    def max_turns(self) -> int:
        return self._max_turns

    def investigate(
        self,
        incident_id: str,
        strict: bool = True,
        context: Optional[Dict[str, Any]] = None,
    ) -> InvestigationResult:
        """
        Execute an iterative diagnostic investigation for an incident.
        """
        # Step 1: Load incident and initial evidence context with structural isolation
        if context is None:
            try:
                context = build_rca_investigation_context(incident_id)
            except ValueError as ve:
                raise IncidentNotFoundError(str(ve)) from ve
            except RCAContextIsolationError as cie:
                raise GroundTruthLeakageError(f"Ground truth isolation violation: {cie}") from cie
        else:
            try:
                from app.evaluation.context_builder import verify_rca_context_isolation
                verify_rca_context_isolation(context)
            except Exception as exc:
                raise GroundTruthLeakageError(f"Ground truth isolation violation: {exc}") from exc

        # Step 2: Initialize provider and investigation state
        active_provider = self.provider
        tool_registry = self.tool_registry

        initial_evidence = list(context.get("observed_evidence") or [])
        accumulated_evidence: List[Dict[str, Any]] = list(initial_evidence)
        trace: List[InvestigationStep] = []
        diagnostic_checks_performed: List[str] = []
        newly_gathered_evidence: List[SupportingEvidenceItem] = []
        final_output: Optional[StructuredInvestigationOutput] = None
        current_revised_hypotheses: List[str] = []

        available_tools_spec = tool_registry.get_tools_spec()

        # Step 3: Multi-turn iterative loop
        for turn in range(1, self._max_turns + 1):
            is_last_turn = (turn >= self._max_turns)

            # Build prompt for current turn
            turn_prompt = build_iterative_turn_prompt(
                context=context,
                trace=trace,
                available_tools=available_tools_spec,
                current_turn=turn,
                max_turns=self._max_turns,
                accumulated_evidence=accumulated_evidence,
            )

            # Query LLM provider for turn decision
            raw_decision = active_provider.generate_investigation(
                prompt=turn_prompt,
                system_instruction=AGENT_SYSTEM_INSTRUCTION,
                response_schema=DiagnosticTurnDecision,
            )

            # Gracefully handle providers returning a direct final StructuredInvestigationOutput
            if isinstance(raw_decision, dict) and "suspected_root_cause" in raw_decision and "action" not in raw_decision:
                final_output = StructuredInvestigationOutput.model_validate(raw_decision)
                finalize_step = InvestigationStep(
                    turn=turn,
                    thought="Direct investigation diagnosis provided by model.",
                    action="finalize",
                    tool_call=None,
                    observation=None,
                    revised_hypotheses=final_output.alternative_hypotheses,
                )
                trace.append(finalize_step)
                break

            decision = DiagnosticTurnDecision.model_validate(raw_decision)

            if decision.revised_hypotheses:
                current_revised_hypotheses = decision.revised_hypotheses

            # Handle Decision
            if decision.action == "execute_tool":
                # Check for tool call
                tool_call = decision.tool_call
                if not tool_call:
                    raise DisallowedActionError(
                        f"Turn {turn}: Agent chose action 'execute_tool' but did not supply 'tool_call'."
                    )

                tool_name = tool_call.tool_name
                arguments = dict(tool_call.arguments or {})

                # If checking service health or alerts and service_name was omitted, default to affected service
                if tool_name in ("check_service_health", "check_service_alerts"):
                    if "service_name" not in arguments and "service" not in arguments:
                        if context.get("service"):
                            arguments["service_name"] = context.get("service")

                # Strict security validation before execution
                try:
                    tool_registry.validate_action_safety(tool_name)
                except (SecurityViolationError, DisallowedActionError) as sec_err:
                    logger.warning("Turn %d: Blocked unsafe action '%s': %s", turn, tool_name, sec_err)
                    # Record blocked step in trace
                    blocked_step = InvestigationStep(
                        turn=turn,
                        thought=decision.thought,
                        action="blocked",
                        tool_call=tool_call,
                        observation=None,
                        revised_hypotheses=decision.revised_hypotheses,
                    )
                    trace.append(blocked_step)
                    if strict:
                        raise sec_err
                    continue

                # Execute the permitted read-only diagnostic check
                obs = tool_registry.execute(tool_name, arguments)
                diagnostic_checks_performed.append(obs.tool_name)

                # Convert observation to evidence record and add to accumulated evidence pool
                obs_dict = obs.to_evidence_dict()
                accumulated_evidence.append(obs_dict)

                newly_gathered_evidence.append(
                    SupportingEvidenceItem(
                        evidence_id=obs.evidence_id,
                        observed_value=obs.observed_value if obs.observed_value is not None else obs.result,
                        reasoning=f"Diagnostic check '{obs.tool_name}' result: {obs.result}",
                    )
                )

                # Persist to database if repository is operational
                if self._persist_evidence:
                    self._persist_observation_to_db(incident_id, obs)

                step = InvestigationStep(
                    turn=turn,
                    thought=decision.thought,
                    action="execute_tool",
                    tool_call=tool_call,
                    observation=obs,
                    revised_hypotheses=decision.revised_hypotheses,
                )
                trace.append(step)

                # If this was the last allowed turn and tool was executed, next loop iteration will force finalization
                continue

            elif decision.action == "finalize":
                if not decision.final_investigation:
                    raise InvestigationError(
                        f"Turn {turn}: Agent selected action 'finalize' but did not supply 'final_investigation'."
                    )

                final_output = decision.final_investigation

                finalize_step = InvestigationStep(
                    turn=turn,
                    thought=decision.thought,
                    action="finalize",
                    tool_call=None,
                    observation=None,
                    revised_hypotheses=decision.revised_hypotheses,
                )
                trace.append(finalize_step)
                break

            else:
                raise DisallowedActionError(
                    f"Turn {turn}: Invalid action '{decision.action}'. Permitted actions: 'execute_tool', 'finalize'."
                )

        # Step 4: If max turns reached without finalization, perform final forced synthesis turn
        if final_output is None:
            logger.info("Max turns (%d) reached without explicit finalization; forcing final synthesis.", self._max_turns)
            synthesis_prompt = build_iterative_turn_prompt(
                context=context,
                trace=trace,
                available_tools=[],
                current_turn=self._max_turns,
                max_turns=self._max_turns,
                accumulated_evidence=accumulated_evidence,
            )
            raw_output = active_provider.generate_investigation(
                prompt=synthesis_prompt,
                system_instruction=SYSTEM_INSTRUCTION,
                response_schema=StructuredInvestigationOutput,
            )
            final_output = StructuredInvestigationOutput.model_validate(raw_output)

        # Step 5: Validate final diagnosis against the combined accumulated evidence pool
        validation_summary = validate_investigation_result(
            output=final_output,
            supplied_evidence=accumulated_evidence,
            expected_incident_id=incident_id,
            strict=strict,
        )

        result_status = "success" if validation_summary.is_valid else "flagged"

        return InvestigationResult(
            status=result_status,
            incident_id=incident_id,
            investigation=final_output,
            validation=validation_summary,
            investigation_mode="iterative",
            iterations_count=len(trace),
            investigation_trace=trace,
            diagnostic_checks_performed=diagnostic_checks_performed,
            newly_gathered_evidence=newly_gathered_evidence,
            provider=active_provider.provider_name,
            model=active_provider.model_name,
            observed_evidence_count=len(accumulated_evidence),
            created_at=datetime.now(timezone.utc),
        )

    def _persist_observation_to_db(self, incident_id: str, obs: Any) -> None:
        """Safely attempt to persist newly collected diagnostic evidence to database."""
        try:
            from app.db.repository import create_incident_evidence
            create_incident_evidence(
                incident_id=incident_id,
                evidence_type="diagnostic_check",
                source=obs.source,
                name=obs.metric_name or obs.tool_name,
                value=obs.observed_value if obs.observed_value is not None else obs.result,
                evidence_id=obs.evidence_id,
                metadata={
                    "tool_name": obs.tool_name,
                    "arguments": obs.arguments,
                    "success": obs.success,
                },
                description=f"Iterative diagnostic check '{obs.tool_name}' observation: {obs.result}",
            )
        except Exception as exc:
            # Non-fatal if database is offline or running in mock test mode
            logger.debug("Could not persist diagnostic evidence to DB (mock or offline): %s", exc)
