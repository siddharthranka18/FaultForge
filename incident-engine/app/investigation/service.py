import hashlib
import json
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
)
from app.investigation.models import (
    ConfidenceLevel,
    InvestigationResult,
    StructuredInvestigationOutput,
    SupportingEvidenceItem,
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


def compute_evidence_fingerprint(
    observed_evidence: List[Dict[str, Any]],
    *,
    iterative: bool,
    max_turns: int,
    strict: bool,
) -> str:
    """Compute a deterministic fingerprint from input telemetry (excluding prior agent tool checks)."""
    items = sorted(
        (str(item.get("evidence_id") or ""), str(item.get("timestamp") or ""))
        for item in observed_evidence
        if isinstance(item, dict) and item.get("evidence_type") != "diagnostic_check"
    )
    payload = json.dumps(
        {"evidence": items, "iterative": iterative, "max_turns": max_turns, "strict": strict},
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _load_cached_investigation(
    incident_id: str,
    observed_evidence: List[Dict[str, Any]],
    fingerprint: str,
    *,
    iterative: bool,
) -> Optional[InvestigationResult]:
    try:
        from app.db.repository import get_latest_incident_investigation
        saved = get_latest_incident_investigation(incident_id)
    except Exception:
        return None

    if not saved or saved.get("evidence_fingerprint") != fingerprint:
        return None

    evidence_by_id = {
        item["evidence_id"]: item
        for item in observed_evidence
        if isinstance(item, dict) and item.get("evidence_id")
    }
    evidence_ids = list(saved.get("evidence_ids") or [])
    citations = [
        SupportingEvidenceItem(
            evidence_id=eid,
            observed_value=evidence_by_id[eid].get("value"),
        )
        for eid in evidence_ids
        if eid in evidence_by_id
    ]
    diagnosis = StructuredInvestigationOutput(
        incident_id=incident_id,
        suspected_root_cause=saved["summary"],
        supporting_evidence_ids=evidence_ids,
        supporting_evidence=citations,
        alternative_hypotheses=list(saved.get("alternative_hypotheses") or []),
        confidence=ConfidenceLevel(saved["confidence"]),
        confidence_justification=saved["confidence_justification"],
        missing_evidence=list(saved.get("missing_evidence") or []),
        recommended_next_action=saved["recommended_next_action"],
    )
    return InvestigationResult(
        status="success",
        incident_id=incident_id,
        investigation=diagnosis,
        validation=ValidationSummary(
            is_valid=True,
            status="VALID",
            flags=[],
            validated_evidence_count=len(evidence_ids),
            fabricated_evidence_count=0,
        ),
        investigation_mode="iterative" if iterative else "single-shot",
        iterations_count=0,
        investigation_trace=[],
        diagnostic_checks_performed=[],
        newly_gathered_evidence=[],
        provider=saved.get("provider", "google-gemini"),
        model=saved.get("model", "gemini-3.5-flash-lite"),
        observed_evidence_count=len(observed_evidence),
        postmortem_saved=True,
        cached=True,
        evidence_fingerprint=fingerprint,
        token_usage=saved.get("token_usage"),
        created_at=saved["completed_at"],
    )


def investigate_incident(
    incident_id: str,
    provider: Optional[LLMProvider] = None,
    strict: bool = True,
    iterative: bool = True,
    max_turns: int = 4,
    tool_registry: Optional[Any] = None,
    use_cache: bool = True,
    force_refresh: bool = False,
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

    observed_evidence = context.get("observed_evidence") or []
    fingerprint = compute_evidence_fingerprint(
        observed_evidence, iterative=iterative, max_turns=max_turns, strict=strict
    )

    if use_cache and not force_refresh and provider is None and tool_registry is None:
        cached = _load_cached_investigation(
            incident_id, observed_evidence, fingerprint, iterative=iterative
        )
        if cached is not None:
            logger.info("Returning cached validated investigation for %s", incident_id)
            return cached

    if iterative:
        from app.investigation.agent import DiagnosticAgent
        agent = DiagnosticAgent(
            provider=provider,
            tool_registry=tool_registry,
            max_turns=max_turns,
        )
        result = agent.investigate(incident_id=incident_id, strict=strict, context=context)
        result.evidence_fingerprint = fingerprint
        return result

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
        evidence_fingerprint=fingerprint,
        token_usage=getattr(active_provider, "last_token_usage", None),
        created_at=datetime.now(timezone.utc),
    )
