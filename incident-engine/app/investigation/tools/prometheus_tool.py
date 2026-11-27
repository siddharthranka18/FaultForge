import logging
import uuid
from typing import Any, Dict, Optional
from datetime import datetime, timezone

from app.clients.prometheus import PrometheusClient
from app.investigation.models import DiagnosticObservation
from app.investigation.tools.base import DiagnosticTool, sanitize_tool_error
from app.investigation.exceptions import DisallowedActionError

logger = logging.getLogger("faultforge.incident_engine.investigation.tools.prometheus")

# Prohibited patterns in PromQL that could indicate attempted abuse or non-standard queries
PROHIBITED_QUERY_PATTERNS = [
    ";", "--", "/*", "*/", "exec", "eval", "system", "import", "__", "delete", "drop"
]


class QueryPrometheusTool(DiagnosticTool):
    """
    Restricted read-only tool to query Prometheus metrics.
    Executes instant vector or scalar PromQL queries against Prometheus /api/v1/query.
    Guarantees read-only operation; never invokes administrative or mutating endpoints.
    """

    def __init__(self, client: Optional[PrometheusClient] = None):
        self._client = client or PrometheusClient()

    @property
    def name(self) -> str:
        return "query_prometheus_metric"

    @property
    def description(self) -> str:
        return (
            "Execute a safe, read-only PromQL query against Prometheus to retrieve current metric values, "
            "rates, or failure counts. Use rate(payment_failures_total[1m]), rate(orders_failed_total[1m]), "
            "rate(notifications_failed_total[1m]), or rate(notification_retries_total[1m]) for events per second. "
            'Use up{job="payments-service"} for scrape reachability. Other configured jobs are orders-service and notification-service. '
            "A failed scrape is different from an empty result. A successful scrape does not verify dependency health."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": 'PromQL expression, e.g. rate(orders_failed_total[1m]) or up{job="orders-service"}',
                },
                "time": {
                    "type": "string",
                    "description": "Optional evaluation timestamp (ISO 8601 or unix timestamp)",
                },
            },
            "required": ["query"],
        }

    def execute(self, **kwargs: Any) -> DiagnosticObservation:
        evidence_id = f"evi-diag-prom-{uuid.uuid4().hex[:8]}"
        query = kwargs.get("query") or kwargs.get("promql") or kwargs.get("expression")
        if not query or not isinstance(query, str) or not query.strip():
            return DiagnosticObservation(
                evidence_id=evidence_id,
                tool_name=self.name,
                arguments=kwargs,
                success=False,
                result={
                    "status": "invalid_arguments",
                    "error": "Missing required argument 'query'. Supply a non-empty PromQL expression, such as rate(payment_failures_total[1m]).",
                },
                observed_value=None,
                metric_name="prometheus_query",
                source="prometheus",
                timestamp=datetime.now(timezone.utc),
                error="Missing required argument 'query'. You must specify a non-empty PromQL query expression.",
            )

        clean_query = query.strip()
        lower_query = clean_query.lower()

        # Security check: disallow suspicious script/injection tokens
        for pattern in PROHIBITED_QUERY_PATTERNS:
            if pattern in lower_query:
                raise DisallowedActionError(
                    f"PromQL query contains disallowed token '{pattern}': '{clean_query}'"
                )

        eval_time = kwargs.get("time")

        try:
            query_result = self._client.query_sync(query=clean_query, time=eval_time)

            if query_result.success and query_result.has_data:
                first_val = query_result.first_value
                series_data = [
                    {"metric": s.metric, "value": s.value, "timestamp": s.timestamp}
                    for s in query_result.results
                ]
                obs_result = {
                    "status": "success",
                    "query": clean_query,
                    "series_count": query_result.series_count,
                    "first_value": first_val,
                    "series": series_data[:5],  # Cap output to top 5 series to keep context concise
                }
                scrape_values = [s.value for s in query_result.results if s.metric_name == "up"]
                if scrape_values:
                    obs_result["scrape_targets"] = {
                        "scrape_succeeded": scrape_values.count(1),
                        "scrape_failed": scrape_values.count(0),
                    }
                observed_value = first_val
                success = True
                error_msg = None
            elif query_result.success:
                # Query was valid but returned zero active series
                obs_result = {
                    "status": "no_matches",
                    "query": clean_query,
                    "series_count": 0,
                    "first_value": None,
                    "series": [],
                    "message": (
                        "Query returned no matching series. The metric may be absent, labels may not match, "
                        "or samples may be unavailable at the evaluation time. No metric value was observed."
                    ),
                }
                observed_value = None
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
                    status = "query_failed"

                obs_result = {
                    "status": status,
                    "query": clean_query,
                    "error": safe_err,
                }
                observed_value = None
                success = False
                error_msg = safe_err

        except Exception as exc:
            safe_err = sanitize_tool_error(exc)
            logger.error("Prometheus diagnostic tool execution error for '%s': %s", clean_query, safe_err)
            status = "unavailable" if ("connection" in safe_err.lower() or "refused" in safe_err.lower()) else ("timeout" if "timeout" in safe_err.lower() else "error")
            obs_result = {
                "status": status,
                "query": clean_query,
                "error": safe_err,
            }
            observed_value = None
            success = False
            error_msg = safe_err

        return DiagnosticObservation(
            evidence_id=evidence_id,
            tool_name=self.name,
            arguments={"query": clean_query, "time": eval_time},
            success=success,
            result=obs_result,
            observed_value=observed_value,
            metric_name=clean_query,
            source="prometheus",
            timestamp=datetime.now(timezone.utc),
            error=error_msg,
        )
