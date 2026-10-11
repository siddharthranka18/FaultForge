from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, ConfigDict


class ConfidenceLevel(str, Enum):
    """
    Standardized confidence levels with defined operational interpretations:
    - HIGH: Direct, unambiguous corroborating evidence points to root cause; minimal uncertainty.
    - MEDIUM: Corroborating evidence exists, but some ambiguity, unobserved telemetry, or competing hypotheses remain.
    - LOW: Inconclusive, scarce, or conflicting evidence; multiple plausible root causes viable.
    """
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class SupportingEvidenceItem(BaseModel):
    """
    Item referencing a specific observed telemetry evidence record and its observed value.
    Must trace back to an evidence item supplied in the investigation context.
    """
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    evidence_id: str = Field(
        ...,
        min_length=1,
        description="The unique evidence ID from the supplied observed telemetry evidence context"
    )
    observed_value: Any = Field(
        ...,
        description="The actual observed value from the supplied evidence item (must match or reflect reality)"
    )
    reasoning: Optional[str] = Field(
        None,
        description="Brief explanation of why this specific observation supports the suspected root cause"
    )


class StructuredInvestigationOutput(BaseModel):
    """
    Structured investigation result produced by the LLM reasoning agent.
    Strictly separates observed facts, inferred hypotheses, and recommended diagnostic actions.
    """
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    incident_id: str = Field(
        ...,
        min_length=1,
        description="Unique identifier of the investigated incident"
    )
    suspected_root_cause: str = Field(
        ...,
        min_length=1,
        description="Suspected root cause deduced strictly from observed telemetry facts"
    )
    supporting_evidence_ids: List[str] = Field(
        default_factory=list,
        description="List of evidence IDs from the supplied context that corroborate the root cause"
    )
    supporting_evidence: List[SupportingEvidenceItem] = Field(
        default_factory=list,
        description="Corroborating evidence items mapping evidence IDs to actual observed values"
    )
    alternative_hypotheses: List[str] = Field(
        default_factory=list,
        description="Plausible alternative explanations considered and evaluated"
    )
    confidence: ConfidenceLevel = Field(
        ...,
        description="Assessed confidence level: HIGH, MEDIUM, or LOW"
    )
    confidence_justification: str = Field(
        ...,
        min_length=1,
        description="Defined operational interpretation justifying the selected confidence rating"
    )
    missing_evidence: List[str] = Field(
        default_factory=list,
        description="Gaps, missing telemetry, or uncollected logs required to achieve complete certainty"
    )
    recommended_next_action: str = Field(
        ...,
        min_length=1,
        description="Recommended diagnostic next step to verify or rule out hypotheses (must not claim past execution)"
    )


class ValidationSummary(BaseModel):
    """Verification results validating model output against ground truth boundaries and supplied evidence."""
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    is_valid: bool = Field(True, description="True if no validation failures were found")
    status: str = Field("VALID", description="Validation status: VALID, FLAGGED, or REJECTED")
    flags: List[str] = Field(default_factory=list, description="List of validation flags or warnings")
    validated_evidence_count: int = Field(0, description="Count of successfully verified evidence references")
    fabricated_evidence_count: int = Field(0, description="Count of fabricated or ungrounded evidence references")


class InvestigationResult(BaseModel):
    """Complete investigation response payload returned to callers and API clients."""
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    status: str = Field("success", description="Investigation status: success, flagged, or error")
    incident_id: str = Field(..., description="Unique incident ID")
    investigation: Optional[StructuredInvestigationOutput] = Field(
        None,
        description="The validated structured investigation result"
    )
    validation: ValidationSummary = Field(
        default_factory=ValidationSummary,
        description="Summary of grounding and evidence validation"
    )
    provider: str = Field("google-gemini", description="LLM provider name")
    model: str = Field("gemini-2.5-flash-lite", description="LLM model identifier")
    observed_evidence_count: int = Field(0, description="Total observed evidence records available in context")
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Investigation completion timestamp"
    )
    error: Optional[str] = Field(None, description="Error detail if investigation failed")


class InvestigationRequest(BaseModel):
    """Optional request payload for POST /api/v1/incidents/{incident_id}/investigate."""
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    strict: bool = Field(
        True,
        description="If True, reject and raise HTTP 422 on fabricated evidence or false execution claims"
    )
