import logging
from typing import Any, Dict, List, Optional
from datetime import datetime, timezone

from langgraph.graph import StateGraph, END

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
from app.investigation.graph_state import InvestigationGraphState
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

    Orchestration is handled by a compiled LangGraph StateGraph with explicit nodes
    and conditional routing for investigation, tool execution, observation recording,
    and finalization.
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
        self._graph = self._build_graph()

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

    # -------------------------------------------------------------------------
    # LangGraph node functions
    # -------------------------------------------------------------------------

    def _investigate_node(self, state: InvestigationGraphState) -> dict:
        """
        Ask the LLM provider to choose the next diagnostic action or finalize.
        Sets current_decision in state and increments the turn counter.
        """
        current_turn = state["current_turn"]
        max_turns = state["max_turns"]
        context = state["context"]
        trace = state["trace"]
        accumulated_evidence = state["accumulated_evidence"]
        available_tools_spec = state["available_tools_spec"]

        turn_prompt = build_iterative_turn_prompt(
            context=context,
            trace=trace,
            available_tools=available_tools_spec,
            current_turn=current_turn,
            max_turns=max_turns,
            accumulated_evidence=accumulated_evidence,
        )

        active_provider = self.provider
        raw_decision = active_provider.generate_investigation(
            prompt=turn_prompt,
            system_instruction=AGENT_SYSTEM_INSTRUCTION,
            response_schema=DiagnosticTurnDecision,
        )

        # Handle providers returning a direct final StructuredInvestigationOutput
        if isinstance(raw_decision, dict) and "suspected_root_cause" in raw_decision and "action" not in raw_decision:
            final_output = self._sanitize_final_output_evidence(
                StructuredInvestigationOutput.model_validate(raw_decision),
                accumulated_evidence,
            )
            finalize_step = InvestigationStep(
                turn=current_turn,
                thought="Direct investigation diagnosis provided by model.",
                action="finalize",
                tool_call=None,
                observation=None,
                revised_hypotheses=final_output.alternative_hypotheses,
            )
            new_trace = list(trace) + [finalize_step]
            return {
                "final_output": final_output,
                "trace": new_trace,
                "current_decision": None,
                "terminated": True,
            }

        decision = DiagnosticTurnDecision.model_validate(raw_decision)

        updates: dict = {"current_decision": decision}

        if decision.revised_hypotheses:
            updates["current_revised_hypotheses"] = decision.revised_hypotheses

        return updates

    def _execute_tool_node(self, state: InvestigationGraphState) -> dict:
        """
        Validate and execute a tool from the restricted DiagnosticToolRegistry.
        Records the observation and updates accumulated evidence.
        """
        decision = state["current_decision"]
        current_turn = state["current_turn"]
        context = state["context"]
        trace = list(state["trace"])
        accumulated_evidence = list(state["accumulated_evidence"])
        diagnostic_checks_performed = list(state["diagnostic_checks_performed"])
        newly_gathered_evidence = list(state["newly_gathered_evidence"])
        strict = state["strict"]
        incident_id = state["incident_id"]
        tool_registry = self.tool_registry

        tool_call = decision.tool_call
        if not tool_call:
            raise DisallowedActionError(
                f"Turn {current_turn}: Agent chose action 'execute_tool' but did not supply 'tool_call'."
            )

        tool_name = tool_call.tool_name
        if hasattr(tool_call.arguments, "to_dict"):
            arguments = tool_call.arguments.to_dict()
        elif hasattr(tool_call.arguments, "model_dump"):
            arguments = tool_call.arguments.model_dump(exclude_none=True)
        elif isinstance(tool_call.arguments, dict):
            arguments = dict(tool_call.arguments)
        else:
            arguments = dict(tool_call.arguments or {})


        # Strict security validation before execution
        try:
            tool_registry.validate_action_safety(tool_name)
        except (SecurityViolationError, DisallowedActionError) as sec_err:
            logger.warning("Turn %d: Blocked unsafe action '%s': %s", current_turn, tool_name, sec_err)
            blocked_step = InvestigationStep(
                turn=current_turn,
                thought=decision.thought,
                action="blocked",
                tool_call=tool_call,
                observation=None,
                revised_hypotheses=decision.revised_hypotheses,
            )
            new_trace = trace + [blocked_step]
            if strict:
                raise sec_err
            # In non-strict mode, record blocked step and advance turn
            return {
                "trace": new_trace,
                "current_decision": None,
                "current_observation": None,
                "current_turn": current_turn + 1,
            }

        # Execute the permitted read-only diagnostic check
        obs = tool_registry.execute(tool_name, arguments)
        diagnostic_checks_performed.append(obs.tool_name)

        # Convert observation to evidence record and add to accumulated evidence pool
        obs_dict = obs.to_evidence_dict()
        accumulated_evidence.append(obs_dict)

        obs_reasoning = (
            f"Diagnostic check '{obs.tool_name}' result: {obs.result}"
            if obs.success
            else f"Diagnostic check '{obs.tool_name}' failed or unavailable: {obs.error or obs.result}"
        )
        newly_gathered_evidence.append(
            SupportingEvidenceItem(
                evidence_id=obs.evidence_id,
                observed_value=obs.observed_value if obs.observed_value is not None else obs.result,
                reasoning=obs_reasoning,
            )
        )

        # Persist to database if repository is operational
        if self._persist_evidence:
            self._persist_observation_to_db(incident_id, obs)

        step = InvestigationStep(
            turn=current_turn,
            thought=decision.thought,
            action="execute_tool",
            tool_call=tool_call,
            observation=obs,
            revised_hypotheses=decision.revised_hypotheses,
        )
        new_trace = trace + [step]

        return {
            "trace": new_trace,
            "accumulated_evidence": accumulated_evidence,
            "diagnostic_checks_performed": diagnostic_checks_performed,
            "newly_gathered_evidence": newly_gathered_evidence,
            "current_observation": obs,
            "current_decision": None,
            "current_turn": current_turn + 1,
        }

    def _finalize_node(self, state: InvestigationGraphState) -> dict:
        """
        Record the finalization step and set the final investigation output.
        """
        decision = state["current_decision"]
        current_turn = state["current_turn"]
        trace = list(state["trace"])

        if not decision.final_investigation:
            raise InvestigationError(
                f"Turn {current_turn}: Agent selected action 'finalize' but did not supply 'final_investigation'."
            )

        final_output = self._sanitize_final_output_evidence(
            decision.final_investigation,
            state.get("accumulated_evidence", []),
        )

        finalize_step = InvestigationStep(
            turn=current_turn,
            thought=decision.thought,
            action="finalize",
            tool_call=None,
            observation=None,
            revised_hypotheses=decision.revised_hypotheses,
        )
        new_trace = trace + [finalize_step]

        return {
            "final_output": final_output,
            "trace": new_trace,
            "current_decision": None,
            "terminated": True,
        }

    def _sanitize_final_output_evidence(
        self,
        final_output: StructuredInvestigationOutput,
        accumulated_evidence: List[Dict[str, Any]],
    ) -> StructuredInvestigationOutput:
        """
        Ensure failed diagnostic checks are never converted into successful supporting evidence.
        Any failed check referenced in supporting evidence is safely moved to missing_evidence.
        """
        failed_eids = {
            item["evidence_id"]: item
            for item in accumulated_evidence
            if isinstance(item, dict) and item.get("metadata", {}).get("success") is False
        }
        if not failed_eids:
            return final_output

        cleaned_ids = [eid for eid in final_output.supporting_evidence_ids if eid not in failed_eids]
        cleaned_items = [item for item in final_output.supporting_evidence if item.evidence_id not in failed_eids]
        missing_evidence = list(final_output.missing_evidence)

        for eid, rec in failed_eids.items():
            tool_name = rec.get("metadata", {}).get("tool_name", rec.get("name", "check"))
            err = rec.get("metadata", {}).get("error", "unavailable")
            desc = f"Diagnostic check '{tool_name}' failed or was unavailable: {err}"
            if not any(tool_name in m for m in missing_evidence):
                missing_evidence.append(desc)

        return final_output.model_copy(
            update={
                "supporting_evidence_ids": cleaned_ids,
                "supporting_evidence": cleaned_items,
                "missing_evidence": missing_evidence,
            }
        )

    def _force_finalize_node(self, state: InvestigationGraphState) -> dict:
        """
        Forced synthesis when max turns are exhausted without explicit finalization.
        Queries the provider one more time with no tools available, requesting a final diagnosis.
        """
        context = state["context"]
        trace = state["trace"]
        accumulated_evidence = state["accumulated_evidence"]
        max_turns = state["max_turns"]

        logger.info("Max turns (%d) reached without explicit finalization; forcing final synthesis.", max_turns)

        synthesis_prompt = build_iterative_turn_prompt(
            context=context,
            trace=trace,
            available_tools=[],
            current_turn=max_turns,
            max_turns=max_turns,
            accumulated_evidence=accumulated_evidence,
        )

        active_provider = self.provider
        raw_output = active_provider.generate_investigation(
            prompt=synthesis_prompt,
            system_instruction=SYSTEM_INSTRUCTION,
            response_schema=StructuredInvestigationOutput,
        )
        if isinstance(raw_output, dict) and "final_investigation" in raw_output and raw_output["final_investigation"] is not None:
            raw_output = raw_output["final_investigation"]
        final_output = self._sanitize_final_output_evidence(
            StructuredInvestigationOutput.model_validate(raw_output),
            accumulated_evidence,
        )

        return {
            "final_output": final_output,
            "terminated": True,
        }

    # -------------------------------------------------------------------------
    # Conditional routing
    # -------------------------------------------------------------------------

    def _route_after_investigate(self, state: InvestigationGraphState) -> str:
        """Route after the investigate node based on the decision action."""
        # If investigate node already set terminated (direct final output)
        if state.get("terminated"):
            return END

        decision = state.get("current_decision")
        if decision is None:
            # Should not happen in normal flow; treat as error → force finalize
            return "force_finalize"

        if decision.action == "finalize":
            return "finalize"
        elif decision.action == "execute_tool":
            return "execute_tool"
        else:
            raise DisallowedActionError(
                f"Turn {state['current_turn']}: Invalid action '{decision.action}'. "
                f"Permitted actions: 'execute_tool', 'finalize'."
            )

    def _route_after_execute_tool(self, state: InvestigationGraphState) -> str:
        """Route after tool execution: continue investigating or force-finalize."""
        if state["current_turn"] > state["max_turns"]:
            # Turn limit exceeded after tool execution
            if state.get("final_output") is not None:
                return END
            return "force_finalize"
        return "investigate"

    # -------------------------------------------------------------------------
    # Graph construction
    # -------------------------------------------------------------------------

    def _build_graph(self) -> Any:
        """
        Construct and compile the LangGraph StateGraph for iterative investigation.

        Graph topology:
            investigate → (conditional) → execute_tool | finalize | force_finalize | END
            execute_tool → (conditional) → investigate | force_finalize | END
            finalize → END
            force_finalize → END
        """
        graph = StateGraph(InvestigationGraphState)

        # Add nodes
        graph.add_node("investigate", self._investigate_node)
        graph.add_node("execute_tool", self._execute_tool_node)
        graph.add_node("finalize", self._finalize_node)
        graph.add_node("force_finalize", self._force_finalize_node)

        # Set entry point
        graph.set_entry_point("investigate")

        # Add conditional edges
        graph.add_conditional_edges(
            "investigate",
            self._route_after_investigate,
            {
                "execute_tool": "execute_tool",
                "finalize": "finalize",
                "force_finalize": "force_finalize",
                END: END,
            },
        )

        graph.add_conditional_edges(
            "execute_tool",
            self._route_after_execute_tool,
            {
                "investigate": "investigate",
                "force_finalize": "force_finalize",
                END: END,
            },
        )

        # Terminal edges
        graph.add_edge("finalize", END)
        graph.add_edge("force_finalize", END)

        return graph.compile()

    # -------------------------------------------------------------------------
    # Public interface
    # -------------------------------------------------------------------------

    def investigate(
        self,
        incident_id: str,
        strict: bool = True,
        context: Optional[Dict[str, Any]] = None,
    ) -> InvestigationResult:
        """
        Execute an iterative diagnostic investigation for an incident.
        Orchestrated by a compiled LangGraph StateGraph.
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

        # Step 2: Prepare initial graph state
        initial_evidence = list(context.get("observed_evidence") or [])
        tool_registry = self.tool_registry
        available_tools_spec = tool_registry.get_tools_spec()

        initial_state: InvestigationGraphState = {
            "incident_id": incident_id,
            "context": context,
            "strict": strict,
            "current_turn": 1,
            "max_turns": self._max_turns,
            "accumulated_evidence": list(initial_evidence),
            "trace": [],
            "diagnostic_checks_performed": [],
            "newly_gathered_evidence": [],
            "current_revised_hypotheses": [],
            "available_tools_spec": available_tools_spec,
            "current_decision": None,
            "current_observation": None,
            "final_output": None,
            "error": None,
            "terminated": False,
        }

        # Step 3: Execute the compiled LangGraph
        final_state = self._graph.invoke(initial_state)

        # Step 4: Extract results from final graph state
        final_output = final_state.get("final_output")
        trace = final_state.get("trace", [])
        accumulated_evidence = final_state.get("accumulated_evidence", [])
        diagnostic_checks_performed = final_state.get("diagnostic_checks_performed", [])
        newly_gathered_evidence = final_state.get("newly_gathered_evidence", [])

        # If somehow no output was produced (should not happen with force_finalize),
        # raise a clear error
        if final_output is None:
            raise InvestigationError(
                "LangGraph investigation completed without producing a final diagnosis."
            )

        # Step 5: Validate final diagnosis against the combined accumulated evidence pool
        active_provider = self.provider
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
            token_usage=getattr(active_provider, "last_token_usage", None),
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
