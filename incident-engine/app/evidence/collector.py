import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

from app.clients import PrometheusClient, PrometheusStatus, PrometheusQueryResult
from app.db.repository import (
    get_incident_by_id,
    create_incident_evidence,
    get_evidence_by_incident_id,
)
from app.models.evidence import EvidenceModel, EvidenceType

logger = logging.getLogger("faultforge.incident_engine.evidence_collector")


class MetricQueryDefinition:
    """Defines a Prometheus PromQL telemetry query to execute for an incident."""

    def __init__(
        self,
        name: str,
        query: str,
        description: str,
        is_rate: bool = False,
    ):
        self.name = name
        self.query = query
        self.description = description
        self.is_rate = is_rate


class EvidenceCollectionResult(BaseModel):
    """Structured result returned by EvidenceCollector."""

    success: bool = Field(..., description="Whether evidence collection completed without fatal errors")
    incident_id: str = Field(..., description="The incident ID")
    service: Optional[str] = Field(None, description="Service associated with the incident")
    alert_name: Optional[str] = Field(None, description="Alert name associated with the incident")
    collected_count: int = Field(default=0, description="Number of evidence records successfully stored")
    evidence: List[Dict[str, Any]] = Field(default_factory=list, description="List of persisted evidence records")
    error: Optional[str] = Field(None, description="Error message if collection failed or Prometheus was unavailable")
    queries_attempted: List[str] = Field(default_factory=list, description="PromQL queries evaluated")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    collection_timestamp: Optional[datetime] = Field(default=None, description="Timestamp of collection operation")

    def model_post_init(self, __context: Any) -> None:
        if self.collection_timestamp is None:
            self.collection_timestamp = self.timestamp
        elif self.timestamp is None:
            self.timestamp = self.collection_timestamp


def get_metric_queries_for_incident(service: str, alert_name: str) -> List[MetricQueryDefinition]:
    """
    Determine relevant observable Prometheus metrics to collect based on
    incident service and alert_name.
    Supports payments, orders, and notifications failure alerts.
    """
    svc = (service or "").lower()
    alt = (alert_name or "").lower()

    # 1. Payment failure incidents
    if "payment" in svc or "payment" in alt:
        return [
            MetricQueryDefinition(
                name="payment_failures_total",
                query="payment_failures_total",
                description="Total number of payment processing failures",
            ),
            MetricQueryDefinition(
                name="payment_attempts_total",
                query="payment_attempts_total",
                description="Total number of payment processing attempts",
            ),
            MetricQueryDefinition(
                name="payments_success_total",
                query="payments_success_total",
                description="Total number of payments successfully processed",
            ),
            MetricQueryDefinition(
                name="payment_failure_rate",
                query="rate(payment_failures_total[1m])",
                description="Per-second payment failure rate over 1-minute window",
                is_rate=True,
            ),
            MetricQueryDefinition(
                name="payment_gateway_503_responses_1m",
                query='increase(payment_gateway_responses_total{job="payments-service",status_code="503"}[1m])',
                description="Estimated count of HTTP 503 responses received by payments-service from its gateway in the last minute",
            ),
            MetricQueryDefinition(
                name="payment_database_up",
                query='payment_database_up{job="payments-service"}',
                description="Result of the payments service database probe (1 = reachable, 0 = probe failed)",
            ),
            MetricQueryDefinition(
                name="service_up",
                query='up{job="payments-service"}',
                description="Payments scrape status (1 = succeeded, 0 = failed)",
            ),
        ]

    # 2. Order failure incidents
    elif "order" in svc or "order" in alt:
        return [
            MetricQueryDefinition(
                name="orders_failed_total",
                query="orders_failed_total",
                description="Total number of orders that failed creation or processing",
            ),
            MetricQueryDefinition(
                name="orders_created_total",
                query="orders_created_total",
                description="Total number of orders successfully created",
            ),
            MetricQueryDefinition(
                name="order_failure_rate",
                query="rate(orders_failed_total[1m])",
                description="Per-second order failure rate over 1-minute window",
                is_rate=True,
            ),
            MetricQueryDefinition(
                name="service_up",
                query='up{job="orders-service"}',
                description="Orders scrape status (1 = succeeded, 0 = failed)",
            ),
            MetricQueryDefinition(
                name="orders_db_connection_rejections_1m",
                query='increase(orders_db_connection_rejections_total{job="orders-service"}[1m])',
                description="Estimated order requests rejected by PostgreSQL connection capacity in one minute",
            ),
            MetricQueryDefinition(
                name="orders_processing_timeouts_1m",
                query='increase(orders_processing_timeouts_total{job="orders-service"}[1m])',
                description="Estimated order requests that exceeded the orders API processing deadline in one minute",
            ),
        ]

    # 3. Notification failure & retry incidents
    elif "notification" in svc or "notification" in alt:
        return [
            MetricQueryDefinition(
                name="notifications_failed_total",
                query="notifications_failed_total",
                description="Total number of notification jobs that exhausted all retries",
            ),
            MetricQueryDefinition(
                name="notifications_processed_total",
                query="notifications_processed_total",
                description="Total number of notification jobs successfully sent",
            ),
            MetricQueryDefinition(
                name="notification_retries_total",
                query="notification_retries_total",
                description="Total number of notification retry attempts",
            ),
            MetricQueryDefinition(
                name="notification_failure_rate",
                query="rate(notifications_failed_total[1m])",
                description="Per-second notification failure rate over 1-minute window",
                is_rate=True,
            ),
            MetricQueryDefinition(
                name="notification_retry_rate",
                query="rate(notification_retries_total[1m])",
                description="Per-second notification retry rate over 1-minute window",
                is_rate=True,
            ),
            MetricQueryDefinition(
                name="notification_provider_429_responses_1m",
                query='increase(notification_provider_responses_total{job="notification-service",status_code="429"}[1m])',
                description="Estimated count of HTTP 429 responses received by the notification worker from its provider in the last minute",
            ),
            MetricQueryDefinition(
                name="notification_queue_depth",
                query='notification_queue_depth{job="notification-service"}',
                description="Number of jobs waiting in the notification Redis queue",
            ),
            MetricQueryDefinition(
                name="notification_inflight_depth",
                query='notification_inflight_depth{job="notification-service"}',
                description="Number of Redis notification claims still awaiting acknowledgement",
            ),
            MetricQueryDefinition(
                name="notification_worker_heartbeat_up",
                query='notification_worker_heartbeat_up{job="notification-service"}',
                description="Whether a worker heartbeat is present in Redis (1 = recent heartbeat, 0 = no recent heartbeat)",
            ),
            MetricQueryDefinition(
                name="notification_processing_delay_seconds_1m",
                query='increase(notification_processing_delay_seconds_total{job="notification-service"}[1m])',
                description="Estimated seconds spent in the controlled notification processing delay during the last minute",
            ),
            MetricQueryDefinition(
                name="service_up",
                query='up{job="notification-service"}',
                description="Notification scrape status (1 = succeeded, 0 = failed)",
            ),
        ]

    # 4. Generic service fallback
    else:
        job_selector = f'up{{job={json.dumps(svc)}}}' if svc else "up"
        return [
            MetricQueryDefinition(
                name="service_up",
                query=job_selector,
                description="Prometheus scrape status (1 = succeeded, 0 = failed)",
            ),
        ]


class EvidenceCollector:
    """
    Collects observable telemetry evidence from Prometheus for an active or past incident,
    normalizes it through the EvidenceModel, and persists it into the database.
    """

    def __init__(self, prometheus_client: Optional[PrometheusClient] = None):
        self.prometheus_client = prometheus_client or PrometheusClient()

    def collect_evidence_for_incident(
        self,
        incident_id: str,
        collection_timestamp: Optional[datetime] = None,
    ) -> EvidenceCollectionResult:
        """
        Synchronously collect observable evidence for an incident:
        1. Retrieve incident details by incident_id.
        2. Identify relevant telemetry metric queries based on service and alert_name.
        3. Query Prometheus for observed metrics.
        4. If Prometheus is unavailable or times out, abort with controlled error.
        5. Persist observed metric series using the EvidenceModel.
        6. Preserves incident lifecycle state without modifying it.
        """
        if collection_timestamp is None:
            collection_timestamp = datetime.now(timezone.utc)

        # 1. Retrieve incident
        incident = get_incident_by_id(incident_id)
        if not incident:
            logger.warning("EvidenceCollector: incident '%s' not found.", incident_id)
            return EvidenceCollectionResult(
                success=False,
                incident_id=incident_id,
                error=f"Incident '{incident_id}' not found",
            )

        service = incident.get("service") or ""
        alert_name = incident.get("alert_name") or ""
        initial_status = incident.get("status")

        # 2. Get target metric query definitions
        queries = get_metric_queries_for_incident(service, alert_name)
        queries_attempted: List[str] = []
        collected_records: List[Dict[str, Any]] = []

        # 3. Query Prometheus
        for q_def in queries:
            queries_attempted.append(q_def.query)
            query_result: PrometheusQueryResult = self.prometheus_client.query_sync(q_def.query)

            # 4. Handle Prometheus unavailability or timeout
            if query_result.status in (PrometheusStatus.UNAVAILABLE, PrometheusStatus.TIMEOUT):
                err_msg = (
                    f"Prometheus is unavailable ({query_result.status.value}): "
                    f"{query_result.error_message}"
                )
                logger.warning(
                    "EvidenceCollector aborted for incident %s: %s",
                    incident_id,
                    err_msg,
                )
                # Controlled error: no fake evidence, no lifecycle modification
                return EvidenceCollectionResult(
                    success=False,
                    incident_id=incident_id,
                    service=service,
                    alert_name=alert_name,
                    collected_count=0,
                    evidence=[],
                    error=err_msg,
                    queries_attempted=queries_attempted,
                )

            # Skip failed or malformed queries safely without crashing
            if not query_result.success:
                logger.info(
                    "Query '%s' returned status '%s': %s",
                    q_def.query,
                    query_result.status.value,
                    query_result.error_message,
                )
                continue

            # Requirement 11: Do not invent or hardcode metric values.
            # If Prometheus returned no series, we do not fabricate fake records.
            if query_result.is_empty:
                continue

            # 5. Process and store observed series
            for series in query_result.results:
                if series.value is None:
                    continue

                # Prepare labels / metadata
                meta = dict(series.labels)
                meta["promql"] = q_def.query
                if series.raw_value:
                    meta["raw_value"] = series.raw_value
                meta["incident_service"] = service
                meta["incident_alert_name"] = alert_name
                meta["collection_timestamp"] = collection_timestamp.isoformat()
                meta["collected_at"] = collection_timestamp.isoformat()

                # Observation timestamp from Prometheus sample or collection timestamp
                sample_time = (
                    datetime.fromtimestamp(series.timestamp, timezone.utc)
                    if series.timestamp
                    else collection_timestamp
                )

                # Validate schema with EvidenceModel
                ev_model = EvidenceModel(
                    incident_id=incident_id,
                    evidence_type=EvidenceType.METRIC,
                    source="prometheus",
                    name=q_def.name,
                    value=series.value,
                    timestamp=sample_time,
                    metadata=meta,
                    description=q_def.description,
                )

                # Persist to database
                persisted = create_incident_evidence(
                    incident_id=ev_model.incident_id,
                    evidence_type=ev_model.evidence_type.value,
                    source=ev_model.source,
                    name=ev_model.name,
                    value=ev_model.value,
                    evidence_id=ev_model.evidence_id,
                    timestamp=ev_model.timestamp,
                    metadata=ev_model.metadata,
                    description=ev_model.description,
                )
                collected_records.append(persisted)

        # 6. Verify incident lifecycle was untouched
        incident_after = get_incident_by_id(incident_id)
        if incident_after and incident_after.get("status") != initial_status:
            logger.error("Incident state unexpectedly changed from %s to %s", initial_status, incident_after.get("status"))

        logger.info(
            "EvidenceCollector: gathered %d evidence items for incident %s (%s / %s)",
            len(collected_records),
            incident_id,
            service,
            alert_name,
        )

        return EvidenceCollectionResult(
            success=True,
            incident_id=incident_id,
            service=service,
            alert_name=alert_name,
            collected_count=len(collected_records),
            evidence=collected_records,
            queries_attempted=queries_attempted,
            timestamp=collection_timestamp,
            collection_timestamp=collection_timestamp,
        )

    async def collect_evidence_for_incident_async(
        self,
        incident_id: str,
        collection_timestamp: Optional[datetime] = None,
    ) -> EvidenceCollectionResult:
        """Asynchronous variant of collect_evidence_for_incident using async Prometheus queries."""
        if collection_timestamp is None:
            collection_timestamp = datetime.now(timezone.utc)

        incident = get_incident_by_id(incident_id)
        if not incident:
            return EvidenceCollectionResult(
                success=False,
                incident_id=incident_id,
                error=f"Incident '{incident_id}' not found",
            )

        service = incident.get("service") or ""
        alert_name = incident.get("alert_name") or ""

        queries = get_metric_queries_for_incident(service, alert_name)
        queries_attempted: List[str] = []
        collected_records: List[Dict[str, Any]] = []

        for q_def in queries:
            queries_attempted.append(q_def.query)
            query_result = await self.prometheus_client.query(q_def.query)

            if query_result.status in (PrometheusStatus.UNAVAILABLE, PrometheusStatus.TIMEOUT):
                err_msg = (
                    f"Prometheus is unavailable ({query_result.status.value}): "
                    f"{query_result.error_message}"
                )
                return EvidenceCollectionResult(
                    success=False,
                    incident_id=incident_id,
                    service=service,
                    alert_name=alert_name,
                    collected_count=0,
                    evidence=[],
                    error=err_msg,
                    queries_attempted=queries_attempted,
                )

            if not query_result.success or query_result.is_empty:
                continue

            for series in query_result.results:
                if series.value is None:
                    continue

                meta = dict(series.labels)
                meta["promql"] = q_def.query
                if series.raw_value:
                    meta["raw_value"] = series.raw_value
                meta["incident_service"] = service
                meta["incident_alert_name"] = alert_name
                meta["collection_timestamp"] = collection_timestamp.isoformat()
                meta["collected_at"] = collection_timestamp.isoformat()

                sample_time = (
                    datetime.fromtimestamp(series.timestamp, timezone.utc)
                    if series.timestamp
                    else collection_timestamp
                )

                ev_model = EvidenceModel(
                    incident_id=incident_id,
                    evidence_type=EvidenceType.METRIC,
                    source="prometheus",
                    name=q_def.name,
                    value=series.value,
                    timestamp=sample_time,
                    metadata=meta,
                    description=q_def.description,
                )

                persisted = create_incident_evidence(
                    incident_id=ev_model.incident_id,
                    evidence_type=ev_model.evidence_type.value,
                    source=ev_model.source,
                    name=ev_model.name,
                    value=ev_model.value,
                    evidence_id=ev_model.evidence_id,
                    timestamp=ev_model.timestamp,
                    metadata=ev_model.metadata,
                    description=ev_model.description,
                )
                collected_records.append(persisted)

        return EvidenceCollectionResult(
            success=True,
            incident_id=incident_id,
            service=service,
            alert_name=alert_name,
            collected_count=len(collected_records),
            evidence=collected_records,
            queries_attempted=queries_attempted,
            timestamp=collection_timestamp,
            collection_timestamp=collection_timestamp,
        )


def collect_incident_evidence(
    incident_id: str,
    prometheus_client: Optional[PrometheusClient] = None,
    collection_timestamp: Optional[datetime] = None,
) -> EvidenceCollectionResult:
    """Helper function to collect evidence for an incident using a standard EvidenceCollector."""
    collector = EvidenceCollector(prometheus_client=prometheus_client)
    return collector.collect_evidence_for_incident(
        incident_id,
        collection_timestamp=collection_timestamp,
    )

