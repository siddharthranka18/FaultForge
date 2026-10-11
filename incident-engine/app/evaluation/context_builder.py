import logging
from typing import Any, Dict, List, Optional
from app.db.repository import get_incident_by_id, get_evidence_by_incident_id

logger = logging.getLogger("faultforge.incident_engine.evaluation.context_builder")

# List of forbidden ground truth keys that must NEVER be present in RCA agent context
FORBIDDEN_GROUND_TRUTH_KEYS = frozenset([
    "expected_root_cause",
    "injected_fault",
    "ground_truth",
    "scenario_ground_truth",
    "evaluation_scenario",
    "scenario_id",
    "expected_evidence",
    "expected_alert",
])


class RCAContextIsolationError(Exception):
    """Raised when ground truth information leaks into the RCA agent context."""
    pass


def verify_rca_context_isolation(context: Dict[str, Any]) -> bool:
    """
    Validate that an RCA agent context contains ONLY observed telemetry
    and contains NO ground truth or evaluation secrets.

    Raises RCAContextIsolationError if any forbidden ground truth field is detected.
    Returns True if context is completely isolated and clean.
    """
    if not isinstance(context, dict):
        raise RCAContextIsolationError("Context must be a dictionary")

    # Check top-level keys
    for key in FORBIDDEN_GROUND_TRUTH_KEYS:
        if key in context:
            raise RCAContextIsolationError(
                f"Ground truth leakage detected: key '{key}' found in RCA context!"
            )

    # Check nested fields in observed evidence
    observed_evidence = context.get("observed_evidence") or []
    if isinstance(observed_evidence, list):
        for idx, item in enumerate(observed_evidence):
            if isinstance(item, dict):
                for key in FORBIDDEN_GROUND_TRUTH_KEYS:
                    if key in item:
                        raise RCAContextIsolationError(
                            f"Ground truth leakage detected in observed_evidence[{idx}]: key '{key}'"
                        )
                # Check inside metadata dictionary
                meta = item.get("metadata")
                if isinstance(meta, dict):
                    for key in FORBIDDEN_GROUND_TRUTH_KEYS:
                        if key in meta:
                            raise RCAContextIsolationError(
                                f"Ground truth leakage in evidence metadata[{idx}]: key '{key}'"
                            )

    return True


def build_rca_investigation_context(incident_id: str) -> Dict[str, Any]:
    """
    Compile the operational context intended for the future RCA agent.
    Includes only observed telemetry evidence, correlated alerts, and incident metadata.

    CRITICAL INVARIANT (Requirement 4):
    The future RCA agent must receive observed evidence, NOT ground truth.
    Ground truth is strictly excluded and verified clean before returning.
    """
    incident = get_incident_by_id(incident_id)
    if not incident:
        raise ValueError(f"Incident '{incident_id}' not found")

    # Retrieve all persisted, immutable evidence observations
    evidence_records = get_evidence_by_incident_id(incident_id)

    # Build clean observed context
    rca_context: Dict[str, Any] = {
        "incident_id": incident["incident_id"],
        "service": incident["service"],
        "alert_name": incident["alert_name"],
        "severity": incident["severity"],
        "title": incident["title"],
        "description": incident["description"],
        "status": incident["status"],
        "occurrences": incident["occurrences"],
        "detected_at": incident["detected_at"].isoformat() if incident.get("detected_at") else None,
        "last_seen_at": incident["last_seen_at"].isoformat() if incident.get("last_seen_at") else None,
        "observed_evidence": evidence_records,
        "evidence_count": len(evidence_records),
    }

    # Strict assertion: guarantee ground truth was not contaminated into context
    verify_rca_context_isolation(rca_context)

    return rca_context
