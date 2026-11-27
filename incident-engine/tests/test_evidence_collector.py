import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock, AsyncMock, patch
import pytest

from app.clients import (
    PrometheusClient,
    PrometheusStatus,
    PrometheusQueryResult,
    PrometheusMetricSeries,
)
from app.db.repository import (
    create_incident,
    get_incident_by_id,
    get_evidence_by_incident_id,
)
from app.evidence import (
    EvidenceCollector,
    EvidenceCollectionResult,
    collect_incident_evidence,
    get_metric_queries_for_incident,
)


@pytest.fixture
def mock_prometheus_client():
    return MagicMock(spec=PrometheusClient)


def test_payment_incident_evidence_collection_mocked(mock_prometheus_client):
    """
    For a payment failure incident, collector gathers payment_failures_total,
    attempts, successes, rate, and reachability metrics and persists them to DB.
    """
    unique_service = f"srv-pay-{uuid.uuid4().hex[:6]}"
    incident_id = f"inc-pay-{uuid.uuid4().hex[:6]}"

    created = create_incident(
        incident_id=incident_id,
        service=unique_service,
        alert_name="HighPaymentFailureRate",
        severity="critical",
        title="High payment failure rate detected",
        description="Payment failure rate exceeded 5% threshold",
    )
    assert created["incident_id"] == incident_id

    # Configure mocked responses for each query
    def mock_query_sync(query: str, *args, **kwargs):
        if "failures_total" in query and "rate" not in query:
            return PrometheusQueryResult(
                success=True,
                status=PrometheusStatus.SUCCESS,
                query=query,
                result_type="vector",
                results=[
                    PrometheusMetricSeries(
                        metric={"__name__": "payment_failures_total", "job": unique_service},
                        value=42.0,
                        raw_value="42",
                        timestamp=1791608000.0,
                    )
                ],
            )
        elif "attempts_total" in query:
            return PrometheusQueryResult(
                success=True,
                status=PrometheusStatus.SUCCESS,
                query=query,
                result_type="vector",
                results=[
                    PrometheusMetricSeries(
                        metric={"__name__": "payment_attempts_total", "job": unique_service},
                        value=100.0,
                        raw_value="100",
                        timestamp=1791608000.0,
                    )
                ],
            )
        elif "success_total" in query:
            return PrometheusQueryResult(
                success=True,
                status=PrometheusStatus.SUCCESS,
                query=query,
                result_type="vector",
                results=[
                    PrometheusMetricSeries(
                        metric={"__name__": "payments_success_total", "job": unique_service},
                        value=58.0,
                        raw_value="58",
                        timestamp=1791608000.0,
                    )
                ],
            )
        elif "rate" in query:
            return PrometheusQueryResult(
                success=True,
                status=PrometheusStatus.SUCCESS,
                query=query,
                result_type="vector",
                results=[
                    PrometheusMetricSeries(
                        metric={"job": unique_service},
                        value=0.42,
                        raw_value="0.42",
                        timestamp=1791608000.0,
                    )
                ],
            )
        elif query == 'payment_database_up{job="payments-service"}':
            return PrometheusQueryResult(
                success=True,
                status=PrometheusStatus.SUCCESS,
                query=query,
                result_type="vector",
                results=[PrometheusMetricSeries(
                    metric={"__name__": "payment_database_up", "job": "payments-service"},
                    value=0.0,
                    timestamp=1791608000.0,
                )],
            )
        elif query == 'up{job="payments-service"}':
            return PrometheusQueryResult(
                success=True,
                status=PrometheusStatus.SUCCESS,
                query=query,
                result_type="vector",
                results=[
                    PrometheusMetricSeries(
                        metric={"__name__": "up", "job": unique_service},
                        value=1.0,
                        raw_value="1",
                        timestamp=1791608000.0,
                    )
                ],
            )
        return PrometheusQueryResult(
            success=True,
            status=PrometheusStatus.SUCCESS,
            query=query,
            result_type="vector",
            results=[],
        )

    mock_prometheus_client.query_sync.side_effect = mock_query_sync

    collector = EvidenceCollector(prometheus_client=mock_prometheus_client)
    result = collector.collect_evidence_for_incident(incident_id)

    assert result.success is True
    assert result.incident_id == incident_id
    assert result.collected_count == 6
    assert len(result.evidence) == 6

    # Check database persistence
    db_records = get_evidence_by_incident_id(incident_id)
    assert len(db_records) == 6

    record_names = {r["name"] for r in db_records}
    assert "payment_failures_total" in record_names
    assert "payment_attempts_total" in record_names
    assert "payments_success_total" in record_names
    assert "payment_failure_rate" in record_names
    assert "service_up" in record_names
    assert next(r["value"] for r in db_records if r["name"] == "payment_database_up") == 0.0

    # Check that metadata and source are preserved
    for r in db_records:
        assert r["source"] == "prometheus"
        assert r["evidence_type"] == "metric"
        assert r["incident_id"] == incident_id
        assert isinstance(r["metadata"], dict)
        assert "promql" in r["metadata"]

    # Verify incident state was NOT modified
    inc_after = get_incident_by_id(incident_id)
    assert inc_after["status"] == "OPEN"


def test_order_incident_evidence_collection_mocked(mock_prometheus_client):
    """Collector gathers orders_failed_total, orders_created_total, and order_failure_rate."""
    incident_id = f"inc-ord-{uuid.uuid4().hex[:6]}"
    unique_service = f"srv-ord-{uuid.uuid4().hex[:6]}"

    create_incident(
        incident_id=incident_id,
        service=unique_service,
        alert_name="HighOrderFailureRate",
        severity="critical",
        title="High order failure rate",
        description="Orders failing",
    )

    def mock_query_sync(query: str, *args, **kwargs):
        if "orders_failed_total" in query and "rate" not in query:
            return PrometheusQueryResult(
                success=True,
                status=PrometheusStatus.SUCCESS,
                query=query,
                result_type="vector",
                results=[
                    PrometheusMetricSeries(
                        metric={"job": unique_service},
                        value=12.0,
                        raw_value="12",
                        timestamp=1791608000.0,
                    )
                ],
            )
        elif "orders_created_total" in query:
            return PrometheusQueryResult(
                success=True,
                status=PrometheusStatus.SUCCESS,
                query=query,
                result_type="vector",
                results=[
                    PrometheusMetricSeries(
                        metric={"job": unique_service},
                        value=150.0,
                        raw_value="150",
                        timestamp=1791608000.0,
                    )
                ],
            )
        elif "rate" in query:
            return PrometheusQueryResult(
                success=True,
                status=PrometheusStatus.SUCCESS,
                query=query,
                result_type="vector",
                results=[
                    PrometheusMetricSeries(
                        metric={"job": unique_service},
                        value=0.12,
                        raw_value="0.12",
                        timestamp=1791608000.0,
                    )
                ],
            )
        return PrometheusQueryResult(
            success=True,
            status=PrometheusStatus.SUCCESS,
            query=query,
            result_type="vector",
            results=[],
        )

    mock_prometheus_client.query_sync.side_effect = mock_query_sync

    collector = EvidenceCollector(prometheus_client=mock_prometheus_client)
    res = collector.collect_evidence_for_incident(incident_id)

    assert res.success is True
    assert res.collected_count >= 3
    db_records = get_evidence_by_incident_id(incident_id)
    names = {r["name"] for r in db_records}
    assert "orders_failed_total" in names
    assert "orders_created_total" in names
    assert "order_failure_rate" in names


def test_notification_incident_evidence_collection_mocked(mock_prometheus_client):
    """Collector gathers notification retries and failures for notification incidents."""
    incident_id = f"inc-notif-{uuid.uuid4().hex[:6]}"
    unique_service = f"srv-notif-{uuid.uuid4().hex[:6]}"

    create_incident(
        incident_id=incident_id,
        service=unique_service,
        alert_name="ExcessiveNotificationRetries",
        severity="warning",
        title="Excessive retries",
        description="Worker retry rate high",
    )

    def mock_query_sync(query: str, *args, **kwargs):
        if "notification_retries_total" in query and "rate" not in query:
            return PrometheusQueryResult(
                success=True,
                status=PrometheusStatus.SUCCESS,
                query=query,
                result_type="vector",
                results=[
                    PrometheusMetricSeries(
                        metric={"job": unique_service},
                        value=35.0,
                        raw_value="35",
                        timestamp=1791608000.0,
                    )
                ],
            )
        elif "notifications_failed_total" in query and "rate" not in query:
            return PrometheusQueryResult(
                success=True,
                status=PrometheusStatus.SUCCESS,
                query=query,
                result_type="vector",
                results=[
                    PrometheusMetricSeries(
                        metric={"job": unique_service},
                        value=8.0,
                        raw_value="8",
                        timestamp=1791608000.0,
                    )
                ],
            )
        return PrometheusQueryResult(
            success=True,
            status=PrometheusStatus.SUCCESS,
            query=query,
            result_type="vector",
            results=[],
        )

    mock_prometheus_client.query_sync.side_effect = mock_query_sync

    collector = EvidenceCollector(prometheus_client=mock_prometheus_client)
    res = collector.collect_evidence_for_incident(incident_id)

    assert res.success is True
    assert res.collected_count >= 2
    db_records = get_evidence_by_incident_id(incident_id)
    names = {r["name"] for r in db_records}
    assert "notification_retries_total" in names
    assert "notifications_failed_total" in names


def test_prometheus_unavailable_returns_controlled_error_and_does_not_modify_lifecycle(mock_prometheus_client):
    """When Prometheus is down, collector returns a controlled error and never mutates incident state."""
    incident_id = f"inc-unavail-{uuid.uuid4().hex[:6]}"

    create_incident(
        incident_id=incident_id,
        service="payments-service",
        alert_name="HighPaymentFailureRate",
        severity="critical",
        title="Critical Payment Failures",
        description="Failing payments",
    )

    # Mock Prometheus unavailable response
    mock_prometheus_client.query_sync.return_value = PrometheusQueryResult(
        success=False,
        status=PrometheusStatus.UNAVAILABLE,
        query="payment_failures_total",
        error_message="Connection refused to http://localhost:9090",
    )

    collector = EvidenceCollector(prometheus_client=mock_prometheus_client)
    result = collector.collect_evidence_for_incident(incident_id)

    # 1. Controlled error returned
    assert result.success is False
    assert result.collected_count == 0
    assert result.error is not None
    assert "unavailable" in result.error.lower()

    # 2. No fake evidence created in database
    db_records = get_evidence_by_incident_id(incident_id)
    assert len(db_records) == 0

    # 3. Incident state unchanged (still OPEN)
    inc_after = get_incident_by_id(incident_id)
    assert inc_after["status"] == "OPEN"
    assert inc_after["resolved_at"] is None


def test_prometheus_timeout_returns_controlled_error(mock_prometheus_client):
    """When Prometheus query times out, collector safely handles it without crashing."""
    incident_id = f"inc-timeout-{uuid.uuid4().hex[:6]}"

    create_incident(
        incident_id=incident_id,
        service="orders-service",
        alert_name="HighOrderFailureRate",
        severity="critical",
        title="Orders Failing",
        description="Timeout test",
    )

    mock_prometheus_client.query_sync.return_value = PrometheusQueryResult(
        success=False,
        status=PrometheusStatus.TIMEOUT,
        query="orders_failed_total",
        error_message="Prometheus query timed out after 5.0s",
    )

    collector = EvidenceCollector(prometheus_client=mock_prometheus_client)
    result = collector.collect_evidence_for_incident(incident_id)

    assert result.success is False
    assert result.collected_count == 0
    assert "timeout" in result.error.lower()

    db_records = get_evidence_by_incident_id(incident_id)
    assert len(db_records) == 0


def test_nonexistent_incident_returns_clean_error(mock_prometheus_client):
    """Collector gracefully handles unknown incident_id."""
    collector = EvidenceCollector(prometheus_client=mock_prometheus_client)
    res = collector.collect_evidence_for_incident("inc-does-not-exist-000")
    assert res.success is False
    assert "not found" in res.error.lower()
    assert res.collected_count == 0


def test_empty_metrics_do_not_create_fake_evidence(mock_prometheus_client):
    """When Prometheus returns empty results for metrics, no fake records are fabricated."""
    incident_id = f"inc-empty-{uuid.uuid4().hex[:6]}"

    create_incident(
        incident_id=incident_id,
        service="payments-service",
        alert_name="HighPaymentFailureRate",
        severity="critical",
        title="Payment Alert",
        description="Empty metric test",
    )

    # Empty result for all queries
    mock_prometheus_client.query_sync.return_value = PrometheusQueryResult(
        success=True,
        status=PrometheusStatus.SUCCESS,
        query="some_query",
        result_type="vector",
        results=[],
    )

    collector = EvidenceCollector(prometheus_client=mock_prometheus_client)
    result = collector.collect_evidence_for_incident(incident_id)

    assert result.success is True
    assert result.collected_count == 0
    db_records = get_evidence_by_incident_id(incident_id)
    assert len(db_records) == 0


@pytest.mark.anyio
async def test_async_collector_variant():
    """collect_evidence_for_incident_async executes asynchronous queries properly."""
    incident_id = f"inc-async-{uuid.uuid4().hex[:6]}"

    create_incident(
        incident_id=incident_id,
        service="payments-service",
        alert_name="HighPaymentFailureRate",
        severity="critical",
        title="Async Test",
        description="Testing async collection",
    )

    mock_client = MagicMock(spec=PrometheusClient)
    mock_client.query = AsyncMock(
        return_value=PrometheusQueryResult(
            success=True,
            status=PrometheusStatus.SUCCESS,
            query="payment_failures_total",
            result_type="vector",
            results=[
                PrometheusMetricSeries(
                    metric={"job": "payments-service"},
                    value=19.0,
                    raw_value="19",
                    timestamp=1791608000.0,
                )
            ],
        )
    )

    collector = EvidenceCollector(prometheus_client=mock_client)
    res = await collector.collect_evidence_for_incident_async(incident_id)

    assert res.success is True
    assert res.collected_count >= 1
    db_records = get_evidence_by_incident_id(incident_id)
    assert len(db_records) >= 1


def test_live_prometheus_integration():
    """
    Live integration test against the real local Prometheus instance (if running).
    Gracefully skips if Prometheus is unreachable.
    """
    client = PrometheusClient()
    if not client.check_health_sync():
        pytest.skip("Local Prometheus instance is not reachable, skipping live verification.")

    incident_id = f"inc-live-{uuid.uuid4().hex[:6]}"
    create_incident(
        incident_id=incident_id,
        service="payments-service",
        alert_name="HighPaymentFailureRate",
        severity="critical",
        title="Live Payment Incident",
        description="Testing live Prometheus evidence collection",
    )

    collector = EvidenceCollector(prometheus_client=client)
    res = collector.collect_evidence_for_incident(incident_id)

    assert res.success is True
    # At least reachability (service_up / up) should be evaluated
    assert len(res.queries_attempted) > 0
    # Any returned series is persisted
    db_records = get_evidence_by_incident_id(incident_id)
    assert len(db_records) == res.collected_count
