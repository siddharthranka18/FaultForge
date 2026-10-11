import json
from typing import Any, Dict, List
from app.evaluation.context_builder import (
    verify_rca_context_isolation,
    FORBIDDEN_GROUND_TRUTH_KEYS,
)
from app.investigation.exceptions import GroundTruthLeakageError


SYSTEM_INSTRUCTION = (
    "You are FaultForge's Autonomous Site Reliability Engineering (SRE) Investigation Specialist. "
    "Your objective is to conduct a rigorous root-cause analysis based strictly on observed telemetry.\n\n"
    "CRITICAL OPERATIONAL RULES:\n"
    "1. FACT GROUNDING: Every claim you make about the environment must be directly anchored in the provided observed evidence.\n"
    "2. EVIDENCE TRACEABILITY: You must NEVER fabricate or invent evidence IDs, metric names, or telemetry values. "
    "Any evidence cited in supporting_evidence_ids or supporting_evidence must reference an exact evidence_id from the supplied context "
    "with its true observed value.\n"
    "3. SEPARATION OF CONCERNS:\n"
    "   - Observed facts: Telemetry evidence and correlated alerts that actually occurred.\n"
    "   - Inferred hypotheses: Your suspected root cause and alternative hypotheses.\n"
    "   - Recommendations: Forward-looking diagnostic steps to verify or falsify hypotheses.\n"
    "4. NO EXECUTION CLAIMS: You are an autonomous investigator providing diagnostic recommendations. "
    "You MUST NOT claim that you have executed actions, restarted services, applied patches, or modified configurations. "
    "State actions as recommendations (e.g. 'Inspect Postgres active connection count with pg_stat_activity', NOT 'I restarted the service').\n"
    "5. HONEST UNCERTAINTY: If the available evidence is incomplete or insufficient, explicitly list the missing data in 'missing_evidence' "
    "and adjust your confidence level (LOW or MEDIUM) with a transparent justification.\n"
    "6. FORMAT: Respond with structured JSON matching the requested schema."
)


def build_investigation_prompt(context: Dict[str, Any]) -> str:
    """
    Format the observed incident details and telemetry evidence into an LLM prompt.
    Enforces ground-truth isolation structurally before returning.
    """
    # 1. Structural isolation verification
    try:
        verify_rca_context_isolation(context)
    except Exception as exc:
        raise GroundTruthLeakageError(f"Context isolation check failed: {exc}") from exc

    # 2. Extract allowed operational fields only
    incident_id = context.get("incident_id")
    service = context.get("service")
    alert_name = context.get("alert_name")
    severity = context.get("severity")
    title = context.get("title")
    description = context.get("description")
    status = context.get("status")
    occurrences = context.get("occurrences", 1)
    detected_at = context.get("detected_at")
    last_seen_at = context.get("last_seen_at")
    observed_evidence: List[Dict[str, Any]] = context.get("observed_evidence") or []

    # 3. Format observed evidence compactly and unambiguously
    formatted_evidence = []
    for item in observed_evidence:
        if not isinstance(item, dict):
            continue
        formatted_evidence.append({
            "evidence_id": item.get("evidence_id"),
            "evidence_type": item.get("evidence_type"),
            "source": item.get("source"),
            "name": item.get("name"),
            "observed_value": item.get("value"),
            "timestamp": str(item.get("timestamp")) if item.get("timestamp") else None,
            "metadata": item.get("metadata") or item.get("labels") or {},
            "description": item.get("description"),
        })

    prompt_data = {
        "incident_details": {
            "incident_id": incident_id,
            "affected_service": service,
            "alert_name": alert_name,
            "severity": severity,
            "title": title,
            "description": description,
            "status": status,
            "occurrences": occurrences,
            "detected_at": detected_at,
            "last_seen_at": last_seen_at,
        },
        "observed_telemetry_evidence": formatted_evidence,
        "evidence_count": len(formatted_evidence),
    }

    serialized_data = json.dumps(prompt_data, indent=2)

    # 4. Extra verification: assert no forbidden ground truth keys exist in serialized prompt
    for forbidden_key in FORBIDDEN_GROUND_TRUTH_KEYS:
        if f'"{forbidden_key}"' in serialized_data:
            raise GroundTruthLeakageError(
                f"Prompt construction violation: forbidden key '{forbidden_key}' detected in prompt payload!"
            )

    prompt = (
        f"Analyze the following operational incident and its observed telemetry evidence.\n\n"
        f"### OBSERVED INCIDENT DATA:\n"
        f"{serialized_data}\n\n"
        f"### INVESTIGATION TASK:\n"
        f"1. Determine the suspected root cause for incident '{incident_id}' based strictly on the observed telemetry above.\n"
        f"2. Reference only existing evidence IDs and their actual observed values in supporting_evidence.\n"
        f"3. Provide plausible alternative hypotheses that were considered.\n"
        f"4. Assess your confidence level (HIGH, MEDIUM, or LOW) and explain your reasoning.\n"
        f"5. Explicitly list any missing telemetry, logs, or unobserved metrics in missing_evidence.\n"
        f"6. Recommend the next diagnostic verification step (do NOT claim to have executed any action).\n"
    )

    return prompt
