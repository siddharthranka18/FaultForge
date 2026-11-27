import json
from typing import Any, Dict, List
from app.evaluation.context_builder import (
    verify_rca_context_isolation,
    FORBIDDEN_GROUND_TRUTH_KEYS,
)
from app.investigation.exceptions import GroundTruthLeakageError


CAUSAL_DIAGNOSIS_INSTRUCTION = (
    "Treat alert names, elevated failure counts or rates, and latency spikes as observed symptoms. "
    "Identify a cause only when a specific observation supports a mechanism that explains the symptom. "
    "If evidence does not establish a cause, set suspected_root_cause to 'INCONCLUSIVE' and confidence to 'LOW'. "
    "For payment failures, a positive payment_gateway_503_responses_1m observation shows the payment service received HTTP 503 responses from its gateway. "
    "Cite that observation if it supports the diagnosis. A zero count or absent series cannot support a gateway failure claim. "
    "If payment failures and a healthy database are the only evidence, return INCONCLUSIVE with LOW confidence and list gateway and application errors as hypotheses. "
    "For PaymentDatabaseUnreachable, check payments-service /health/db and cite its actual HTTP 503 response with database_status='unreachable'. "
    "If the HTTP probe never reaches the service, report that gap separately from database connectivity. "
    "For excessive notification retries, a positive notification_provider_429_responses_1m observation shows the worker received HTTP 429 from its provider. "
    "Cite it to support provider throttling. A retry spike alone cannot identify provider rate limiting. "
    "For orders, cite positive orders_db_connection_rejections_1m for PostgreSQL connection exhaustion or positive orders_processing_timeouts_1m for an orders processing deadline. "
    "For notification worker unavailability, cite notification_worker_heartbeat_up=0 and describe any waiting jobs separately. A missing heartbeat does not identify why the process stopped. "
    "The notification-service HTTP API and the notification consumer are separate processes. A healthy notification /health response establishes only API liveness. "
    "For a growing notification backlog with a recent worker heartbeat, a positive notification_processing_delay_seconds_1m observation supports slow job processing. Cite the delay observation and distinguish it from provider errors. "
    "Describe the observed symptoms in confidence_justification and identify missing checks in missing_evidence.\n"
)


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
    "5. HONEST UNCERTAINTY & CALIBRATED CONFIDENCE: If the available evidence is incomplete, scarce, or key telemetry checks were unavailable/failed, "
    "explicitly list the missing data in 'missing_evidence' and calibrate your confidence level (LOW or MEDIUM) with a transparent justification. "
    "High request latency alone does NOT prove a database root cause with HIGH confidence without direct component corroboration.\n"
    f"{CAUSAL_DIAGNOSIS_INSTRUCTION}"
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
    "2. MANDATORY NON-EMPTY TOOL ARGUMENTS:\n"
    "   You MUST ALWAYS provide explicit, required arguments in 'arguments'. NEVER call a tool with empty arguments `{}`:\n"
    "   - check_service_health: MUST provide 'service_name' (e.g. 'payments-service', 'orders-service', 'notification-service') and 'endpoint' ('/health' or '/health/db').\n"
    "   - check_service_alerts: MUST provide 'service_name' (e.g. 'payments-service', 'orders-service', 'notification-service').\n"
    "   - query_prometheus_metric: MUST provide a PromQL 'query' using actual metric names, such as rate(payment_failures_total[1m]).\n"
    "3. ZERO REMEDIATION AUTHORITY: You must NEVER attempt or request remediation actions (e.g. restart, reboot, delete, rollback, scale, patch). "
    "Remediation is outside your authorization and will be strictly blocked.\n"
    "4. ZERO SHELL ACCESS: You do NOT have shell or command execution access (e.g. bash, sh, powershell, exec). "
    "Any attempt to invoke shell commands is a critical security violation.\n"
    "5. EVIDENCE-DRIVEN DIAGNOSTIC TOOL SELECTION & COMPETING HYPOTHESES:\n"
    "   - Maintain explicit competing hypotheses in 'revised_hypotheses' whenever available evidence does not uniquely establish a root cause.\n"
    "   - Avoid redundant checks: If an alert is already in the incident details (e.g. HighPaymentFailureRate), checking check_service_alerts for that same service is redundant.\n"
    "   - Use query_prometheus_metric to inspect discriminating observations such as failures per second, or scrape reachability via up{job=\"payments-service\"}.\n"
    "   - In your 'thought', explain what observation would best distinguish between your competing hypotheses, and pick the tool/arguments targeted to test that observation.\n"
    "   - Turn Budget Efficiency: Prefer a relevant, untested diagnostic check over repeating an identical check. Do not waste turns on redundant checks.\n"
    "6. HEALTH TOOL ENDPOINT SELECTION:\n"
    "   - Use endpoint='/health' for general service process liveness.\n"
    "   - Use endpoint='/health/db' when database connectivity, connection pool exhaustion, or database degradation is an unresolved hypothesis.\n"
    "   - Never claim that a healthy '/health' endpoint proves its database, downstream dependencies, or overall request path is healthy.\n"
    "7. PROBE FAILURES VS SERVICE HEALTH:\n"
    "   - A failed diagnostic probe (e.g. probe_connection_failed, connection_refused, read_timeout) indicates probe reachability/configuration failure, NOT proof of service process crashing or root cause.\n"
    "   - Treat unavailable queries and empty metric results as missing evidence. An empty result alone cannot distinguish an unknown metric, unmatched labels, or absent samples.\n"
    "   - The up metric uses the job label. A value of 1 means the scrape succeeded, and 0 means it failed. Neither value establishes dependency health or a causal root cause.\n"
    "   - Never cite a failed probe or connection_refused as supporting evidence for a root cause. Check the target's scrape reachability or report the limitation in 'missing_evidence'.\n"
    "8. CALIBRATED CONFIDENCE:\n"
    "   - Calibrate final confidence strictly to the collected evidence:\n"
    "     * HIGH: Direct, unambiguous corroborating evidence (e.g. active 503 DB health probe response or specific metric spike) AND competing hypotheses ruled out.\n"
    "     * MEDIUM: Corroborating evidence exists, but key checks were unavailable, or alternative hypotheses remain plausible, or only indirect evidence exists.\n"
    "     * LOW: Inconclusive, scarce, or conflicting evidence; multiple plausible root causes viable.\n"
    "   - High request latency alone does NOT prove a database root cause or justify HIGH confidence without direct database corroboration (such as /health/db).\n"
    "9. FACT GROUNDING: In your final RCA, all claims and supporting evidence IDs MUST reference either the initial incident evidence "
    "or successful diagnostic tool observations gathered during this investigation, citing their exact observed values.\n"
    "10. HONEST UNCERTAINTY: If telemetry is missing, failed, or conflicting, list it transparently in 'missing_evidence' and adjust confidence accordingly.\n"
    f"{CAUSAL_DIAGNOSIS_INSTRUCTION}"
    "11. FORMAT: Respond with structured JSON matching the requested DiagnosticTurnDecision schema."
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
    completed_checks = []
    for step in trace:
        step_dict = {
            "turn": getattr(step, "turn", 1),
            "thought": getattr(step, "thought", ""),
            "action": getattr(step, "action", ""),
        }
        tc = getattr(step, "tool_call", None)
        obs = getattr(step, "observation", None)
        if tc:
            tname = getattr(tc, "tool_name", "")
            raw_args = getattr(tc, "arguments", {})
            if hasattr(raw_args, "to_dict"):
                args = raw_args.to_dict()
            elif hasattr(raw_args, "model_dump"):
                args = raw_args.model_dump(exclude_none=True)
            elif isinstance(raw_args, dict):
                args = raw_args
            else:
                args = dict(raw_args or {})
            step_dict["tool_call"] = {
                "tool_name": tname,
                "arguments": args,
            }
            succ = getattr(obs, "success", None) if obs else None
            completed_checks.append({
                "turn": getattr(step, "turn", 1),
                "tool_name": tname,
                "arguments": args,
                "success": succ,
                "status": getattr(obs.result, "get", lambda k, d=None: None)("status") if obs and isinstance(obs.result, dict) else None,
            })
        if obs:
            obs_dict = {
                "evidence_id": getattr(obs, "evidence_id", ""),
                "tool_name": getattr(obs, "tool_name", ""),
                "success": getattr(obs, "success", True),
                "observed_value": getattr(obs, "observed_value", None),
                "result": getattr(obs, "result", {}),
            }
            if getattr(obs, "error", None):
                obs_dict["error"] = obs.error
            step_dict["diagnostic_observation"] = obs_dict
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
    remaining_turns = max(0, max_turns - current_turn)

    prompt_data = {
        "turn_info": {
            "current_turn": current_turn,
            "max_turns": max_turns,
            "remaining_turns_after_this": remaining_turns,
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
        "completed_checks": completed_checks,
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

    example_svc = service or "payments-service"
    example_job = "notification-service" if example_svc == "notification-worker" else example_svc
    example_query = f"up{{job={json.dumps(example_job)}}}"
    turn_instructions = (
        f"You are on diagnostic turn {current_turn} of {max_turns} ({remaining_turns} turn(s) remaining after this turn).\n"
    )
    if is_last_turn:
        turn_instructions += (
            "NOTICE: You have reached the maximum allowed diagnostic turns. "
            "You MUST set action='finalize' and supply the complete 'final_investigation' "
            "grounded in the accumulated evidence above. "
            "Calibrate your confidence level (HIGH, MEDIUM, or LOW) to the evidence actually collected. "
            "Do NOT assign HIGH confidence based solely on latency without direct component corroboration. "
            "Explicitly list any failed, unavailable, or unperformed checks in 'missing_evidence'.\n"
        )
    else:
        turn_instructions += (
            "You may either:\n"
            "  A) Set action='execute_tool' and provide 'tool_call' with 'tool_name' and NON-EMPTY 'arguments' object:\n"
            "     - MANDATORY: tool_call.arguments MUST NOT be empty. You must supply required arguments for the tool.\n"
            "     - Maintain explicit competing hypotheses in 'revised_hypotheses' when evidence is still ambiguous.\n"
            "     - In 'thought', explain what observation would best distinguish between those competing hypotheses, and pick the tool/arguments to test it.\n"
            "     - Prefer a relevant, untested diagnostic check (such as query_prometheus_metric) over redundant alert checks.\n"
            "     - If database degradation or connection exhaustion is a plausible hypothesis, check endpoint='/health/db' rather than '/health'.\n"
            "     - If a probe connection failed, check scrape reachability without treating the failed probe as proof of a process crash.\n"
            f"     Example: tool_call={{'tool_name': 'check_service_health', 'arguments': {{'service_name': '{example_svc}', 'endpoint': '/health/db'}}}}\n"
            f"     Example: tool_call={{'tool_name': 'query_prometheus_metric', 'arguments': {{'query': '{example_query}'}}}}\n"
            f"     Example: tool_call={{'tool_name': 'check_service_alerts', 'arguments': {{'service_name': '{example_svc}'}}}}\n"
            "  B) If you have gathered sufficient evidence to establish the root cause with confidence, set action='finalize' and supply 'final_investigation'.\n"
        )

    prompt = (
        f"### ITERATIVE DIAGNOSTIC INVESTIGATION (TURN {current_turn}/{max_turns}):\n"
        f"{turn_instructions}\n"
        f"### INVESTIGATION CONTEXT:\n"
        f"{serialized_data}\n"
    )

    return prompt
