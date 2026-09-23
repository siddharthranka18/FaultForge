from typing import List, Optional, Any, Union
from pydantic import BaseModel, Field, ConfigDict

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
