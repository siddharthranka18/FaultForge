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


class DiagnosticToolArguments(BaseModel):
    """
    Key-value arguments for diagnostic tools.
    Explicitly declares fields required by permitted tools so that Gemini's
    constrained JSON schema grammar allows non-empty argument payloads.
    """
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    service_name: Optional[str] = Field(
        None,
        description="Target microservice name (e.g. 'payments-service', 'orders-service', 'notification-service')"
    )
    endpoint: Optional[str] = Field(
        None,
        description="Health endpoint to check: '/health' (general process liveness) or '/health/db' (database connectivity check)"
    )
    query: Optional[str] = Field(
        None,
        description='PromQL expression, e.g. rate(payment_failures_total[1m]) or up{job="payments-service"}'
    )
    time: Optional[str] = Field(
        None,
        description="Optional evaluation timestamp"
    )

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dict, omitting None values, preserving extra attributes."""
        res = self.model_dump(exclude_none=True)
        if hasattr(self, "__pydantic_extra__") and self.__pydantic_extra__:
            for k, v in self.__pydantic_extra__.items():
                if v is not None:
                    res[k] = v
        return res

    def get(self, key: str, default: Any = None) -> Any:
        return self.to_dict().get(key, default)

    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]

    def __contains__(self, key: str) -> bool:
        return key in self.to_dict()

    def __iter__(self):
        return iter(self.to_dict())

    def __len__(self):
        return len(self.to_dict())

    def keys(self):
        return self.to_dict().keys()

    def values(self):
        return self.to_dict().values()

    def items(self):
        return self.to_dict().items()

    def __repr__(self) -> str:
        items = ", ".join(f"{k}={v!r}" for k, v in self.to_dict().items())
        return f"DiagnosticToolArguments({items})"

    def __str__(self) -> str:
        return str(self.to_dict())

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, dict):
            return self.to_dict() == other
        if isinstance(other, DiagnosticToolArguments):
            return self.to_dict() == other.to_dict()
        return super().__eq__(other)



class DiagnosticToolCall(BaseModel):
    """Invocation request for a restricted read-only diagnostic check."""
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    tool_name: str = Field(
        ...,
        description="Name of the permitted diagnostic tool to execute: 'query_prometheus_metric', 'check_service_health', or 'check_service_alerts'"
    )
    arguments: DiagnosticToolArguments = Field(
        default_factory=DiagnosticToolArguments,
        description=(
            "Key-value arguments for the chosen tool. MUST NOT be empty. "
            "For 'check_service_health': {'service_name': str, 'endpoint': '/health' or '/health/db'}. "
            "For 'check_service_alerts': {'service_name': str}. "
            "For 'query_prometheus_metric': {'query': str}."
        )
    )



class DiagnosticObservation(BaseModel):
    """Observation resulting from the execution of a restricted diagnostic check."""
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    evidence_id: str = Field(..., description="Unique evidence ID assigned to this diagnostic observation")
    tool_name: str = Field(..., description="Name of the diagnostic tool executed")
    arguments: Dict[str, Any] = Field(default_factory=dict, description="Arguments supplied to the tool")
    success: bool = Field(True, description="True if check completed without error")
    result: Any = Field(None, description="Raw or structured result payload returned by the check")
    observed_value: Any = Field(None, description="Extracted numerical or structured observed value")
    metric_name: Optional[str] = Field(None, description="Target metric or check name")
    source: str = Field("diagnostic_tool", description="Telemetry or inspection source")
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Timestamp when check was executed"
    )
    error: Optional[str] = Field(None, description="Error details if check failed")

    def to_evidence_dict(self) -> Dict[str, Any]:
        """Convert diagnostic observation into standard evidence record format for validation and persistence."""
        val = self.observed_value if self.observed_value is not None else self.result
        desc = (
            f"Diagnostic check '{self.tool_name}' result: {self.result}"
            if self.success
            else f"Diagnostic check '{self.tool_name}' failed or unavailable: {self.error or self.result}"
        )
        return {
            "evidence_id": self.evidence_id,
            "evidence_type": "diagnostic_check",
            "source": self.source,
            "name": self.metric_name or self.tool_name,
            "value": val,
            "timestamp": self.timestamp.isoformat(),
            "metadata": {
                "tool_name": self.tool_name,
                "arguments": self.arguments,
                "success": self.success,
                "error": self.error,
            },
            "description": desc,
        }


class InvestigationStep(BaseModel):
    """Single turn/step in an iterative multi-turn diagnostic investigation trace."""
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    turn: int = Field(..., description="Turn index (1-based)")
    thought: str = Field(..., description="Reasoning justifying the action or hypothesis evaluation")
    action: str = Field(..., description="Action taken: 'execute_tool', 'finalize', or 'blocked'")
    tool_call: Optional[DiagnosticToolCall] = Field(None, description="Tool invocation if a check was requested")
    observation: Optional[DiagnosticObservation] = Field(None, description="Observation returned by the diagnostic check")
    revised_hypotheses: List[str] = Field(default_factory=list, description="Updated hypotheses after observing result")


class DiagnosticTurnDecision(BaseModel):
    """Schema for each agent turn: either execute a restricted diagnostic check or finalize diagnosis."""
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    thought: str = Field(..., description="Reasoning about the current evidence and what to test next")
    action: str = Field(..., description="Must be 'execute_tool' to run a diagnostic check or 'finalize' to complete diagnosis")
    tool_call: Optional[DiagnosticToolCall] = Field(None, description="Diagnostic tool to execute (required when action is 'execute_tool')")
    revised_hypotheses: List[str] = Field(default_factory=list, description="Updated hypotheses evaluated based on evidence so far")
    final_investigation: Optional[StructuredInvestigationOutput] = Field(None, description="Final structured diagnosis (required when action is 'finalize')")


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
    investigation_mode: str = Field("single-shot", description="Investigation mode: 'single-shot' or 'iterative'")
    iterations_count: int = Field(1, description="Number of iterative diagnostic turns executed")
    investigation_trace: List[InvestigationStep] = Field(
        default_factory=list,
        description="Chronological trace of diagnostic steps and tool observations"
    )
    diagnostic_checks_performed: List[str] = Field(
        default_factory=list,
        description="List of diagnostic check names executed during investigation"
    )
    newly_gathered_evidence: List[SupportingEvidenceItem] = Field(
        default_factory=list,
        description="Newly gathered diagnostic evidence items discovered during investigation"
    )
    provider: str = Field("google-gemini", description="LLM provider name")
    model: str = Field("gemini-3.5-flash-lite", description="LLM model identifier")
    observed_evidence_count: int = Field(0, description="Total observed evidence records available in context")
    postmortem_saved: Optional[bool] = Field(None, description="Whether the public API saved this result for postmortems")
    cached: bool = Field(False, description="True if served from a cached validated investigation for unchanged evidence")
    evidence_fingerprint: Optional[str] = Field(None, description="SHA-256 fingerprint of the observed evidence snapshot")
    token_usage: Optional[Dict[str, int]] = Field(None, description="LLM token usage summary when available")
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
    iterative: bool = Field(
        True,
        description="If True, activate iterative diagnostic agent with restricted read-only tools"
    )
    max_turns: int = Field(
        4,
        ge=1,
        le=10,
        description="Maximum diagnostic turns allowed before requiring final diagnosis"
    )
    force_refresh: bool = Field(
        False,
        description="If True, bypass cached diagnosis and run a fresh investigation"
    )
