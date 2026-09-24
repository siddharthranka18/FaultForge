import uuid
import pytest
from unittest.mock import AsyncMock, patch
import httpx
from fastapi.testclient import TestClient

from app.main import app
from app.detection.poller import PrometheusAlertPoller, poller as global_poller
from app.db.repository import get_active_incident_by_service_alert, get_incident_by_id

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
