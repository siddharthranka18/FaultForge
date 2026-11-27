import json
import logging
import uuid
from typing import Any, Dict, List, Optional
from datetime import datetime, timezone

from app.clients.prometheus import PrometheusClient
from app.investigation.models import DiagnosticObservation
from app.investigation.tools.base import DiagnosticTool, sanitize_tool_error
from app.investigation.exceptions import DisallowedActionError

logger = logging.getLogger("faultforge.incident_engine.investigation.tools.alerts")


SERVICE_ALIASES = {
    "notification-worker": "notification-service",
    "notification": "notification-service",
    "payments": "payments-service",
    "orders": "orders-service",
}


class CheckServiceAlertsTool(DiagnosticTool):
    """
    Restricted read-only tool to inspect firing alerts for a service.
    Queries ALERTS metric or alert endpoints in Prometheus.
    Guarantees read-only inspection; does not resolve, silence, or acknowledge alerts.
    """

    def __init__(self, client: Optional[PrometheusClient] = None):
        self._client = client or PrometheusClient()

    @property
    def name(self) -> str:
        return "check_service_alerts"

    @property
    def description(self) -> str:
        return (
            'Inspect firing alerts for a service (e.g. ALERTS{service="payments-service",alertstate="firing"}). '
            "Returns currently firing alert names, severity, state, and labels."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "service_name": {
                    "type": "string",
                    "description": "The service name to check for active alerts (e.g. 'payments-service', 'orders-service', 'notification-service')",
                },
            },
            "required": ["service_name"],
        }

    def execute(self, **kwargs: Any) -> DiagnosticObservation:
        evidence_id = f"evi-diag-alrt-{uuid.uuid4().hex[:8]}"

        service_name = (
            kwargs.get("service_name")
            or kwargs.get("service")
            or kwargs.get("target_service")
            or kwargs.get("name")
        )
        if not service_name or not isinstance(service_name, str) or not service_name.strip():
            return DiagnosticObservation(
                evidence_id=evidence_id,
                tool_name=self.name,
                arguments=kwargs,
                success=False,
                result={
                    "status": "invalid_arguments",
                    "error": "Missing required argument 'service_name'. You must specify the service name (e.g. 'payments-service', 'orders-service', 'notification-service').",
                },
                observed_value=None,
                metric_name="active_alerts",
                source="prometheus_alerts",
                timestamp=datetime.now(timezone.utc),
                error="Missing required argument 'service_name'. You must specify the service name.",
            )

        clean_service = service_name.strip()
        canonical_service = SERVICE_ALIASES.get(clean_service.lower(), clean_service)
        promql = f'ALERTS{{service={json.dumps(canonical_service)},alertstate="firing"}}'

        try:
            query_result = self._client.query_sync(query=promql)
            if query_result.success:
                firing_alerts = []
                for s in query_result.results:
                    firing_alerts.append({
                        "alertname": s.metric.get("alertname"),
                        "severity": s.metric.get("severity"),
                        "alertstate": s.metric.get("alertstate"),
                        "labels": s.metric,
                        "value": s.value,
                    })

                has_alerts = len(firing_alerts) > 0
                obs_result = {
                    "status": "matching_alerts" if has_alerts else "no_matches",
                    "service": canonical_service,
                    "query": promql,
                    "firing_alerts_count": len(firing_alerts),
                    "alerts": firing_alerts,
                    "message": "Active alerts retrieved" if has_alerts else f"Query executed successfully; zero active firing alerts found in Prometheus for service '{canonical_service}'",
                }
                observed_value = len(firing_alerts)
                success = True
                error_msg = None
            else:
                safe_err = sanitize_tool_error(query_result.error_message)
                status_str = getattr(query_result.status, "value", str(query_result.status)).lower()
                if status_str in ("unavailable", "timeout"):
                    status = status_str
                elif "connection failed" in safe_err.lower() or "unavailable" in safe_err.lower():
                    status = "unavailable"
                elif "timed out" in safe_err.lower() or "timeout" in safe_err.lower():
                    status = "timeout"
                else:
                    status = "failed"

                obs_result = {
                    "status": status,
                    "service": canonical_service,
                    "query": promql,
                    "error": safe_err,
                }
                observed_value = None
                success = False
                error_msg = safe_err

        except Exception as exc:
            safe_err = sanitize_tool_error(exc)
            logger.error("Error checking alerts for service '%s': %s", canonical_service, safe_err)
            status = "unavailable" if ("connection" in safe_err.lower() or "refused" in safe_err.lower()) else ("timeout" if "timeout" in safe_err.lower() else "error")
            obs_result = {
                "status": status,
                "service": canonical_service,
                "query": promql,
                "error": safe_err,
            }
            observed_value = None
            success = False
            error_msg = safe_err

        return DiagnosticObservation(
            evidence_id=evidence_id,
            tool_name=self.name,
            arguments={"service_name": canonical_service},
            success=success,
            result=obs_result,
            observed_value=observed_value,
            metric_name=f"{canonical_service}_active_alerts",
            source="prometheus_alerts",
            timestamp=datetime.now(timezone.utc),
            error=error_msg,
        )
