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


class PostmortemResponse(BaseModel):
    incident_id: str
    service: str
    alert_name: str
    severity: str
    status: Literal["RESOLVED"] = "RESOLVED"
    detected_at: datetime
    resolved_at: datetime
    occurrences: int
    timeline: list[PostmortemEvent]
    diagnosis: PostmortemDiagnosis
    recovery: PostmortemRecovery
    evidence: list[PostmortemEvidence]
