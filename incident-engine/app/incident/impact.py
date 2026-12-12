from datetime import datetime
from math import isfinite
from typing import Any

from app.models.postmortem import ImpactMetric, IncidentImpact


SERVICE_METRICS = {
    "payments-service": ("payment_failure_rate", "Payment processing failures", "failures/s", 60),
    "orders-service": ("order_failure_rate", "Order failures", "failures/s", 60),
    "notification-service": ("notification_failure_rate", "Notification job failures", "failures/s", 60),
}

ALERT_METRICS = {
    ("payments-service", "HighPaymentFailureRate"): ("payment_gateway_503_responses_1m", "Gateway HTTP 503 responses (estimate)", "responses", 60),
    ("orders-service", "OrdersDatabaseConnectionsExhausted"): ("orders_db_connection_rejections_1m", "Order database rejections (estimate)", "rejections", 60),
    ("orders-service", "OrderProcessingTimeouts"): ("orders_processing_timeouts_1m", "Order processing timeouts (estimate)", "timeouts", 60),
    ("notification-service", "ExcessiveNotificationRetries"): ("notification_provider_429_responses_1m", "Provider HTTP 429 responses (estimate)", "responses", 60),
    ("notification-service", "NotificationWorkerUnavailable"): ("notification_queue_depth", "Notification jobs waiting", "jobs", None),
    ("notification-service", "NotificationQueueBacklog"): ("notification_queue_depth", "Notification jobs waiting", "jobs", None),
}


def build_impact(
    service: str,
    alert_name: str,
    detected_at: datetime,
    resolved_at: datetime | None,
    records: list[dict[str, Any]],
) -> IncidentImpact:
    duration = None
    if resolved_at is not None and resolved_at >= detected_at:
        duration = (resolved_at - detected_at).total_seconds()

    definitions = [metric for metric in (ALERT_METRICS.get((service, alert_name)), SERVICE_METRICS.get(service)) if metric]
    peaks = {}
    names = {metric[0] for metric in definitions}
    for record in records:
        name = record["name"]
        if name not in names or record["evidence_type"] != "metric" or record["source"] != "prometheus":
            continue
        stamp = record["timestamp"]
        if stamp < detected_at or (resolved_at is not None and stamp > resolved_at):
            continue
        metadata = record.get("metadata")
        if isinstance(metadata, dict) and (metadata.get("success") is False or metadata.get("job", service) != service):
            continue
        value = record["value"]
        if type(value) not in (int, float) or value < 0 or not isfinite(value):
            continue
        previous = peaks.get(name)
        if previous is None or (value, stamp, record["evidence_id"]) > (
            previous["value"], previous["timestamp"], previous["evidence_id"],
        ):
            peaks[name] = record

    metrics = []
    for name, label, unit, window in definitions:
        sample = peaks.get(name, {})
        metrics.append(ImpactMetric(
            name=name, label=label, unit=unit, window_seconds=window,
            value=sample.get("value"), timestamp=sample.get("timestamp"), evidence_id=sample.get("evidence_id"),
        ))
    return IncidentImpact(duration_seconds=duration, metrics=metrics)
