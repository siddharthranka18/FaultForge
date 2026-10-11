from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field
from app.models.scenario import ScenarioGroundTruth


class RCAScorecard(BaseModel):
    """Evaluation scorecard comparing RCA agent prediction against Ground Truth."""

    scenario_id: str
    target_service: str
    predicted_service: Optional[str] = None
    service_match: bool = False
    expected_root_cause: str
    predicted_root_cause: Optional[str] = None
    root_cause_keyword_match: bool = False
    evidence_coverage: float = 0.0
    passed: bool = False
    evaluation_timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    notes: Optional[str] = None


def evaluate_rca_prediction(
    prediction: Dict[str, Any],
    ground_truth: ScenarioGroundTruth,
) -> RCAScorecard:
    """
    Evaluate and score a future RCA agent's diagnosis against known scenario Ground Truth.
    This function is strictly for evaluation, testing, scoring, and post-run benchmark analysis.
    """
    pred_svc = (prediction.get("predicted_service") or prediction.get("service") or "").lower().strip()
    target_svc = ground_truth.affected_service.lower().strip()
    service_match = bool(pred_svc and pred_svc in target_svc or target_svc in pred_svc)

    pred_rc = (prediction.get("predicted_root_cause") or prediction.get("root_cause") or "").lower().strip()
    expected_rc = ground_truth.expected_root_cause.lower().strip()

    # Keyword overlap check for evaluation scoring
    # Splits expected cause into key tokens (ignoring short stop-words)
    key_words = [w for w in expected_rc.replace("-", " ").split() if len(w) > 4]
    matched_words = [w for w in key_words if w in pred_rc]
    keyword_match = len(matched_words) >= min(2, len(key_words)) if key_words else False

    # Check evidence coverage
    identified_evidence = prediction.get("identified_evidence") or []
    expected_evidence = ground_truth.expected_evidence
    evidence_matches = 0
    if identified_evidence and expected_evidence:
        for exp in expected_evidence:
            exp_str = str(exp).lower()
            if any(exp_str in str(item).lower() or str(item).lower() in exp_str for item in identified_evidence):
                evidence_matches += 1
        coverage = evidence_matches / len(expected_evidence)
    else:
        coverage = 0.0

    passed = service_match and (keyword_match or coverage >= 0.5)

    return RCAScorecard(
        scenario_id=ground_truth.scenario_id,
        target_service=ground_truth.affected_service,
        predicted_service=prediction.get("predicted_service") or prediction.get("service"),
        service_match=service_match,
        expected_root_cause=ground_truth.expected_root_cause,
        predicted_root_cause=prediction.get("predicted_root_cause") or prediction.get("root_cause"),
        root_cause_keyword_match=keyword_match,
        evidence_coverage=round(coverage, 2),
        passed=passed,
        notes=f"Matched {len(matched_words)}/{len(key_words)} key root-cause concepts",
    )
