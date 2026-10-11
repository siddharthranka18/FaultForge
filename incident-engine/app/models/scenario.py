from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union
from pydantic import BaseModel, Field, ConfigDict, model_validator


class ScenarioGroundTruth(BaseModel):
    """
    Ground truth and scenario representation for simulated FaultForge failures.
    Preserves the true root cause, injected fault, and expected observations separately
    from active telemetry and operational incidents.

    CRITICAL INVARIANT:
    Ground truth must NEVER be provided to an RCA agent during normal investigation.
    It is reserved strictly for evaluation, testing, scoring, and post-run benchmark analysis.
    """
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    scenario_id: str = Field(..., min_length=1, description="Unique identifier for the benchmark scenario")
    injected_fault: Union[str, Dict[str, Any]] = Field(..., description="The known fault/chaos injected into the environment")
    affected_service: str = Field(..., min_length=1, description="Target service affected by the injected fault")
    expected_root_cause: str = Field(..., min_length=1, description="The true underlying root cause to be evaluated")
    expected_alert: str = Field(..., min_length=1, description="The expected alert triggered by the fault")
    expected_evidence: List[Union[str, Dict[str, Any]]] = Field(..., description="Expected telemetry evidence signatures")
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), description="Scenario creation timestamp")
    name: Optional[str] = Field(None, description="Human readable name of the scenario")
    description: Optional[str] = Field(None, description="Detailed explanation of the failure mode")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Evaluation metadata, difficulty level, tags")

    @model_validator(mode="before")
    @classmethod
    def populate_defaults(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if not data.get("name") and data.get("scenario_id"):
                clean_id = str(data["scenario_id"]).replace("-", " ").replace("_", " ").title()
                data["name"] = clean_id
            if data.get("created_at") is None:
                data["created_at"] = datetime.now(timezone.utc)
        return data

    def to_evaluation_dict(self) -> Dict[str, Any]:
        """Return a clean dictionary representation for evaluation, testing, and scoring."""
        return {
            "scenario_id": self.scenario_id,
            "name": self.name,
            "description": self.description,
            "injected_fault": self.injected_fault,
            "affected_service": self.affected_service,
            "expected_root_cause": self.expected_root_cause,
            "expected_alert": self.expected_alert,
            "expected_evidence": self.expected_evidence,
            "created_at": self.created_at.isoformat() if isinstance(self.created_at, datetime) else str(self.created_at),
            "metadata": dict(self.metadata),
        }

    def assert_not_in_context(self, context: Dict[str, Any]) -> None:
        """
        Enforce strict separation: verify that ground truth secrets
        are not leaked or present in an RCA agent's investigation context.
        """
        forbidden_keys = {
            "expected_root_cause",
            "injected_fault",
            "ground_truth",
            "scenario_ground_truth",
            "evaluation_scenario",
        }
        for k in forbidden_keys:
            assert k not in context, f"ISOLATION VIOLATION: Ground truth field '{k}' leaked into RCA context!"
