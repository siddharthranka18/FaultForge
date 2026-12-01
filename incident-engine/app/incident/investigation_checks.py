from math import isfinite

from app.investigation.models import DiagnosticObservation, InvestigationStep
from app.investigation.tools.health_tool import ALLOWED_HEALTH_ENDPOINTS
from app.models.postmortem import InvestigationCheck


DISPLAY_TOOLS = {"query_prometheus_metric", "check_service_health", "check_service_alerts"}
CHECK_ERRORS = {
    "invalid_arguments": "The check did not receive the required input.",
    "unknown_service": "The check could not find the requested service.",
    "probe_connection_failed": "The probe could not reach the service endpoint.",
    "timeout": "The check timed out.",
    "unavailable": "The telemetry source was unavailable.",
}


def _observation_summary(observation: DiagnosticObservation) -> tuple[str, str]:
    result = observation.result if isinstance(observation.result, dict) else {}
    outcome = result.get("status")
    if not observation.success:
        return "failed", CHECK_ERRORS.get(str(outcome), "The check could not return an observation.")

    value = observation.observed_value
    if observation.tool_name == "query_prometheus_metric":
        if outcome == "no_matches":
            return "inconclusive", "Prometheus returned no matching series."
        if isinstance(value, (int, float)) and isfinite(value):
            return "observed", f"Prometheus recorded a sample value of {value:.6g}."
    elif observation.tool_name == "check_service_alerts" and isinstance(value, int):
        return "observed", f"Prometheus reported {value} firing {'alert' if value == 1 else 'alerts'}."
    elif observation.tool_name == "check_service_health" and isinstance(value, dict):
        http_status = value.get("status_code")
        if isinstance(http_status, int):
            endpoint = result.get("endpoint")
            label = endpoint if endpoint in ALLOWED_HEALTH_ENDPOINTS else "health"
            summary = f"The {label} endpoint returned HTTP {http_status}."
            database = value.get("database_status")
            if database in ("connected", "unreachable"):
                summary += f" The service reported its database as {database}."
            return "observed", summary

    return "inconclusive", "The check returned no usable observation."


def summarize_investigation_checks(trace: list[InvestigationStep]) -> list[InvestigationCheck]:
    """Project tool execution events into the public report using structured observations."""
    checks = []
    for step in trace:
        observation = step.observation
        if step.action == "blocked":
            checks.append(InvestigationCheck(
                turn=step.turn, status="blocked", summary="The requested check was blocked before execution.",
            ))
        elif step.action == "execute_tool" and observation is not None:
            status, summary = _observation_summary(observation)
            checks.append(InvestigationCheck(
                turn=step.turn,
                tool_name=observation.tool_name if observation.tool_name in DISPLAY_TOOLS else None,
                status=status,
                summary=summary,
                timestamp=observation.timestamp,
                evidence_id=observation.evidence_id,
            ))
    return checks
