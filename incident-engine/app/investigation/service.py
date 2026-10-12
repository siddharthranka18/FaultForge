import logging
from typing import Any, Dict, Optional
from datetime import datetime, timezone

from app.evaluation.context_builder import (
    build_rca_investigation_context,
    RCAContextIsolationError,
)
from app.investigation.exceptions import (
    IncidentNotFoundError,
    GroundTruthLeakageError,
    InvestigationError,
)
from app.investigation.models import (
    InvestigationResult,
    StructuredInvestigationOutput,
    ValidationSummary,
)
from app.investigation.prompts import (
    SYSTEM_INSTRUCTION,
    build_investigation_prompt,
)
from app.investigation.providers.base import LLMProvider
from app.investigation.providers.gemini import GeminiProvider
from app.investigation.validator import validate_investigation_result

logger = logging.getLogger("faultforge.incident_engine.investigation.service")


def investigate_incident(
    incident_id: str,
    provider: Optional[LLMProvider] = None,
    strict: bool = True,
    iterative: bool = True,
    max_turns: int = 4,
    tool_registry: Optional[Any] = None,
) -> InvestigationResult:
    """
    Execute an AI-assisted root-cause investigation for an active or historical incident.

    Supported Modes:
    1. Iterative (Phase 7, Feature 2 - Default):
       Activates DiagnosticAgent in an autonomous multi-turn reasoning loop.
       Enables restricted, read-only diagnostic checks (querying Prometheus, inspecting service health),
       inspects returned observations, revises candidate hypotheses dynamically, and grounds the final
       diagnosis in both snapshot and newly gathered evidence.
       Zero remediation authority and zero shell access are strictly enforced.

    2. Single-shot (Phase 7, Feature 1):
       Directly queries the LLM against the initial fixed evidence snapshot to produce
       a structured diagnosis with recommended next actions (without tool execution).
    """
    # 1. Retrieve incident and persisted evidence using context builder (guarantees 404 on missing incident)
    try:
        context = build_rca_investigation_context(incident_id)
    except ValueError as ve:
        raise IncidentNotFoundError(str(ve)) from ve
    except RCAContextIsolationError as cie:
        raise GroundTruthLeakageError(f"Ground truth isolation violation: {cie}") from cie

    if iterative:
        from app.investigation.agent import DiagnosticAgent
        agent = DiagnosticAgent(
            provider=provider,
            tool_registry=tool_registry,
            max_turns=max_turns,
        )
        return agent.investigate(incident_id=incident_id, strict=strict, context=context)

    # -------------------------------------------------------------------------
    # Single-shot investigation path (Phase 7, Feature 1 baseline)
    # -------------------------------------------------------------------------
    # Initialize provider (defaulting to GeminiProvider)
    active_provider = provider or GeminiProvider()

    # Build strictly bounded investigation prompt
    prompt = build_investigation_prompt(context)

    # Invoke LLM provider
    raw_data = active_provider.generate_investigation(
        prompt=prompt,
        system_instruction=SYSTEM_INSTRUCTION,
        response_schema=StructuredInvestigationOutput,
    )

    # Parse and validate output schema
    structured_output = StructuredInvestigationOutput.model_validate(raw_data)

    # Validate grounded evidence and operational claims
    observed_evidence = context.get("observed_evidence") or []
    validation_summary = validate_investigation_result(
        output=structured_output,
        supplied_evidence=observed_evidence,
        expected_incident_id=incident_id,
        strict=strict,
    )

    result_status = "success" if validation_summary.is_valid else "flagged"

    return InvestigationResult(
        status=result_status,
        incident_id=incident_id,
        investigation=structured_output,
        validation=validation_summary,
        investigation_mode="single-shot",
        iterations_count=1,
        investigation_trace=[],
        diagnostic_checks_performed=[],
        newly_gathered_evidence=[],
        provider=active_provider.provider_name,
        model=active_provider.model_name,
        observed_evidence_count=len(observed_evidence),
        created_at=datetime.now(timezone.utc),
    )
