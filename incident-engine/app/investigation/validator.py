import re
from typing import Any, Dict, List, Optional
from app.investigation.models import (
    StructuredInvestigationOutput,
    ValidationSummary,
    ConfidenceLevel,
)
from app.investigation.exceptions import InvestigationValidationError


# Patterns indicating the agent improperly claimed to have executed an action
EXECUTION_CLAIM_PATTERNS = [
    r"\bi\s+(have\s+)?(restarted|rebooted|killed|patched|modified|scaled|executed|deployed|resolved|fixed)\b",
    r"\b(action\s+)?already\s+(taken|executed|completed|performed|applied)\b",
    r"\b(we\s+)?(have\s+)?successfully\s+(restarted|remediated|patched|fixed)\b",
    r"\b(service|container|pod)\s+(has\s+been|was)\s+(restarted|remediated)\s+by\s+me\b",
]


def is_value_consistent(actual: Any, claimed: Any) -> bool:
    """
    Check if the claimed observed value is reasonably consistent with the actual observed value.
    Supports numbers (with float tolerance), strings, booleans, and dictionaries.
    """
    if actual is None and claimed is None:
        return True
    if actual == claimed:
        return True

    # Numeric comparison with tolerance
    if isinstance(actual, (int, float)) and isinstance(claimed, (int, float)):
        return abs(float(actual) - float(claimed)) < 1e-4

    # String representation comparison
    if str(actual).strip() == str(claimed).strip():
        return True

    # Claimed value found within actual dict (e.g. actual={"p99": 1.45}, claimed=1.45 or claimed={"p99": 1.45})
    if isinstance(actual, dict):
        if isinstance(claimed, dict):
            # Check if claimed is a subset of actual
            return all(
                k in actual and is_value_consistent(actual[k], v)
                for k, v in claimed.items()
            )
        # Check if claimed value is in any of actual's values
        return any(is_value_consistent(v, claimed) for v in actual.values())

    return False


def validate_investigation_result(
    output: StructuredInvestigationOutput,
    supplied_evidence: List[Dict[str, Any]],
    expected_incident_id: Optional[str] = None,
    strict: bool = False,
) -> ValidationSummary:
    """
    Verify model output against supplied observed evidence and operational constraints.
    Detects fabricated evidence IDs, unsupported telemetry values, false execution claims,
    and unjustified confidence ratings.
    """
    flags: List[str] = []

    # 1. Incident ID verification
    if expected_incident_id and output.incident_id != expected_incident_id:
        flags.append(
            f"INCIDENT_ID_MISMATCH: Output incident_id '{output.incident_id}' does not match expected '{expected_incident_id}'"
        )

    # 2. Evidence map lookup
    evidence_map: Dict[str, Dict[str, Any]] = {}
    for item in supplied_evidence:
        if isinstance(item, dict) and item.get("evidence_id"):
            evidence_map[item["evidence_id"]] = item

    # 3. Fabricated evidence reference checks
    cited_ids = set(output.supporting_evidence_ids)
    for item in output.supporting_evidence:
        cited_ids.add(item.evidence_id)

    validated_count = 0
    fabricated_count = 0

    if not evidence_map and cited_ids:
        flags.append(
            f"FABRICATED_EVIDENCE_IN_EMPTY_CONTEXT: Output cited evidence IDs {sorted(list(cited_ids))} but zero evidence records were supplied in context"
        )
        fabricated_count += len(cited_ids)
    else:
        for eid in cited_ids:
            if eid not in evidence_map:
                flags.append(
                    f"FABRICATED_EVIDENCE_ID: Evidence ID '{eid}' was not supplied in the observed context"
                )
                fabricated_count += 1
            else:
                validated_count += 1

    # 4. Check observed telemetry values against actual evidence records
    for item in output.supporting_evidence:
        if item.evidence_id in evidence_map:
            actual_record = evidence_map[item.evidence_id]
            actual_val = actual_record.get("value")
            if not is_value_consistent(actual_val, item.observed_value):
                flags.append(
                    f"UNSUPPORTED_METRIC_VALUE: Claimed value '{item.observed_value}' for evidence ID '{item.evidence_id}' does not match actual observed telemetry '{actual_val}'"
                )

    # 5. Check for false execution claims in recommended next action
    action_text = (output.recommended_next_action or "").lower()
    for pattern in EXECUTION_CLAIM_PATTERNS:
        match = re.search(pattern, action_text, re.IGNORECASE)
        if match:
            flags.append(
                f"FALSE_EXECUTION_CLAIM: Recommended action claims execution ('{match.group(0)}') instead of recommending diagnostic verification"
            )
            break

    # 6. Check for failed checks cited as supporting evidence
    for eid in cited_ids:
        if eid in evidence_map:
            actual_record = evidence_map[eid]
            if actual_record.get("metadata", {}).get("success") is False:
                flags.append(
                    f"FAILED_CHECK_AS_SUPPORTING_EVIDENCE: Evidence ID '{eid}' is from a failed diagnostic check and cannot be cited as corroborating evidence for a root cause"
                )

    # 7. Check for unjustified confidence without evidence or with insufficient/failed evidence
    if not supplied_evidence and output.confidence == ConfidenceLevel.HIGH:
        flags.append(
            "UNJUSTIFIED_HIGH_CONFIDENCE: Confidence is rated HIGH despite zero observed telemetry evidence"
        )
    elif evidence_map and all(item.get("metadata", {}).get("success") is False for item in evidence_map.values()) and output.confidence == ConfidenceLevel.HIGH:
        flags.append(
            "UNJUSTIFIED_HIGH_CONFIDENCE: Confidence is rated HIGH despite all diagnostic checks failing or returning unavailable evidence"
        )
    elif output.confidence == ConfidenceLevel.HIGH:
        diag_checks = [
            item for item in evidence_map.values()
            if item.get("evidence_type") == "diagnostic_check"
        ]
        if diag_checks and all(item.get("metadata", {}).get("success") is False for item in diag_checks):
            flags.append(
                "UNJUSTIFIED_HIGH_CONFIDENCE: Confidence is rated HIGH despite all diagnostic checks failing or returning unavailable evidence"
            )

        db_keywords = ["database", "postgres", "postgresql"]

        root_cause_lower = output.suspected_root_cause.lower()
        if any(kw in root_cause_lower for kw in db_keywords):
            # Check if cited evidence is solely latency metrics
            cited_records = [evidence_map[eid] for eid in cited_ids if eid in evidence_map]
            is_only_latency = bool(cited_records) and all(
                "latency" in str(rec.get("name", "")).lower()
                or "latency" in str(rec.get("description", "")).lower()
                for rec in cited_records
            )
            # Verify if any cited evidence directly corroborates database state
            has_db_corroboration = any(
                "/health/db" in str(rec.get("metadata", {}).get("arguments", {}).get("endpoint", "")).lower()
                or "/health/db" in str(rec.get("description", "")).lower()
                or any(k in str(rec.get("name", "")).lower() for k in ("db", "database", "postgres"))
                or any(k in str(rec.get("description", "")).lower() for k in ("db", "database", "postgres"))
                for rec in cited_records
            )

            if is_only_latency and not has_db_corroboration:
                flags.append(
                    "UNJUSTIFIED_HIGH_CONFIDENCE: High latency alone does not establish a database root cause with HIGH confidence without direct database corroboration"
                )

    summary = ValidationSummary(
        is_valid=len(flags) == 0,
        status="VALID" if len(flags) == 0 else "FLAGGED",
        flags=flags,
        validated_evidence_count=validated_count,
        fabricated_evidence_count=fabricated_count,
    )

    if strict and not summary.is_valid:
        raise InvestigationValidationError(
            f"Investigation output validation failed: {'; '.join(flags)}",
            flags=flags,
        )

    return summary
