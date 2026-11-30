import uuid
import pytest
from unittest.mock import AsyncMock, patch
import httpx
from fastapi.testclient import TestClient

from app.main import app
from app.detection.poller import PrometheusAlertPoller, poller as global_poller
from app.db.repository import (
    create_incident,
    create_incident_alert,
    create_incident_evidence,
    get_active_incident_by_service_alert,
    get_incident_by_id,
    get_alerts_by_incident_id,
    get_evidence_by_incident_id,
    get_open_prometheus_incidents,
)
from app.incident.manager import resolve_incident_by_id

client = TestClient(app)


def test_poller_status_endpoint():
    """Verify GET /api/v1/poller/status reports poller state and metrics."""
    response = client.get("/api/v1/poller/status")
    assert response.status_code == 200
    data = response.json()
    assert "enabled" in data
    assert "running" in data
    assert "poll_interval_seconds" in data
    assert "prometheus_url" in data
    assert "alerts_fetched_last_cycle" in data
    assert "alerts_ingested_last_cycle" in data
    assert "total_polls" in data
    assert "total_alerts_ingested" in data


@pytest.mark.anyio
async def test_firing_prometheus_alert_creates_incident():
    """A firing Prometheus alert creates an incident in the database."""
    test_poller = PrometheusAlertPoller(enabled=True)
    unique_service = f"srv-fire-{uuid.uuid4().hex[:6]}"
    alert_name = "HighMemoryUsage"

    mock_alerts = [
        {
            "labels": {
                "alertname": alert_name,
                "service": unique_service,
                "severity": "critical",
            },
            "annotations": {
                "summary": "Memory consumption above 95%",
                "description": "Container memory limit exceeded",
            },
            "state": "firing",
            "activeAt": "2026-09-25T01:10:00.123456Z",
            "value": "95.5%",
        }
    ]

    with patch.object(test_poller, "_fetch_alerts", new_callable=AsyncMock) as mock_fetch:
        mock_fetch.return_value = mock_alerts
        result = await test_poller.poll_cycle()

    assert result["fetched"] == 1
    assert result["ingested"] == 1
    assert result["error"] is None

    # Verify incident exists in DB with status OPEN and occurrences=1
    persisted = get_active_incident_by_service_alert(unique_service, alert_name)
    assert persisted is not None
    assert persisted["status"] == "OPEN"
    assert persisted["occurrences"] == 1
    assert persisted["service"] == unique_service
    assert persisted["alert_name"] == alert_name


@pytest.mark.anyio
async def test_pending_alert_does_not_create_incident():
    """A pending alert from Prometheus does not create an incident."""
    test_poller = PrometheusAlertPoller(enabled=True)
    unique_service = f"srv-pend-{uuid.uuid4().hex[:6]}"
    alert_name = "PendingAlertCheck"

    mock_alerts = [
        {
            "labels": {
                "alertname": alert_name,
                "service": unique_service,
                "severity": "warning",
            },
            "annotations": {
                "summary": "Alert is pending evaluation threshold",
            },
            "state": "pending",
            "activeAt": "2026-09-25T01:15:00.000Z",
            "value": "0.04",
        }
    ]

    with patch.object(test_poller, "_fetch_alerts", new_callable=AsyncMock) as mock_fetch:
        mock_fetch.return_value = mock_alerts
        result = await test_poller.poll_cycle()

    assert result["fetched"] == 1
    assert result["ingested"] == 0

    # Ensure no incident was created
    persisted = get_active_incident_by_service_alert(unique_service, alert_name)
    assert persisted is None


@pytest.mark.anyio
async def test_repeated_polling_same_firing_alert_does_not_increment_occurrences():
    """
    Repeated polling of the same firing alert episode (same activeAt/labels)
    does not create duplicate incidents or increment occurrences every 10 seconds.
    """
    test_poller = PrometheusAlertPoller(enabled=True)
    unique_service = f"srv-dedup-{uuid.uuid4().hex[:6]}"
    alert_name = "DiskPressure"
    active_timestamp = "2026-09-25T01:20:00.555555Z"

    mock_alert = {
        "labels": {
            "alertname": alert_name,
            "service": unique_service,
            "severity": "critical",
        },
        "annotations": {
            "summary": "Disk I/O pressure high",
        },
        "state": "firing",
        "activeAt": active_timestamp,
        "value": "98%",
    }

    with patch.object(test_poller, "_fetch_alerts", new_callable=AsyncMock) as mock_fetch:
        mock_fetch.return_value = [mock_alert]

        # First poll cycle: should ingest alert and create incident
        res1 = await test_poller.poll_cycle()
        assert res1["fetched"] == 1
        assert res1["ingested"] == 1

        persisted1 = get_active_incident_by_service_alert(unique_service, alert_name)
        assert persisted1 is not None
        assert persisted1["occurrences"] == 1
        incident_id = persisted1["incident_id"]

        # Second poll cycle (10 seconds later, same firing alert): should be deduplicated
        res2 = await test_poller.poll_cycle()
        assert res2["fetched"] == 1
        assert res2["ingested"] == 0

        # Third poll cycle (20 seconds later): still deduplicated
        res3 = await test_poller.poll_cycle()
        assert res3["fetched"] == 1
        assert res3["ingested"] == 0

    # Verify database state: occurrences remained exactly 1
    persisted_final = get_incident_by_id(incident_id)
    assert persisted_final["status"] == "OPEN"
    assert persisted_final["occurrences"] == 1


@pytest.mark.anyio
async def test_distinct_firing_alert_episode_is_processed():
    """
    A distinct firing alert episode (new activeAt timestamp) is processed correctly
    and correlates to the active OPEN incident.
    """
    test_poller = PrometheusAlertPoller(enabled=True)
    unique_service = f"srv-episodes-{uuid.uuid4().hex[:6]}"
    alert_name = "NetworkFlapping"

    alert_episode_1 = {
        "labels": {
            "alertname": alert_name,
            "service": unique_service,
            "severity": "warning",
        },
        "annotations": {"summary": "Packet drops detected"},
        "state": "firing",
        "activeAt": "2026-09-25T01:30:00.000Z",
        "value": "12 drops/s",
    }

    alert_episode_2 = {
        "labels": {
            "alertname": alert_name,
            "service": unique_service,
            "severity": "warning",
        },
        "annotations": {"summary": "Packet drops detected again"},
        "state": "firing",
        "activeAt": "2026-09-25T01:35:00.000Z",
        "value": "18 drops/s",
    }

    with patch.object(test_poller, "_fetch_alerts", new_callable=AsyncMock) as mock_fetch:
        # First episode
        mock_fetch.return_value = [alert_episode_1]
        res1 = await test_poller.poll_cycle()
        assert res1["ingested"] == 1

        inc = get_active_incident_by_service_alert(unique_service, alert_name)
        assert inc["occurrences"] == 1
        inc_id = inc["incident_id"]

        # Second episode (different activeAt)
        mock_fetch.return_value = [alert_episode_2]
        res2 = await test_poller.poll_cycle()
        assert res2["ingested"] == 1

    # Verify correlated to existing OPEN incident, occurrences incremented to 2
    inc_after = get_incident_by_id(inc_id)
    assert inc_after["status"] == "OPEN"
    assert inc_after["occurrences"] == 2


@pytest.mark.anyio
async def test_prometheus_downtime_handled_gracefully():
    """Poller handles connection errors or downtime from Prometheus without crashing."""
    test_poller = PrometheusAlertPoller(enabled=True)

    with patch.object(test_poller, "_fetch_alerts", new_callable=AsyncMock) as mock_fetch:
        mock_fetch.side_effect = httpx.ConnectError("Connection refused by Prometheus")
        result = await test_poller.poll_cycle()

    # The engine does not crash; error is tracked
    assert result["fetched"] == 0
    assert result["ingested"] == 0
    assert "Connection refused" in result["error"]
    assert "Connection refused" in test_poller.last_error


@pytest.mark.anyio
async def test_poller_start_and_shutdown_clean():
    """Poller lifecycle: starts cleanly, handles duplicate start calls, and stops gracefully."""
    test_poller = PrometheusAlertPoller(poll_interval=1, enabled=True)

    # Clean initial state
    assert not test_poller._running
    assert test_poller._task is None

    # Start
    test_poller.start()
    assert test_poller._running
    assert test_poller._task is not None
    original_task = test_poller._task

    # Avoid starting multiple pollers in the same process
    test_poller.start()
    assert test_poller._task is original_task

    # Stop
    await test_poller.stop()
    assert not test_poller._running
    assert test_poller._task is None


@pytest.mark.anyio
async def test_alert_remains_firing_across_polls_and_is_not_resolved():
    """Alert remains firing across multiple polling cycles and is NOT resolved."""
    test_poller = PrometheusAlertPoller(enabled=True)
    unique_service = f"srv-remains-{uuid.uuid4().hex[:6]}"
    alert_name = "HighDiskReadLatency"
    active_ts = "2026-09-25T02:00:00.000Z"

    mock_alert = {
        "labels": {
            "alertname": alert_name,
            "service": unique_service,
            "severity": "critical",
            "instance": "host.docker.internal:8001",
        },
        "annotations": {
            "summary": "Disk read latency > 200ms",
        },
        "state": "firing",
        "activeAt": active_ts,
        "value": "240ms",
    }

    with patch.object(test_poller, "_fetch_alerts", new_callable=AsyncMock) as mock_fetch:
        mock_fetch.return_value = [mock_alert]

        # Poll 1: Ingests alert and creates OPEN incident
        res1 = await test_poller.poll_cycle()
        assert res1["ingested"] == 1
        assert res1["resolved"] == 0

        persisted1 = get_active_incident_by_service_alert(unique_service, alert_name)
        assert persisted1 is not None
        assert persisted1["status"] == "OPEN"
        assert persisted1["resolved_at"] is None
        assert persisted1["occurrences"] == 1
        incident_id = persisted1["incident_id"]

        # Poll 2: Still firing — must remain OPEN and NOT be resolved
        res2 = await test_poller.poll_cycle()
        assert res2["ingested"] == 0
        assert res2["resolved"] == 0

        persisted2 = get_incident_by_id(incident_id)
        assert persisted2["status"] == "OPEN"
        assert persisted2["resolved_at"] is None
        assert persisted2["occurrences"] == 1

        # Poll 3: Still firing — must remain OPEN
        res3 = await test_poller.poll_cycle()
        assert res3["ingested"] == 0
        assert res3["resolved"] == 0

        persisted3 = get_incident_by_id(incident_id)
        assert persisted3["status"] == "OPEN"
        assert persisted3["resolved_at"] is None
        assert persisted3["occurrences"] == 1


@pytest.mark.anyio
async def test_alert_disappears_from_successful_poll_resolves_open_incident():
    """
    When an alert disappears from a successful Prometheus poll, its corresponding
    OPEN incident is automatically resolved, setting resolved_at and preserving occurrences.
    """
    test_poller = PrometheusAlertPoller(enabled=True)
    unique_service = f"srv-resolve-{uuid.uuid4().hex[:6]}"
    alert_name = "HighPaymentFailureRate"
    active_ts = "2026-09-25T02:05:00.000Z"

    mock_alert = {
        "labels": {
            "alertname": alert_name,
            "service": unique_service,
            "severity": "critical",
            "instance": "host.docker.internal:8002",
        },
        "annotations": {
            "summary": "High payment failure rate detected",
            "description": "Payment failure rate is 0.20 failures/s",
        },
        "state": "firing",
        "activeAt": active_ts,
        "value": "0.20",
    }

    with patch.object(test_poller, "_fetch_alerts", new_callable=AsyncMock) as mock_fetch:
        # Poll 1: Alert is firing -> creates OPEN incident
        mock_fetch.return_value = [mock_alert]
        res1 = await test_poller.poll_cycle()
        assert res1["ingested"] == 1
        assert res1["resolved"] == 0

        open_inc = get_active_incident_by_service_alert(unique_service, alert_name)
        assert open_inc is not None
        assert open_inc["status"] == "OPEN"
        assert open_inc["resolved_at"] is None
        assert open_inc["occurrences"] == 1
        incident_id = open_inc["incident_id"]

        # Poll 2: Alert clears / disappears from Prometheus (empty alert list returned)
        mock_fetch.return_value = []
        res2 = await test_poller.poll_cycle()
        assert res2["fetched"] == 0
        assert res2["ingested"] == 0
        assert res2["resolved"] == 1

    # Verify incident in DB is now RESOLVED
    persisted = get_incident_by_id(incident_id)
    assert persisted is not None
    assert persisted["status"] == "RESOLVED"
    assert persisted["resolved_at"] is not None
    assert persisted["occurrences"] == 1

    # Verify correlated alerts history in incident_alerts is preserved
    raw_alerts = get_alerts_by_incident_id(incident_id)
    assert len(raw_alerts) == 1
    assert raw_alerts[0]["alert_name"] == alert_name
    assert raw_alerts[0]["service"] == unique_service


@pytest.mark.anyio
async def test_prometheus_polling_failure_does_not_resolve_incidents():
    """
    If Prometheus polling temporarily fails (network error / unreachable),
    the synchronization must NOT interpret this as alerts disappearing and must NOT resolve incidents.
    """
    test_poller = PrometheusAlertPoller(enabled=True)
    unique_service = f"srv-failnet-{uuid.uuid4().hex[:6]}"
    alert_name = "CpuSaturation"

    mock_alert = {
        "labels": {
            "alertname": alert_name,
            "service": unique_service,
            "severity": "critical",
        },
        "annotations": {"summary": "CPU saturation above 98%"},
        "state": "firing",
        "activeAt": "2026-09-25T02:10:00.000Z",
        "value": "99%",
    }

    with patch.object(test_poller, "_fetch_alerts", new_callable=AsyncMock) as mock_fetch:
        # Poll 1: Alert is firing -> creates OPEN incident
        mock_fetch.return_value = [mock_alert]
        await test_poller.poll_cycle()

        inc = get_active_incident_by_service_alert(unique_service, alert_name)
        assert inc is not None
        assert inc["status"] == "OPEN"
        incident_id = inc["incident_id"]

        # Poll 2: Prometheus query fails with ConnectError
        mock_fetch.side_effect = httpx.ConnectError("Connection to Prometheus failed")
        res2 = await test_poller.poll_cycle()

        assert res2["error"] is not None
        assert res2["resolved"] == 0

    # Ensure incident remained OPEN and was NOT resolved
    persisted = get_incident_by_id(incident_id)
    assert persisted["status"] == "OPEN"
    assert persisted["resolved_at"] is None
    assert persisted["occurrences"] == 1


@pytest.mark.anyio
@pytest.mark.parametrize("first_snapshot", ["firing", "cleared"])
async def test_restart_recovers_persisted_incident_and_preserves_evidence(first_snapshot):
    service = f"srv-restart-{uuid.uuid4().hex[:6]}"
    alert_name = "RestartLifecycle"
    alert = {
        "labels": {"service": service, "alertname": alert_name, "instance": "local"},
        "state": "firing",
        "activeAt": "2026-09-25T01:20:00Z",
    }
    initial = PrometheusAlertPoller()
    with patch.object(initial, "_fetch_alerts", new_callable=AsyncMock, return_value=[alert]):
        assert (await initial.poll_cycle())["ingested"] == 1
    incident_id = get_active_incident_by_service_alert(service, alert_name)["incident_id"]
    saved = create_incident_evidence(
        incident_id=incident_id, evidence_type="metric", source="prometheus", name="worker_load", value=5,
    )
    webhook_id = f"inc-webhook-{uuid.uuid4().hex[:6]}"
    create_incident(incident_id=webhook_id, service=service, alert_name="WebhookOnly", severity="warning", title="Webhook event")
    create_incident_alert(incident_id=webhook_id, service=service, alert_name="WebhookOnly", severity="warning", status="firing")

    restarted = PrometheusAlertPoller(enabled=True)
    with (
        patch.object(restarted, "_run_loop", new_callable=AsyncMock),
        patch("app.detection.poller.get_open_prometheus_incidents", side_effect=lambda: [
            item for item in get_open_prometheus_incidents() if item["service"] == service
        ]),
    ):
        restarted.start()
        try:
            with patch.object(restarted, "_fetch_alerts", new_callable=AsyncMock) as fetch:
                fetch.side_effect = httpx.ConnectError("Prometheus unavailable after restart")
                assert (await restarted.poll_cycle())["error"]
                assert get_incident_by_id(incident_id)["status"] == "OPEN"

                fetch.side_effect = None
                if first_snapshot == "firing":
                    fetch.return_value = [alert, alert]
                    assert (await restarted.poll_cycle())["ingested"] == 0
                    assert get_incident_by_id(incident_id)["status"] == "OPEN"

                fetch.return_value = []
                result = await restarted.poll_cycle()
                assert result["error"] is None
                assert result["resolved"] == 1
        finally:
            await restarted.stop()

    incident = get_incident_by_id(incident_id)
    assert incident["status"] == "RESOLVED"
    assert incident["occurrences"] == 1
    assert get_incident_by_id(webhook_id)["status"] == "OPEN"
    assert len(get_alerts_by_incident_id(incident_id)) == 1
    assert [item["evidence_id"] for item in get_evidence_by_incident_id(incident_id)] == [saved["evidence_id"]]


@pytest.mark.anyio
async def test_incomplete_prometheus_success_response_cannot_resolve_incident():
    service = f"srv-malformed-{uuid.uuid4().hex[:6]}"
    alert_name = "MalformedLifecycle"
    alert = {"labels": {"service": service, "alertname": alert_name}, "state": "firing", "activeAt": "2026-09-25T01:20:00Z"}
    test_poller = PrometheusAlertPoller()
    with patch.object(test_poller, "_fetch_alerts", new_callable=AsyncMock, return_value=[alert]):
        assert (await test_poller.poll_cycle())["ingested"] == 1
    incident_id = get_active_incident_by_service_alert(service, alert_name)["incident_id"]
    response = httpx.Response(200, json={"status": "success", "data": {}}, request=httpx.Request("GET", "http://localhost/api/v1/alerts"))
    with patch("httpx.AsyncClient.get", new_callable=AsyncMock, return_value=response):
        result = await test_poller.poll_cycle()
    assert "invalid alert snapshot" in result["error"]
    assert result["resolved"] == 0
    assert get_incident_by_id(incident_id)["status"] == "OPEN"


@pytest.mark.anyio
async def test_already_resolved_incidents_not_modified_again():
    """
    An incident that is already RESOLVED is not modified or updated again during subsequent polls.
    """
    test_poller = PrometheusAlertPoller(enabled=True)
    unique_service = f"srv-alreadyres-{uuid.uuid4().hex[:6]}"
    alert_name = "ThreadStarvation"

    mock_alert = {
        "labels": {
            "alertname": alert_name,
            "service": unique_service,
            "severity": "critical",
        },
        "annotations": {"summary": "Thread pool starved"},
        "state": "firing",
        "activeAt": "2026-09-25T02:15:00.000Z",
        "value": "100%",
    }

    with patch.object(test_poller, "_fetch_alerts", new_callable=AsyncMock) as mock_fetch:
        # Poll 1: Alert firing creates OPEN incident
        mock_fetch.return_value = [mock_alert]
        await test_poller.poll_cycle()

        inc = get_active_incident_by_service_alert(unique_service, alert_name)
        incident_id = inc["incident_id"]

        # Manually resolve the incident
        manual_res = resolve_incident_by_id(incident_id)
        assert manual_res["action"] == "RESOLVED"
        initial_resolved_at = manual_res["resolved_at"]

        # Poll 2: Alert disappears
        mock_fetch.return_value = []
        res2 = await test_poller.poll_cycle()
        # Incident was already resolved so it should not be counted as newly resolved
        assert res2["resolved"] == 0

        # Verify resolved_at did NOT change
        after_poll2 = get_incident_by_id(incident_id)
        assert after_poll2["status"] == "RESOLVED"
        assert after_poll2["resolved_at"] == initial_resolved_at

        # Poll 3: Subsequent poll with no alerts — does not touch the incident
        res3 = await test_poller.poll_cycle()
        assert res3["resolved"] == 0

        after_poll3 = get_incident_by_id(incident_id)
        assert after_poll3["status"] == "RESOLVED"
        assert after_poll3["resolved_at"] == initial_resolved_at


@pytest.mark.anyio
async def test_example_polling_lifecycle_firing_open_still_firing_disappears_resolved():
    """
    Complete lifecycle demonstration:
    firing -> OPEN -> still firing -> OPEN -> disappears -> RESOLVED
    """
    test_poller = PrometheusAlertPoller(enabled=True)
    unique_service = f"srv-lifecycle-{uuid.uuid4().hex[:6]}"
    alert_name = "PaymentGateway5xx"

    alert_episode = {
        "labels": {
            "alertname": alert_name,
            "service": unique_service,
            "severity": "critical",
            "instance": "host.docker.internal:8002",
        },
        "annotations": {
            "summary": "Gateway returned 502/504 errors",
        },
        "state": "firing",
        "activeAt": "2026-09-25T02:20:00.000Z",
        "value": "12 errors/s",
    }

    with patch.object(test_poller, "_fetch_alerts", new_callable=AsyncMock) as mock_fetch:
        # Step 1: Alert begins firing -> Ingested as OPEN incident
        mock_fetch.return_value = [alert_episode]
        res1 = await test_poller.poll_cycle()
        assert res1["ingested"] == 1
        assert res1["resolved"] == 0

        inc1 = get_active_incident_by_service_alert(unique_service, alert_name)
        assert inc1 is not None
        assert inc1["status"] == "OPEN"
        assert inc1["occurrences"] == 1
        assert inc1["resolved_at"] is None
        inc_id = inc1["incident_id"]

        # Step 2: Next poll cycle, alert is STILL firing -> Remains OPEN, occurrences not duplicated
        res2 = await test_poller.poll_cycle()
        assert res2["ingested"] == 0
        assert res2["resolved"] == 0

        inc2 = get_incident_by_id(inc_id)
        assert inc2["status"] == "OPEN"
        assert inc2["occurrences"] == 1
        assert inc2["resolved_at"] is None

        # Step 3: Next poll cycle, alert disappears -> Incident is automatically RESOLVED
        mock_fetch.return_value = []
        res3 = await test_poller.poll_cycle()
        assert res3["ingested"] == 0
        assert res3["resolved"] == 1

        inc3 = get_incident_by_id(inc_id)
        assert inc3["status"] == "RESOLVED"
        assert inc3["resolved_at"] is not None
        assert inc3["occurrences"] == 1

        # Step 4: Subsequent poll cycles -> Incident remains RESOLVED and is not modified again
        res4 = await test_poller.poll_cycle()
        assert res4["ingested"] == 0
        assert res4["resolved"] == 0

        inc4 = get_incident_by_id(inc_id)
        assert inc4["status"] == "RESOLVED"
        assert inc4["resolved_at"] == inc3["resolved_at"]
        assert inc4["occurrences"] == 1
