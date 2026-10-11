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
) -> InvestigationResult:
    """
    Execute an AI-assisted root-cause investigation for an active or historical incident.

    Steps:
    1. Retrieve the persisted incident and its observed telemetry evidence via existing context builder.
    2. Enforce ground-truth isolation structurally.
    3. Construct a strictly observed prompt containing only observed telemetry facts.
    4. Invoke configured LLM provider (default: Google Gemini) with structured JSON schema.
    5. Validate output to guarantee evidence traceability, accurate metric values, and lack of false execution claims.
    6. Return a comprehensive InvestigationResult.
    """
    # 1. Retrieve incident and persisted evidence using existing context builder
    try:
        context = build_rca_investigation_context(incident_id)
    except ValueError as ve:
        raise IncidentNotFoundError(str(ve)) from ve
    except RCAContextIsolationError as cie:
        raise GroundTruthLeakageError(f"Ground truth isolation violation: {cie}") from cie

    # 2. Initialize provider (defaulting to GeminiProvider)
    active_provider = provider or GeminiProvider()

    # 3. Build strictly bounded investigation prompt
    prompt = build_investigation_prompt(context)

    # 4. Invoke LLM provider
    raw_data = active_provider.generate_investigation(
        prompt=prompt,
        system_instruction=SYSTEM_INSTRUCTION,
        response_schema=StructuredInvestigationOutput,
    )

    # 5. Parse and validate output schema
    structured_output = StructuredInvestigationOutput.model_validate(raw_data)

    # 6. Validate grounded evidence and operational claims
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
        provider=active_provider.provider_name,
        model=active_provider.model_name,
        observed_evidence_count=len(observed_evidence),
        created_at=datetime.now(timezone.utc),
    )
