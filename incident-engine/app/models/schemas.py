from typing import List, Optional, Any, Union
from pydantic import BaseModel, Field, ConfigDict, model_validator

class AlertLabels(BaseModel):
    model_config = ConfigDict(extra="allow")

    alertname: str = Field(..., min_length=1, description="Name of the alert rule")
    service: str = Field(..., min_length=1, description="Target service name")
    severity: str = Field(..., min_length=1, description="Alert severity level")
    instance: Optional[str] = Field(None, description="Instance address/host")

class AlertAnnotations(BaseModel):
    model_config = ConfigDict(extra="allow")

    summary: Optional[str] = Field(None, description="Summary description")
    description: Optional[str] = Field(None, description="Detailed description")

class AlertItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    status: str = Field(..., min_length=1, description="Alert status (firing, resolved)")
    labels: AlertLabels
    annotations: Optional[AlertAnnotations] = Field(default_factory=AlertAnnotations)
    startsAt: Optional[str] = None
    endsAt: Optional[str] = None
    value: Optional[Any] = None

class AlertmanagerWebhookPayload(BaseModel):
    model_config = ConfigDict(extra="allow")

    alerts: List[AlertItem] = Field(..., min_length=1, description="List of alert items")

# The endpoint can accept either {"alerts": [...]} or a single AlertItem {...}
AlertsRequest = Union[AlertmanagerWebhookPayload, AlertItem]

class IncidentActionDetail(BaseModel):
    action: str  # "CREATED", "CORRELATED", or "EXISTS"
    incident_id: str
    status: str
    service: str
    alert_name: str
    severity: str
    occurrences: int

class AlertsResponse(BaseModel):
    status: str
    processed_count: int
    incidents: List[IncidentActionDetail]

class IncidentDetail(BaseModel):
    model_config = ConfigDict(extra="allow")

    incident_id: str
    service: str
    alert_name: str
    severity: str
    status: str
    occurrences: int
    title: Optional[str] = None
    description: Optional[str] = None
    evidence: Optional[Any] = None
    detected_at: Optional[Any] = None
    last_seen_at: Optional[Any] = None
    resolved_at: Optional[Any] = None
    created_at: Optional[Any] = None
    updated_at: Optional[Any] = None

class ResolveIncidentResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    status: str
    action: str
    message: str
    incident_id: str
    service: str
    alert_name: str
    severity: str
    occurrences: int
    resolved_at: Optional[Any] = None
    incident: Optional[IncidentDetail] = None

class PollerStatusResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    enabled: bool
    running: bool
    poll_interval_seconds: int
    prometheus_url: str
    last_poll_time: Optional[Any] = None
    last_success_time: Optional[Any] = None
    last_error: Optional[str] = None
    alerts_fetched_last_cycle: int
    alerts_ingested_last_cycle: int
    alerts_resolved_last_cycle: int = 0
    total_polls: int
    total_alerts_ingested: int
    total_alerts_resolved: int = 0

class EvidenceItemResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    evidence_id: str = Field(..., description="Unique evidence ID")
    incident_id: str = Field(..., description="Associated incident ID")
    evidence_type: str = Field(..., description="Type of evidence: metric, health, alert, log, timeline")
    source: str = Field(..., description="Source of telemetry (e.g. prometheus)")
    name: str = Field(..., description="Metric or evidence name")
    value: Any = Field(..., description="Observed telemetry value")
    timestamp: Any = Field(..., description="Observation timestamp")
    collection_timestamp: Optional[Any] = Field(None, description="Collection run/snapshot timestamp")
    metadata: Optional[Any] = Field(default_factory=dict, description="Metadata and labels")
    description: Optional[str] = Field(None, description="Contextual description")
    created_at: Optional[Any] = None

    @model_validator(mode="before")
    @classmethod
    def populate_collection_ts(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if not data.get("collection_timestamp"):
                meta = data.get("metadata") or {}
                if isinstance(meta, dict) and meta.get("collection_timestamp"):
                    data["collection_timestamp"] = meta["collection_timestamp"]
                else:
                    data["collection_timestamp"] = data.get("timestamp")
        return data

class IncidentEvidenceResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    status: str = Field("success", description="Response status")
    incident_id: str = Field(..., description="Incident ID")
    count: int = Field(default=0, description="Number of evidence records returned")
    evidence: List[EvidenceItemResponse] = Field(default_factory=list, description="Chronologically ordered evidence list")

