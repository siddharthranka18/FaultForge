from datetime import datetime, timezone
from enum import Enum
import json
import math
import re
from typing import Any, Dict, List, Optional, Union
from pydantic import BaseModel, Field, ConfigDict

from app.models.scenario import ScenarioGroundTruth


class DiagnosisCorrectness(str, Enum):
    """Classification of root-cause diagnostic accuracy against ground truth."""
    CORRECT = "CORRECT"
    PARTIAL = "PARTIAL"
    INCORRECT = "INCORRECT"
    INCONCLUSIVE = "INCONCLUSIVE"


class FailureStage(str, Enum):
    """Categorization of failure stages within the benchmark lifecycle."""
    NONE = "NONE"
    FAULT_INJECTION_FAILURE = "FAULT_INJECTION_FAILURE"
    INCIDENT_GENERATION_FAILURE = "INCIDENT_GENERATION_FAILURE"
    TELEMETRY_COLLECTION_FAILURE = "TELEMETRY_COLLECTION_FAILURE"
    GEMINI_API_FAILURE = "GEMINI_API_FAILURE"
    AGENT_DIAGNOSIS_FAILURE = "AGENT_DIAGNOSIS_FAILURE"
    EVALUATOR_FAILURE = "EVALUATOR_FAILURE"


class EvidenceQualityMetrics(BaseModel):
    """Metrics tracking the grounding, validity, and truthfulness of cited evidence."""
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    validated_evidence_count: int = Field(0, description="Count of cited evidence IDs verified against real telemetry")
    fabricated_evidence_count: int = Field(0, description="Count of hallucinated or fabricated evidence IDs")
    failed_checks_cited_count: int = Field(0, description="Count of failed/unavailable checks cited as supporting evidence")
    validation_passed: bool = Field(True, description="Whether all evidence validation checks passed")
    validation_flags: List[str] = Field(default_factory=list, description="Validation warnings or flags")
    evidence_coverage: float = Field(0.0, description="Fraction of expected telemetry signatures detected")


class DiagnosticEfficiencyMetrics(BaseModel):
    """Metrics measuring the cost, turns, and efficiency of the diagnostic investigation."""
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    turns_count: int = Field(1, description="Number of reasoning turns executed")
    tool_calls_count: int = Field(0, description="Total diagnostic tools invoked")
    failed_checks_count: int = Field(0, description="Number of diagnostic checks that failed or returned unavailable")
    repeated_tool_calls_count: int = Field(0, description="Number of redundant identical tool invocations")
    useful_observations_count: int = Field(0, description="Number of successful, informative observations gathered")
    duration_ms: Optional[float] = Field(None, description="Elapsed wall-clock investigation duration in milliseconds")


class RCAScorecard(BaseModel):
    """Evaluation scorecard comparing RCA agent prediction against Ground Truth."""
    model_config = ConfigDict(extra="allow", populate_by_name=True)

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

    # Enhanced Phase 8 evaluation metrics
    correctness: DiagnosisCorrectness = Field(
        DiagnosisCorrectness.CORRECT,
        description="Structured correctness category: CORRECT, PARTIAL, INCORRECT, or INCONCLUSIVE",
    )
    confidence: Optional[str] = Field(None, description="Agent's reported confidence level (HIGH, MEDIUM, LOW)")
    confidence_justification: Optional[str] = Field(None, description="Agent's justification for its confidence rating")
    confidence_calibrated: bool = Field(False, description="Whether reported confidence aligns with actual correctness")
    high_confidence_and_correct: bool = Field(False, description="True if confidence is HIGH and root cause is CORRECT")
    evidence_quality: Optional[EvidenceQualityMetrics] = Field(None, description="Detailed evidence grounding metrics")
    diagnostic_efficiency: Optional[DiagnosticEfficiencyMetrics] = Field(None, description="Diagnostic efficiency metrics")
    failure_stage: FailureStage = Field(FailureStage.NONE, description="Failure stage if any component failed")
    error_message: Optional[str] = Field(None, description="Error detail if an infrastructure or execution failure occurred")


def _matches_causal_observation(record: Dict[str, Any], rule: Dict[str, Any]) -> bool:
    for field, expected in rule.items():
        if field == "value_above":
            value = record.get("value")
            if type(value) not in (int, float) or not math.isfinite(value) or value <= expected:
                return False
            continue
        observed = record.get(field)
        if isinstance(expected, dict):
            if not isinstance(observed, dict) or any(
                observed.get(key) != value for key, value in expected.items()
            ):
                return False
        elif observed != expected:
            return False
    return True


SERVICE_ALIASES = {
    "payments": "payments-service",
    "orders": "orders-service",
    "notification": "notification-service",
    "notifications": "notification-service",
    "notification-worker": "notification-service",
}


def evaluate_rca_prediction(
    prediction: Union[Dict[str, Any], Any],
    ground_truth: ScenarioGroundTruth,
    duration_ms: Optional[float] = None,
    failure_stage: FailureStage = FailureStage.NONE,
    error_message: Optional[str] = None,
    *,
    observed_evidence: Optional[List[Dict[str, Any]]] = None,
) -> RCAScorecard:
    """
    Evaluate and score an RCA agent's diagnosis against known scenario Ground Truth.

    Distinguishes:
    - CORRECT: Correct target service and matching causal mechanism.
    - PARTIAL: Correct service or general failure domain, but incomplete causal explanation.
    - INCORRECT: Wrong service or wrong root cause mechanism.
    - INCONCLUSIVE: Unknown cause or insufficient cited evidence to support the diagnosis.

    Pass evidence from the telemetry snapshot separately from the agent's response. For scenarios
    with a causal evidence rule, agent claims and evidence IDs alone cannot satisfy the rule.

    Also calculates:
    - Evidence quality and grounding validation.
    - Confidence calibration (e.g. is HIGH confidence justified?).
    - Diagnostic efficiency (turns, tool calls, repeated checks).
    """
    if failure_stage != FailureStage.NONE:
        return RCAScorecard(
            scenario_id=ground_truth.scenario_id,
            target_service=ground_truth.affected_service,
            predicted_service=None,
            service_match=False,
            expected_root_cause=ground_truth.expected_root_cause,
            predicted_root_cause=None,
            root_cause_keyword_match=False,
            evidence_coverage=0.0,
            passed=False,
            correctness=DiagnosisCorrectness.INCONCLUSIVE,
            failure_stage=failure_stage,
            error_message=error_message,
            notes=f"Benchmark execution stopped at failure stage: {failure_stage.value}",
        )

    # 1. Normalize prediction object (supports dict, InvestigationResult, or StructuredInvestigationOutput)
    pred_dict: Dict[str, Any] = {}
    validation_summary = None
    investigation_trace = []
    iterations_count = 1

    if hasattr(prediction, "model_dump"):
        pred_dict = prediction.model_dump()
        validation_summary = getattr(prediction, "validation", None)
        investigation_trace = getattr(prediction, "investigation_trace", []) or []
        iterations_count = getattr(prediction, "iterations_count", len(investigation_trace) or 1)
        if getattr(prediction, "investigation", None):
            inv = prediction.investigation
            pred_dict.update({
                "predicted_root_cause": inv.suspected_root_cause,
                "confidence": getattr(inv.confidence, "value", str(inv.confidence)),
                "confidence_justification": inv.confidence_justification,
                "supporting_evidence_ids": inv.supporting_evidence_ids,
                "supporting_evidence": inv.supporting_evidence,
            })
    elif isinstance(prediction, dict):
        pred_dict = dict(prediction)
        validation_summary = pred_dict.get("validation")
        investigation_trace = pred_dict.get("investigation_trace") or []
        iterations_count = pred_dict.get("iterations_count", len(investigation_trace) or 1)
        if "investigation" in pred_dict and isinstance(pred_dict["investigation"], dict):
            inv = pred_dict["investigation"]
            pred_dict["predicted_root_cause"] = inv.get("suspected_root_cause")
            pred_dict["confidence"] = inv.get("confidence")
            pred_dict["confidence_justification"] = inv.get("confidence_justification")
            pred_dict["supporting_evidence_ids"] = inv.get("supporting_evidence_ids")
            pred_dict["supporting_evidence"] = inv.get("supporting_evidence")

    # 2. Extract fields
    pred_svc = (
        pred_dict.get("predicted_service")
        or pred_dict.get("service")
        or ""
    ).lower().strip()

    pred_rc = (
        pred_dict.get("predicted_root_cause")
        or pred_dict.get("root_cause")
        or pred_dict.get("suspected_root_cause")
        or ""
    ).lower().strip()
    expected_rc = ground_truth.expected_root_cause.lower().strip()

    # If service wasn't explicitly provided, infer from root cause text or incident lookup
    if not pred_svc and pred_rc:
        for svc_token in ("payments-service", "orders-service", "notification-service", "notification-worker", "payments", "orders", "notification"):
            if svc_token in pred_rc:
                pred_svc = "notification-service" if svc_token in ("notification-worker", "notification") else svc_token
                break

    if not pred_svc and pred_dict.get("incident_id"):
        try:
            from app.db.repository import get_incident_by_id
            inc = get_incident_by_id(pred_dict["incident_id"])
            if inc and inc.get("service"):
                pred_svc = inc["service"].lower().strip()
        except Exception:
            pass

    target_svc = ground_truth.affected_service.lower().strip()
    service_match = bool(pred_svc) and SERVICE_ALIASES.get(pred_svc, pred_svc) == SERVICE_ALIASES.get(target_svc, target_svc)

    raw_conf = pred_dict.get("confidence")
    confidence_str = (
        raw_conf.value if hasattr(raw_conf, "value") else str(raw_conf or "")
    ).upper().strip()
    confidence_justification = pred_dict.get("confidence_justification")

    # 3. Check for inconclusive diagnosis
    inconclusive_phrases = [
        "inconclusive",
        "unknown",
        "cannot determine",
        "unable to determine",
        "unable to diagnose",
        "insufficient evidence",
        "scarce evidence",
        "not enough evidence",
        "cannot identify",
        "uncertain",
    ]
    is_explicitly_inconclusive = not pred_rc or any(p in pred_rc for p in inconclusive_phrases)

    # 4. Keyword and causal concept matching
    metadata = ground_truth.metadata or {}
    required_keywords = [k.lower() for k in metadata.get("required_keywords", [])]
    partial_keywords = [k.lower() for k in metadata.get("partial_keywords", [])]
    # Explicit statements about restored health belong to recovery, not the fault.
    causal_clauses = [
        clause for clause in re.split(r"[.!?;]", pred_rc)
        if not re.search(r"\b(?:after recovery|after restoration|once restored|now)\b", clause)
    ]
    contradicted_cause = any(
        re.search(pattern, clause)
        for pattern in metadata.get("contradicted_cause_patterns", [])
        for clause in causal_clauses
    )

    # Token overlap check (ignoring short tokens and service names)
    svc_tokens = set(target_svc.replace("-", " ").replace("_", " ").split())
    key_words = [
        w for w in expected_rc.replace("-", " ").replace("/", " ").split()
        if len(w) > 4 and w not in svc_tokens
    ]
    matched_words = [w for w in key_words if w in pred_rc]
    keyword_match = len(matched_words) >= min(2, len(key_words)) if key_words else False

    causal_rules = metadata.get("causal_evidence") or []
    if isinstance(causal_rules, dict):
        causal_rules = [causal_rules]
    cited_ids = set(pred_dict.get("supporting_evidence_ids") or [])
    for citation in pred_dict.get("supporting_evidence") or []:
        citation_id = citation.get("evidence_id") if isinstance(citation, dict) else getattr(citation, "evidence_id", None)
        if citation_id:
            cited_ids.add(citation_id)
    validation_failed = (
        validation_summary.get("is_valid") is False if isinstance(validation_summary, dict)
        else getattr(validation_summary, "is_valid", None) is False
    )
    causal_support = bool(causal_rules) and not validation_failed and any(
        record.get("evidence_id") in cited_ids
        and (record.get("metadata") or {}).get("success") is not False
        and any(_matches_causal_observation(record, rule) for rule in causal_rules)
        for record in observed_evidence or []
    )
    missing_causal_support = False

    # 5. Determine correctness
    if is_explicitly_inconclusive:
        correctness = DiagnosisCorrectness.INCONCLUSIVE
    elif not service_match:
        correctness = DiagnosisCorrectness.INCORRECT
    elif contradicted_cause:
        correctness = DiagnosisCorrectness.INCORRECT
    else:
        # Service matches: evaluate root cause causality
        if required_keywords:
            req_matched = [kw for kw in required_keywords if kw in pred_rc]
            has_required_match = len(req_matched) == len(required_keywords)
        else:
            has_required_match = keyword_match

        if has_required_match and causal_rules and not causal_support:
            correctness = DiagnosisCorrectness.INCONCLUSIVE
            missing_causal_support = True
        elif has_required_match and not all(term in pred_rc for term in metadata.get("causal_claim_keywords", [])):
            correctness = DiagnosisCorrectness.PARTIAL
        elif has_required_match:
            correctness = DiagnosisCorrectness.CORRECT
        else:
            # Check for partial correctness
            has_partial = any(pk in pred_rc for pk in partial_keywords) if partial_keywords else len(matched_words) >= 1
            if has_partial:
                correctness = DiagnosisCorrectness.PARTIAL
            else:
                correctness = DiagnosisCorrectness.INCORRECT

    # 6. Check evidence coverage
    identified_evidence = (
        pred_dict.get("identified_evidence")
        or pred_dict.get("supporting_evidence_ids")
        or []
    )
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

    passed = correctness == DiagnosisCorrectness.CORRECT

    # 7. Confidence calibration check
    high_confidence_and_correct = (confidence_str == "HIGH" and correctness == DiagnosisCorrectness.CORRECT)
    if correctness == DiagnosisCorrectness.INCONCLUSIVE:
        confidence_calibrated = confidence_str == "LOW"
    elif confidence_str == "HIGH":
        confidence_calibrated = (correctness == DiagnosisCorrectness.CORRECT)
    elif confidence_str in ("MEDIUM", "LOW"):
        # Moderate/Low confidence is calibrated if diagnosis was not a confident wrong answer
        confidence_calibrated = correctness in (DiagnosisCorrectness.CORRECT, DiagnosisCorrectness.PARTIAL)
    else:
        confidence_calibrated = False

    # 8. Evidence quality metrics
    val_flags: List[str] = []
    val_passed = True
    val_count = 0
    fab_count = 0
    failed_checks_cited = 0

    if validation_summary:
        val_passed = getattr(validation_summary, "is_valid", True)
        if isinstance(validation_summary, dict):
            val_passed = validation_summary.get("is_valid", True)
            val_flags = validation_summary.get("flags", [])
            val_count = validation_summary.get("validated_evidence_count", 0)
            fab_count = validation_summary.get("fabricated_evidence_count", 0)
        else:
            val_flags = getattr(validation_summary, "flags", [])
            val_count = getattr(validation_summary, "validated_evidence_count", 0)
            fab_count = getattr(validation_summary, "fabricated_evidence_count", 0)

        for f in val_flags:
            if "FAILED_CHECK_AS_SUPPORTING_EVIDENCE" in f:
                failed_checks_cited += 1

    evidence_quality = EvidenceQualityMetrics(
        validated_evidence_count=val_count,
        fabricated_evidence_count=fab_count,
        failed_checks_cited_count=failed_checks_cited,
        validation_passed=val_passed,
        validation_flags=val_flags,
        evidence_coverage=round(coverage, 2),
    )

    # 9. Diagnostic efficiency metrics
    tool_calls_count = 0
    failed_checks_count = 0
    repeated_tool_calls_count = 0
    useful_observations_count = 0
    seen_tool_calls = set()

    for step in investigation_trace:
        tc = getattr(step, "tool_call", None) if not isinstance(step, dict) else step.get("tool_call")
        obs = getattr(step, "observation", None) if not isinstance(step, dict) else (step.get("observation") or step.get("diagnostic_observation"))
        if tc:
            tool_calls_count += 1
            tname = getattr(tc, "tool_name", "") if not isinstance(tc, dict) else tc.get("tool_name", "")
            targs = getattr(tc, "arguments", {}) if not isinstance(tc, dict) else tc.get("arguments", {})
            try:
                call_sig = (tname, json.dumps(targs, sort_keys=True))
            except Exception:
                call_sig = (tname, str(targs))

            if call_sig in seen_tool_calls:
                repeated_tool_calls_count += 1
            else:
                seen_tool_calls.add(call_sig)

        if obs:
            obs_success = getattr(obs, "success", True) if not isinstance(obs, dict) else obs.get("success", True)
            if obs_success:
                useful_observations_count += 1
            else:
                failed_checks_count += 1

    diagnostic_efficiency = DiagnosticEfficiencyMetrics(
        turns_count=iterations_count,
        tool_calls_count=tool_calls_count,
        failed_checks_count=failed_checks_count,
        repeated_tool_calls_count=repeated_tool_calls_count,
        useful_observations_count=useful_observations_count,
        duration_ms=duration_ms,
    )

    notes = (
        f"Correctness: {correctness.value}. "
        f"Matched {len(matched_words)}/{len(key_words)} key concepts. "
        f"Confidence: {confidence_str or 'N/A'} (Calibrated: {confidence_calibrated})."
    )
    if missing_causal_support:
        notes += " No cited observation established the scenario's causal mechanism."
    if contradicted_cause:
        notes += " The diagnosis explicitly contradicts the scenario's causal mechanism."

    return RCAScorecard(
        scenario_id=ground_truth.scenario_id,
        target_service=ground_truth.affected_service,
        predicted_service=pred_dict.get("predicted_service") or pred_dict.get("service"),
        service_match=service_match,
        expected_root_cause=ground_truth.expected_root_cause,
        predicted_root_cause=pred_dict.get("predicted_root_cause") or pred_dict.get("root_cause") or pred_dict.get("suspected_root_cause"),
        root_cause_keyword_match=keyword_match,
        evidence_coverage=round(coverage, 2),
        passed=passed,
        notes=notes,
        correctness=correctness,
        confidence=confidence_str or None,
        confidence_justification=confidence_justification,
        confidence_calibrated=confidence_calibrated,
        high_confidence_and_correct=high_confidence_and_correct,
        evidence_quality=evidence_quality,
        diagnostic_efficiency=diagnostic_efficiency,
        failure_stage=failure_stage,
        error_message=error_message,
    )
