from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class PostmortemEvidence(BaseModel):
    evidence_id: str
    evidence_type: str
    source: str
    name: str
    value: Any
    timestamp: datetime


class PostmortemEvent(BaseModel):
    kind: Literal["detected", "alert_observed", "evidence_observed", "resolved", "investigated", "recovery_verified"]
    timestamp: datetime
    summary: str
    alert_record_id: int | None = None
    evidence_id: str | None = None


class SavedDiagnosis(BaseModel):
    completed_at: datetime
    provider: str
    model: str
    summary: str
    confidence: Literal["HIGH", "MEDIUM", "LOW"]
    confidence_justification: str
    evidence_ids: list[str]
    alternative_hypotheses: list[str]
    missing_evidence: list[str]
    recommended_next_action: str


class PostmortemDiagnosis(BaseModel):
    status: Literal["not_recorded", "unsubstantiated", "inconclusive", "reported"]
    investigation: SavedDiagnosis | None = None
    reason: str | None = None


class PostmortemRecovery(BaseModel):
    status: Literal["verified", "not_recorded"]
    verified_at: datetime | None = None
    checks: list[str] = Field(default_factory=list)
    evidence_id: str | None = None

class ImpactMetric(BaseModel):
    name: str
    label: str
    unit: str
    window_seconds: int | None = None
    value: float | None = None
    timestamp: datetime | None = None
    evidence_id: str | None = None


class IncidentImpact(BaseModel):
    duration_seconds: float | None
    metrics: list[ImpactMetric]


class InvestigationCheck(BaseModel):
    turn: int
    tool_name: Literal["query_prometheus_metric", "check_service_health", "check_service_alerts"] | None = None
    status: Literal["observed", "inconclusive", "failed", "blocked"]
    summary: str
    timestamp: datetime | None = None
    evidence_id: str | None = None


class IncidentListItem(BaseModel):
    incident_id: str
    title: str
    service: str
    alert_name: str
    severity: str
    status: Literal["OPEN", "RESOLVED"]
    detected_at: datetime


class IncidentListResponse(BaseModel):
    incidents: list[IncidentListItem]
    has_more: bool


class IncidentHistory(BaseModel):
    incident_id: str
    service: str
    alert_name: str
    severity: str
    detected_at: datetime
    occurrences: int
    timeline: list[PostmortemEvent]
    impact: IncidentImpact
    diagnosis: PostmortemDiagnosis
    investigation_checks: list[InvestigationCheck] | None = None
    recovery: PostmortemRecovery
    evidence: list[PostmortemEvidence]


class IncidentHistoryResponse(IncidentHistory):
    title: str
    description: str | None
    status: Literal["OPEN", "RESOLVED"]
    resolved_at: datetime | None


class PostmortemResponse(IncidentHistory):
    status: Literal["RESOLVED"] = "RESOLVED"
    resolved_at: datetime
