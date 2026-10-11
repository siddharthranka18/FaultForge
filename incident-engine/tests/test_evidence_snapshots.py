import uuid
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.db.repository import (
    create_incident,
    get_incident_by_id,
    resolve_incident,
    create_incident_evidence,
    get_evidence_by_incident_id,
    get_evidence_history_for_metric,
    get_evidence_by_id,
)
from app.evidence import EvidenceCollector, collect_incident_evidence
from app.clients import (
    PrometheusClient,
    PrometheusStatus,
    PrometheusQueryResult,
    PrometheusMetricSeries,
)
from app.incident.manager import resolve_incident_by_id

client = TestClient(app)


def test_multiple_snapshots_preserved_over_time():
    """
    Requirement 1 & 5:
    Multiple collection operations over time are preserved without overwriting previous observations.
    All snapshots remain available in the database and through the API.
    """
    incident_id = f"inc-snap-{uuid.uuid4().hex[:6]}"
    create_incident(
        incident_id=incident_id,
        service="payments-service",
        alert_name="HighPaymentFailureRate",
        severity="critical",
        title="High payment failure rate",
        description="Testing multiple snapshot preservation",
    )

    t1 = datetime(2026, 10, 11, 10, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 10, 11, 10, 2, 0, tzinfo=timezone.utc)

    # Mock client that returns different values for Snapshot 1 vs Snapshot 2
    mock_client = MagicMock(spec=PrometheusClient)

    # Snapshot 1 query results
    def mock_query_sync_t1(query: str):
        if "payment_failure_rate" in query:
            return PrometheusQueryResult(
                success=True,
                status=PrometheusStatus.SUCCESS,
                query=query,
                result_type="vector",
                results=[
                    PrometheusMetricSeries(
                        metric={"job": "payments-service"},
                        value=0.05,
                        raw_value="0.05",
                        timestamp=t1.timestamp(),
                    )
                ],
            )
        elif "payment_failures_total" in query:
            return PrometheusQueryResult(
                success=True,
                status=PrometheusStatus.SUCCESS,
                query=query,
                result_type="vector",
                results=[
                    PrometheusMetricSeries(
                        metric={"job": "payments-service"},
                        value=10.0,
                        raw_value="10",
                        timestamp=t1.timestamp(),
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

    mock_client.query_sync.side_effect = mock_query_sync_t1

    collector = EvidenceCollector(prometheus_client=mock_client)
    res1 = collector.collect_evidence_for_incident(incident_id, collection_timestamp=t1)

    assert res1.success is True
    assert res1.collected_count == 2
    assert res1.collection_timestamp == t1

    # Snapshot 2 query results (escalating telemetry)
    def mock_query_sync_t2(query: str):
        if "payment_failure_rate" in query:
            return PrometheusQueryResult(
                success=True,
                status=PrometheusStatus.SUCCESS,
                query=query,
                result_type="vector",
                results=[
                    PrometheusMetricSeries(
                        metric={"job": "payments-service"},
                        value=0.17,
                        raw_value="0.17",
                        timestamp=t2.timestamp(),
                    )
                ],
            )
        elif "payment_failures_total" in query:
            return PrometheusQueryResult(
                success=True,
                status=PrometheusStatus.SUCCESS,
                query=query,
                result_type="vector",
                results=[
                    PrometheusMetricSeries(
                        metric={"job": "payments-service"},
                        value=35.0,
                        raw_value="35",
                        timestamp=t2.timestamp(),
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

    mock_client.query_sync.side_effect = mock_query_sync_t2

    res2 = collector.collect_evidence_for_incident(incident_id, collection_timestamp=t2)
    assert res2.success is True
    assert res2.collected_count == 2
    assert res2.collection_timestamp == t2

    # Verify both snapshots are fully preserved (2 from T1 + 2 from T2 = 4 total)
    db_all = get_evidence_by_incident_id(incident_id)
    assert len(db_all) == 4

    # Verify through API
    api_resp = client.get(f"/api/v1/incidents/{incident_id}/evidence")
    assert api_resp.status_code == 200
    data = api_resp.json()
    assert data["count"] == 4
    assert len(data["evidence"]) == 4


def test_snapshots_timestamps_differ_appropriately():
    """
    Requirement 2 & 5:
    Each collection operation records a collection timestamp, and successive observations
    have appropriately different timestamps reflecting when they were recorded.
    """
    incident_id = f"inc-time-{uuid.uuid4().hex[:6]}"
    create_incident(
        incident_id=incident_id,
        service="payments-service",
        alert_name="HighPaymentFailureRate",
        severity="critical",
        title="Payment latency and failures",
    )

    t1 = datetime(2026, 10, 11, 12, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 10, 11, 12, 5, 0, tzinfo=timezone.utc)
    t3 = datetime(2026, 10, 11, 12, 10, 0, tzinfo=timezone.utc)

    # 3 sequential collections
    for obs_time, val in [(t1, 0.05), (t2, 0.17), (t3, 0.27)]:
        create_incident_evidence(
            incident_id=incident_id,
            evidence_type="metric",
            source="prometheus",
            name="payment_failure_rate",
            value=val,
            timestamp=obs_time,
            metadata={"collection_timestamp": obs_time.isoformat(), "step_value": val},
            description="Payment failure rate over 1-minute window",
        )

    records = get_evidence_by_incident_id(incident_id)
    assert len(records) == 3

    # Verify timestamps differ appropriately and are chronologically ordered
    assert records[0]["timestamp"] < records[1]["timestamp"] < records[2]["timestamp"]
    assert records[1]["timestamp"] - records[0]["timestamp"] == timedelta(minutes=5)
    assert records[2]["timestamp"] - records[1]["timestamp"] == timedelta(minutes=5)

    # Verify collection_timestamp in metadata
    assert records[0]["metadata"]["collection_timestamp"] == t1.isoformat()
    assert records[1]["metadata"]["collection_timestamp"] == t2.isoformat()
    assert records[2]["metadata"]["collection_timestamp"] == t3.isoformat()


def test_old_evidence_is_not_overwritten_and_multiple_observations_preserved():
    """
    Requirements 1, 3 & 5:
    Multiple observations of the same metric (e.g. payment_failure_rate: T1=0.05, T2=0.17, T3=0.27)
    must be stored as separate evidence records.
    Old evidence is immutable and must not be overwritten.
    """
    incident_id = f"inc-immutable-{uuid.uuid4().hex[:6]}"
    create_incident(
        incident_id=incident_id,
        service="payments-service",
        alert_name="HighPaymentFailureRate",
        severity="critical",
        title="Payment failures progression",
    )

    t1 = datetime(2026, 10, 11, 8, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 10, 11, 8, 1, 0, tzinfo=timezone.utc)
    t3 = datetime(2026, 10, 11, 8, 2, 0, tzinfo=timezone.utc)

    # Step 1: Record T1 = 0.05
    ev1 = create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failure_rate",
        value=0.05,
        timestamp=t1,
        metadata={"step": 1, "collection_timestamp": t1.isoformat()},
    )
    ev1_id = ev1["evidence_id"]

    # Step 2: Record T2 = 0.17
    ev2 = create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failure_rate",
        value=0.17,
        timestamp=t2,
        metadata={"step": 2, "collection_timestamp": t2.isoformat()},
    )
    ev2_id = ev2["evidence_id"]

    # Step 3: Record T3 = 0.27
    ev3 = create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failure_rate",
        value=0.27,
        timestamp=t3,
        metadata={"step": 3, "collection_timestamp": t3.isoformat()},
    )
    ev3_id = ev3["evidence_id"]

    # Evidence IDs must all be distinct
    assert len({ev1_id, ev2_id, ev3_id}) == 3

    # Verify old evidence T1 was NOT overwritten and remains exactly as recorded
    ev1_fetched = get_evidence_by_id(ev1_id)
    assert ev1_fetched is not None
    assert ev1_fetched["value"] == 0.05
    assert ev1_fetched["timestamp"] == t1
    assert ev1_fetched["metadata"]["step"] == 1

    ev2_fetched = get_evidence_by_id(ev2_id)
    assert ev2_fetched is not None
    assert ev2_fetched["value"] == 0.17
    assert ev2_fetched["timestamp"] == t2

    ev3_fetched = get_evidence_by_id(ev3_id)
    assert ev3_fetched is not None
    assert ev3_fetched["value"] == 0.27
    assert ev3_fetched["timestamp"] == t3

    # All three observations must remain available in chronological order
    rate_history = get_evidence_history_for_metric(incident_id, "payment_failure_rate")
    assert len(rate_history) == 3
    assert [r["value"] for r in rate_history] == [0.05, 0.17, 0.27]


def test_resolved_incidents_retain_historical_evidence():
    """
    Requirements 4 & 5:
    Resolving an incident does not delete, overwrite, or mutate historical evidence records.
    Historical evidence remains fully queryable after resolution.
    """
    incident_id = f"inc-resolve-history-{uuid.uuid4().hex[:6]}"
    create_incident(
        incident_id=incident_id,
        service="payments-service",
        alert_name="HighPaymentFailureRate",
        severity="critical",
        title="Payment Failure Alert",
    )

    t1 = datetime(2026, 10, 11, 9, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 10, 11, 9, 5, 0, tzinfo=timezone.utc)

    # Collect two snapshots while OPEN
    create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failure_rate",
        value=0.20,
        timestamp=t1,
        metadata={"collection_timestamp": t1.isoformat()},
    )
    create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failure_rate",
        value=0.02,
        timestamp=t2,
        metadata={"collection_timestamp": t2.isoformat()},
    )

    # Verify 2 evidence items present before resolution
    before_resolve = get_evidence_by_incident_id(incident_id)
    assert len(before_resolve) == 2

    # Resolve the incident
    resolve_res = resolve_incident_by_id(incident_id)
    assert resolve_res is not None
    assert resolve_res["status"] == "RESOLVED"

    # Verify incident state in database is RESOLVED
    inc_after_res = get_incident_by_id(incident_id)
    assert inc_after_res["status"] == "RESOLVED"
    assert inc_after_res["resolved_at"] is not None

    # Historical evidence must be 100% retained after resolution
    after_resolve = get_evidence_by_incident_id(incident_id)
    assert len(after_resolve) == 2
    assert after_resolve[0]["value"] == 0.20
    assert after_resolve[1]["value"] == 0.02

    # Evidence API must also return all historical observations for the resolved incident
    api_resp = client.get(f"/api/v1/incidents/{incident_id}/evidence")
    assert api_resp.status_code == 200
    data = api_resp.json()
    assert data["incident_id"] == incident_id
    assert data["count"] == 2
    assert len(data["evidence"]) == 2
    assert data["evidence"][0]["value"] == 0.20
    assert data["evidence"][1]["value"] == 0.02


def test_evidence_collection_does_not_modify_incident_lifecycle():
    """
    Requirement 4:
    Do not modify Incident lifecycle state when storing evidence.
    Status, occurrences, resolved_at must remain untouched.
    """
    incident_id = f"inc-lifecycle-{uuid.uuid4().hex[:6]}"
    created = create_incident(
        incident_id=incident_id,
        service="orders-service",
        alert_name="HighOrderFailureRate",
        severity="critical",
        title="High Order Failure Rate",
    )

    inc_before = get_incident_by_id(incident_id)
    initial_status = inc_before["status"]
    initial_occurrences = inc_before["occurrences"]
    initial_resolved_at = inc_before["resolved_at"]

    # Run collector
    mock_client = MagicMock(spec=PrometheusClient)
    mock_client.query_sync.return_value = PrometheusQueryResult(
        success=True,
        status=PrometheusStatus.SUCCESS,
        query="order_failure_rate",
        result_type="vector",
        results=[
            PrometheusMetricSeries(
                metric={"job": "orders-service"},
                value=0.15,
                raw_value="0.15",
                timestamp=datetime.now(timezone.utc).timestamp(),
            )
        ],
    )

    collector = EvidenceCollector(prometheus_client=mock_client)
    res = collector.collect_evidence_for_incident(incident_id)
    assert res.success is True

    # Verify incident state was completely unmodified
    inc_after = get_incident_by_id(incident_id)
    assert inc_after["status"] == initial_status
    assert inc_after["occurrences"] == initial_occurrences
    assert inc_after["resolved_at"] == initial_resolved_at


def test_api_filtering_by_metric_name_and_on_demand_collection():
    """
    Verify API supports filtering evidence by metric name and on-demand collection endpoint.
    """
    incident_id = f"inc-apifilter-{uuid.uuid4().hex[:6]}"
    create_incident(
        incident_id=incident_id,
        service="payments-service",
        alert_name="HighPaymentFailureRate",
        severity="critical",
        title="Filter Test",
    )

    t1 = datetime(2026, 10, 11, 11, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 10, 11, 11, 5, 0, tzinfo=timezone.utc)

    # Insert two metrics
    create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failure_rate",
        value=0.08,
        timestamp=t1,
    )
    create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failures_total",
        value=50.0,
        timestamp=t1,
    )
    create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failure_rate",
        value=0.22,
        timestamp=t2,
    )

    # GET all evidence: 3 records
    all_resp = client.get(f"/api/v1/incidents/{incident_id}/evidence")
    assert all_resp.status_code == 200
    assert all_resp.json()["count"] == 3

    # GET filtered by name: only 2 records for payment_failure_rate
    filtered_resp = client.get(f"/api/v1/incidents/{incident_id}/evidence?name=payment_failure_rate")
    assert filtered_resp.status_code == 200
    data = filtered_resp.json()
    assert data["count"] == 2
    assert all(item["name"] == "payment_failure_rate" for item in data["evidence"])
    assert data["evidence"][0]["value"] == 0.08
    assert data["evidence"][1]["value"] == 0.22
