import logging
import os
import time
import uuid
from typing import Any, Dict, Optional
from datetime import datetime, timezone

import httpx

from app.investigation.models import DiagnosticObservation
from app.investigation.tools.base import DiagnosticTool, sanitize_tool_error
from app.investigation.exceptions import DisallowedActionError

logger = logging.getLogger("faultforge.incident_engine.investigation.tools.health")

# Standard ports for FaultForge services
DEFAULT_SERVICE_URLS = {
    "orders-service": os.getenv("ORDERS_SERVICE_URL", "http://localhost:8001"),
    "payments-service": os.getenv("PAYMENTS_SERVICE_URL", "http://localhost:8002"),
    "notification-service": os.getenv("NOTIFICATION_SERVICE_URL", "http://localhost:8003"),
    "notification-worker": os.getenv("NOTIFICATION_SERVICE_URL", "http://localhost:8003"),
    "incident-engine": os.getenv("INCIDENT_ENGINE_URL", "http://localhost:8004"),
    "api-gateway": os.getenv("API_GATEWAY_URL", "http://localhost:8000"),
}

SERVICE_ALIASES = {
    "notification-worker": "notification-service",
    "notification": "notification-service",
    "payments": "payments-service",
    "orders": "orders-service",
}

ALLOWED_HEALTH_ENDPOINTS = ["/health", "/health/db", "/health/ready", "/health/live"]


class CheckServiceHealthTool(DiagnosticTool):
    """
    Restricted read-only tool to probe the health and connectivity of registered microservices.
    Performs strictly HTTP GET requests against standard health endpoints (/health, /health/db).
    Never performs write operations, configuration mutations, or container restarts.
    """

    def __init__(
        self,
        service_urls: Optional[Dict[str, str]] = None,
        timeout_seconds: float = 3.0,
    ):
        self._service_urls = dict(DEFAULT_SERVICE_URLS)
        if service_urls:
            self._service_urls.update(service_urls)
        self._timeout_seconds = timeout_seconds

    @property
    def name(self) -> str:
        return "check_service_health"

    @property
    def description(self) -> str:
        return (
            "Check the operational health and dependency status of a microservice via read-only HTTP GET. "
            "Supported services: 'payments-service', 'orders-service', 'notification-service' (or 'notification-worker'), 'incident-engine', 'api-gateway'. "
            "Supported endpoints: '/health' (general process liveness) or '/health/db' (database connectivity check). "
            "Select '/health/db' when database connectivity, pool exhaustion, or database degradation is an unresolved hypothesis. "
            "Returns HTTP status code, latency, and service response payload."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "service_name": {
                    "type": "string",
                    "description": "Name of the target microservice (e.g. 'payments-service', 'orders-service', 'notification-service')",
                },
                "endpoint": {
                    "type": "string",
                    "description": "Health endpoint to check. Use '/health' for general process liveness or '/health/db' for database connectivity check.",
                    "enum": ["/health", "/health/db", "/health/ready", "/health/live"],
                    "default": "/health",
                },
            },
            "required": ["service_name"],
        }

    def execute(self, **kwargs: Any) -> DiagnosticObservation:
        evidence_id = f"evi-diag-hlth-{uuid.uuid4().hex[:8]}"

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
                metric_name="service_health",
                source="service_health",
                timestamp=datetime.now(timezone.utc),
                error="Missing required argument 'service_name'. You must specify the service name.",
            )

        endpoint = kwargs.get("endpoint") or "/health"
        if not endpoint.startswith("/"):
            endpoint = f"/{endpoint}"

        # Strict security constraint: only permit whitelisted read-only health endpoints
        if endpoint not in ALLOWED_HEALTH_ENDPOINTS:
            raise DisallowedActionError(
                f"Endpoint '{endpoint}' is not permitted. Permitted health endpoints: {ALLOWED_HEALTH_ENDPOINTS}"
            )

        # Lookup base URL with alias resolution
        clean_service = service_name.strip().lower()
        canonical_service = SERVICE_ALIASES.get(clean_service, clean_service)
        base_url = self._service_urls.get(clean_service) or self._service_urls.get(canonical_service)
        if not base_url:
            # Check if an explicit local URL was passed in arguments
            if clean_service.startswith("http://localhost:") or clean_service.startswith("http://127.0.0.1:"):
                base_url = clean_service
                clean_service = "custom-service"
            else:
                available = list(self._service_urls.keys())
                return DiagnosticObservation(
                    evidence_id=evidence_id,
                    tool_name=self.name,
                    arguments={"service_name": clean_service, "endpoint": endpoint},
                    success=False,
                    result={
                        "status": "unknown_service",
                        "error": f"Unknown service '{clean_service}'. Available registered services: {available}",
                    },
                    observed_value=None,
                    metric_name=f"{clean_service}_health",
                    source="service_health",
                    timestamp=datetime.now(timezone.utc),
                    error=f"Unknown service '{clean_service}'. Available registered services: {available}",
                )

        target_url = f"{base_url.rstrip('/')}{endpoint}"

        start_time = time.time()
        try:
            with httpx.Client(timeout=self._timeout_seconds) as client:
                resp = client.get(target_url)
                latency_ms = round((time.time() - start_time) * 1000, 2)

                try:
                    payload = resp.json()
                except Exception:
                    payload = resp.text[:200]

                is_ok = 200 <= resp.status_code < 300
                obs_result = {
                    "status": "healthy" if is_ok else "unhealthy",
                    "service": clean_service,
                    "endpoint": endpoint,
                    "target_url": target_url,
                    "status_code": resp.status_code,
                    "latency_ms": latency_ms,
                    "is_healthy": is_ok,
                    "response": payload,
                }
                observed_value = {
                    "status_code": resp.status_code,
                    "is_healthy": is_ok,
                    "latency_ms": latency_ms,
                }
                if endpoint == "/health/db" and isinstance(payload, dict):
                    report = payload.get("detail", payload)
                    if isinstance(report, dict) and report.get("service") == canonical_service:
                        database_status = report.get("database")
                        if database_status in ("connected", "unreachable"):
                            observed_value["database_status"] = database_status
                success = True
                error_msg = None if is_ok else f"Service returned HTTP {resp.status_code}"

        except (httpx.ConnectError, httpx.ConnectTimeout) as conn_err:
            latency_ms = round((time.time() - start_time) * 1000, 2)
            safe_err = sanitize_tool_error(conn_err)
            obs_result = {
                "status": "probe_connection_failed",
                "service": clean_service,
                "endpoint": endpoint,
                "target_url": target_url,
                "status_code": None,
                "latency_ms": latency_ms,
                "is_healthy": False,
                "error": f"Diagnostic probe could not establish connection to {target_url} ({safe_err}). This indicates a probe reachability/configuration failure, not verified process health status.",
            }
            observed_value = {"probe_status": "connection_refused", "probe_reachable": False}
            success = False
            error_msg = f"Diagnostic probe connection refused at {target_url}. Target service port may not be listening or probe endpoint is misconfigured."

        except httpx.ReadTimeout as timeout_err:
            latency_ms = round((time.time() - start_time) * 1000, 2)
            obs_result = {
                "status": "timeout",
                "service": clean_service,
                "endpoint": endpoint,
                "target_url": target_url,
                "status_code": None,
                "latency_ms": latency_ms,
                "is_healthy": False,
                "error": f"Health check timed out after {self._timeout_seconds}s",
            }
            observed_value = {"status": "timeout", "error": "read_timeout"}
            success = False
            error_msg = f"Timed out after {self._timeout_seconds}s"

        except Exception as exc:
            safe_err = sanitize_tool_error(exc)
            obs_result = {
                "status": "error",
                "service": clean_service,
                "endpoint": endpoint,
                "target_url": target_url,
                "is_healthy": False,
                "error": safe_err,
            }
            observed_value = {"status": "error", "error": safe_err}
            success = False
            error_msg = safe_err

        return DiagnosticObservation(
            evidence_id=evidence_id,
            tool_name=self.name,
            arguments={"service_name": clean_service, "endpoint": endpoint},
            success=success,
            result=obs_result,
            observed_value=observed_value,
            metric_name=f"{clean_service}_health",
            source="service_health",
            timestamp=datetime.now(timezone.utc),
            error=error_msg,
        )
