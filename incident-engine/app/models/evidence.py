import uuid
from enum import Enum
from datetime import datetime, timezone
from typing import Optional, Dict, Any, Union
from pydantic import BaseModel, Field, ConfigDict, model_validator


class EvidenceType(str, Enum):
    METRIC = "metric"
    HEALTH = "health"
    ALERT = "alert"
    LOG = "log"
    TIMELINE = "timeline"


def generate_evidence_id(evidence_type: Union[EvidenceType, str] = "evi") -> str:
    """Generate a clean, readable unique evidence ID."""
    timestamp_str = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    short_uuid = uuid.uuid4().hex[:6]
    type_str = evidence_type.value if isinstance(evidence_type, EvidenceType) else str(evidence_type)
    clean_type = type_str.lower().replace("_", "-")
    return f"evi-{clean_type}-{timestamp_str}-{short_uuid}"


class EvidenceModel(BaseModel):
    """
    Evidence domain model and schema for storing collected telemetry.
    Supports metrics, health checks, alerts, logs, and timeline events
    with structured values and metadata/labels.
    """
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    evidence_id: Optional[str] = Field(None, description="Unique identifier for the evidence item")
    incident_id: str = Field(..., min_length=1, description="Associated incident ID")
    evidence_type: EvidenceType = Field(..., description="Type of evidence: metric, health, alert, log, timeline")
    source: str = Field(..., min_length=1, description="Source of telemetry (e.g. prometheus, health_check, app_logs)")
    name: str = Field(..., min_length=1, description="Name or identifier of the evidence item")
    value: Any = Field(..., description="Structured telemetry value (scalar, dict, list, boolean, etc.)")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), description="Timestamp of evidence collection")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Structured metadata and labels")
    description: Optional[str] = Field(None, description="Contextual description or explanation")

    @model_validator(mode="before")
    @classmethod
    def normalize_fields(cls, data: Any) -> Any:
        if isinstance(data, dict):
            # Auto-generate evidence_id if missing or empty
            if not data.get("evidence_id"):
                ev_type = data.get("evidence_type", "evi")
                data["evidence_id"] = generate_evidence_id(ev_type)

            # Support 'labels' as alias for or combined with 'metadata'
            labels = data.get("labels")
            metadata = data.get("metadata")
            if labels is not None:
                if not isinstance(labels, dict):
                    raise ValueError("labels must be a structured dictionary")
                if metadata is None:
                    data["metadata"] = labels
                elif isinstance(metadata, dict):
                    combined = dict(labels)
                    combined.update(metadata)
                    data["metadata"] = combined
            elif metadata is not None and not isinstance(metadata, dict):
                raise ValueError("metadata must be a structured dictionary")

            # Ensure timestamp defaults to UTC datetime if not provided
            if data.get("timestamp") is None:
                data["timestamp"] = datetime.now(timezone.utc)

            # Preserve collection_timestamp in metadata if passed at top level
            if data.get("collection_timestamp"):
                ct = data["collection_timestamp"]
                ct_iso = ct.isoformat() if isinstance(ct, datetime) else str(ct)
                if isinstance(data.get("metadata"), dict):
                    data["metadata"].setdefault("collection_timestamp", ct_iso)

        return data

    @property
    def labels(self) -> Dict[str, Any]:
        """Convenience property allowing .labels to access the structured metadata/labels."""
        return self.metadata

    @property
    def collection_timestamp(self) -> Optional[datetime]:
        """Convenience property returning the collection timestamp if recorded."""
        raw = self.metadata.get("collection_timestamp") or self.metadata.get("collected_at")
        if raw:
            if isinstance(raw, datetime):
                return raw
            try:
                return datetime.fromisoformat(str(raw))
            except Exception:
                pass
        return self.timestamp
