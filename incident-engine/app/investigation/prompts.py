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


AGENT_SYSTEM_INSTRUCTION = (
    "You are FaultForge's Autonomous Site Reliability Engineering (SRE) Iterative Diagnostic Agent.\n"
    "Your objective is to investigate operational incidents through iterative, read-only diagnostic checks, "
    "inspect the resulting telemetry evidence, revise your candidate hypotheses, and establish a grounded Root Cause Analysis (RCA).\n\n"
    "CRITICAL SAFETY & OPERATIONAL BOUNDARIES:\n"
    "1. RESTRICTED READ-ONLY TOOLS ONLY:\n"
    "   You may ONLY execute diagnostic tools from the permitted whitelist:\n"
    "   - query_prometheus_metric(query: str): Read-only PromQL query against Prometheus metrics\n"
    "   - check_service_health(service_name: str, endpoint: str): Read-only HTTP GET to /health or /health/db\n"
    "   - check_service_alerts(service_name: str): Read-only inspection of active alerts for a service\n"
    "2. ZERO REMEDIATION AUTHORITY: You must NEVER attempt or request remediation actions (e.g. restart, reboot, delete, rollback, scale, patch). "
    "Remediation is outside your authorization and will be strictly blocked.\n"
    "3. ZERO SHELL ACCESS: You do NOT have shell or command execution access (e.g. bash, sh, powershell, exec). "
    "Any attempt to invoke shell commands is a critical security violation.\n"
    "4. ITERATIVE REASONING & HYPOTHESIS REVISION:\n"
    "   - In each turn, analyze currently accumulated evidence.\n"
    "   - If uncertainty remains or key telemetry is missing, perform a restricted diagnostic check (action='execute_tool') "
    "to gather corroborating or falsifying evidence.\n"
    "   - Inspect previous diagnostic results and update/revise your hypotheses in 'revised_hypotheses'.\n"
    "   - When confident or when maximum turns are reached, finalize your investigation (action='finalize') with a complete 'final_investigation'.\n"
    "5. FACT GROUNDING: In your final RCA, all claims and supporting evidence IDs MUST reference either the initial incident evidence "
    "or the diagnostic tool observations gathered during this investigation, citing their exact observed values.\n"
    "6. HONEST UNCERTAINTY: If telemetry is missing or conflicting, state it transparently in 'missing_evidence' and adjust confidence accordingly.\n"
    "7. FORMAT: Respond with structured JSON matching the requested DiagnosticTurnDecision schema."
)


def build_iterative_turn_prompt(
    context: Dict[str, Any],
    trace: List[Any],
    available_tools: List[Dict[str, Any]],
    current_turn: int,
    max_turns: int,
    accumulated_evidence: List[Dict[str, Any]],
) -> str:
    """
    Construct a structured prompt for a single turn in the iterative investigation loop.
    Enforces ground-truth isolation structurally and provides full diagnostic context.
    """
    # 1. Structural isolation verification
    try:
        verify_rca_context_isolation(context)
    except Exception as exc:
        raise GroundTruthLeakageError(f"Context isolation check failed: {exc}") from exc

    incident_id = context.get("incident_id")
    service = context.get("service")
    alert_name = context.get("alert_name")
    severity = context.get("severity")
    description = context.get("description")

    # Format trace history so the agent sees its past actions and observations
    trace_history = []
    for step in trace:
        step_dict = {
            "turn": getattr(step, "turn", 1),
            "thought": getattr(step, "thought", ""),
            "action": getattr(step, "action", ""),
        }
        if getattr(step, "tool_call", None):
            tc = step.tool_call
            step_dict["tool_call"] = {
                "tool_name": getattr(tc, "tool_name", ""),
                "arguments": getattr(tc, "arguments", {}),
            }
        if getattr(step, "observation", None):
            obs = step.observation
            step_dict["diagnostic_observation"] = {
                "evidence_id": getattr(obs, "evidence_id", ""),
                "tool_name": getattr(obs, "tool_name", ""),
                "success": getattr(obs, "success", True),
                "observed_value": getattr(obs, "observed_value", None),
                "result": getattr(obs, "result", {}),
            }
        if getattr(step, "revised_hypotheses", None):
            step_dict["revised_hypotheses"] = getattr(step, "revised_hypotheses", [])
        trace_history.append(step_dict)

    # Format accumulated evidence (initial evidence + diagnostic observations)
    formatted_evidence = []
    for item in accumulated_evidence:
        if isinstance(item, dict):
            formatted_evidence.append({
                "evidence_id": item.get("evidence_id"),
                "evidence_type": item.get("evidence_type"),
                "source": item.get("source"),
                "name": item.get("name"),
                "observed_value": item.get("value"),
                "description": item.get("description"),
            })

    # Available tools summary
    tools_summary = [
        {
            "name": t.get("name"),
            "description": t.get("description"),
            "parameters": t.get("parameters"),
        }
        for t in available_tools
    ]

    is_last_turn = current_turn >= max_turns

    prompt_data = {
        "turn_info": {
            "current_turn": current_turn,
            "max_turns": max_turns,
            "must_finalize_now": is_last_turn,
        },
        "incident_details": {
            "incident_id": incident_id,
            "service": service,
            "alert_name": alert_name,
            "severity": severity,
            "description": description,
        },
        "accumulated_evidence": formatted_evidence,
        "accumulated_evidence_count": len(formatted_evidence),
        "diagnostic_history": trace_history,
        "available_read_only_tools": tools_summary,
    }

    serialized_data = json.dumps(prompt_data, indent=2)

    # Structural check for ground truth leakage
    for forbidden_key in FORBIDDEN_GROUND_TRUTH_KEYS:
        if f'"{forbidden_key}"' in serialized_data:
            raise GroundTruthLeakageError(
                f"Prompt construction violation: forbidden key '{forbidden_key}' detected in prompt payload!"
            )

    turn_instructions = (
        f"You are on diagnostic turn {current_turn} of {max_turns}.\n"
    )
    if is_last_turn:
        turn_instructions += (
            "NOTICE: You have reached the maximum allowed diagnostic turns. "
            "You MUST set action='finalize' and supply the complete 'final_investigation' "
            "grounded in the accumulated evidence above.\n"
        )
    else:
        turn_instructions += (
            "You may either:\n"
            "  A) Set action='execute_tool' and provide 'tool_call' with 'tool_name' and 'arguments' object (e.g. tool_call={'tool_name': 'check_service_health', 'arguments': {'service_name': '" + str(service or "payments-service") + "', 'endpoint': '/health/db'}} or tool_call={'tool_name': 'query_prometheus_metric', 'arguments': {'query': 'payment_failure_rate'}}).\n"
            "  B) If you have sufficient evidence and high confidence, set action='finalize' and supply 'final_investigation'.\n"
        )

    prompt = (
        f"### ITERATIVE DIAGNOSTIC INVESTIGATION (TURN {current_turn}/{max_turns}):\n"
        f"{turn_instructions}\n"
        f"### INVESTIGATION CONTEXT:\n"
        f"{serialized_data}\n"
    )

    return prompt
