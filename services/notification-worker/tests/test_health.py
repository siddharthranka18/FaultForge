"""
test_health.py

Unit tests for the notification-worker FastAPI application.

These tests use httpx TestClient and mock external dependencies (Redis, PostgreSQL)
so they can run in CI without live services.
"""

import json
import pytest
from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

from app.main import app


client = TestClient(app)


# ---------------------------------------------------------------------------
# GET /health
# ---------------------------------------------------------------------------

class TestHealthEndpoint:
    def test_health_ok(self):
        response = client.get("/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"
        assert data["service"] == "notification-worker"


def test_queue_metrics_distinguish_worker_absence_from_redis_failure():
    from redis import ConnectionError

    connection = MagicMock()
    redis = connection.__enter__.return_value
    redis.llen.return_value = 7
    redis.exists.return_value = 0
    with patch("app.main.connect_redis", return_value=connection):
        response = client.get("/metrics")
    assert "notification_queue_depth 7.0" in response.text
    assert "notification_worker_heartbeat_up 0.0" in response.text

    with patch("app.main.connect_redis", side_effect=ConnectionError):
        response = client.get("/metrics")
    assert response.status_code == 200
    assert "notification_queue_depth" not in response.text
    assert "notification_worker_heartbeat_up" not in response.text


# ---------------------------------------------------------------------------
# GET /health/db
# ---------------------------------------------------------------------------

class TestHealthDbEndpoint:
    def test_db_health_ok(self):
        """Mocks a successful DB connection."""
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_cursor.__enter__ = MagicMock(return_value=mock_cursor)
        mock_cursor.__exit__ = MagicMock(return_value=False)
        mock_conn.cursor.return_value = mock_cursor

        with patch("app.api.health.get_connection") as mock_get_conn:
            mock_get_conn.return_value.__enter__ = MagicMock(return_value=mock_conn)
            mock_get_conn.return_value.__exit__ = MagicMock(return_value=False)
            response = client.get("/health/db")

        assert response.status_code == 200
        assert response.json()["database"] == "connected"

    def test_db_health_failure_returns_503(self):
        """Returns 503 when the DB is unreachable."""
        with patch("app.api.health.get_connection") as mock_get_conn:
            mock_get_conn.side_effect = Exception("connection refused")
            response = client.get("/health/db")

        assert response.status_code == 503
        assert "Database connection failed" in response.json()["detail"]


# ---------------------------------------------------------------------------
# GET /health/redis
# ---------------------------------------------------------------------------

class TestHealthRedisEndpoint:
    def test_redis_health_ok(self):
        """Mocks a successful Redis ping."""
        mock_client = MagicMock()
        with patch("app.api.health.connect_redis", return_value=mock_client):
            response = client.get("/health/redis")

        assert response.status_code == 200
        assert response.json()["redis"] == "connected"

    def test_redis_health_failure_returns_503(self):
        """Returns 503 when Redis is unreachable."""
        with patch("app.api.health.connect_redis") as mock_connect:
            mock_connect.side_effect = Exception("Connection refused")
            response = client.get("/health/redis")

        assert response.status_code == 503
        assert "Redis connection failed" in response.json()["detail"]


# ---------------------------------------------------------------------------
# POST /notifications — schema validation
# ---------------------------------------------------------------------------

class TestPostNotificationsValidation:
    def test_invalid_payload_returns_422(self):
        response = client.post("/notifications", json={})
        assert response.status_code == 422

    def test_invalid_order_id_returns_422(self):
        response = client.post(
            "/notifications",
            json={
                "event_id": "evt-001",
                "order_id": -1,  # must be > 0
                "recipient": "test@example.com",
                "notification_type": "PAYMENT_SUCCESS",
                "message": "Test",
            },
        )
        assert response.status_code == 422

    def test_invalid_notification_type_returns_422(self):
        response = client.post(
            "/notifications",
            json={
                "event_id": "evt-001",
                "order_id": 1,
                "recipient": "test@example.com",
                "notification_type": "INVALID_TYPE",
                "message": "Test",
            },
        )
        assert response.status_code == 422

    def test_empty_event_id_returns_422(self):
        response = client.post(
            "/notifications",
            json={
                "event_id": "",
                "order_id": 1,
                "recipient": "test@example.com",
                "notification_type": "PAYMENT_SUCCESS",
                "message": "Test",
            },
        )
        assert response.status_code == 422


# ---------------------------------------------------------------------------
# POST /notifications — successful queuing
# ---------------------------------------------------------------------------

VALID_JOB = {
    "event_id": "evt-test-001",
    "order_id": 1,
    "recipient": "customer@example.com",
    "notification_type": "PAYMENT_SUCCESS",
    "message": "Payment successful for order #1",
}


class TestPostNotificationsQueuing:
    def test_valid_job_returns_202(self):
        mock_client = MagicMock()
        with (
            patch("app.api.health.create_notification") as mock_create,
            patch("app.api.health.connect_redis", return_value=mock_client),
            patch("app.api.health.enqueue_notification"),
        ):
            response = client.post("/notifications", json=VALID_JOB)

        assert response.status_code == 202
        mock_create.assert_called_once()
        data = response.json()
        assert data["status"] == "queued"
        assert data["event_id"] == "evt-test-001"

    def test_valid_job_calls_enqueue(self):
        mock_client = MagicMock()
        with (
            patch("app.api.health.create_notification"),
            patch("app.api.health.connect_redis", return_value=mock_client),
            patch("app.api.health.enqueue_notification") as mock_enqueue,
        ):
            client.post("/notifications", json=VALID_JOB)
            mock_enqueue.assert_called_once()

    def test_db_unavailable_returns_503_before_redis(self):
        with (
            patch("app.api.health.create_notification", side_effect=Exception("DB down")),
            patch("app.api.health.connect_redis") as mock_redis,
        ):
            response = client.post("/notifications", json=VALID_JOB)
        assert response.status_code == 503
        mock_redis.assert_not_called()

    def test_redis_unavailable_returns_503_after_db_outbox_write(self):
        with (
            patch("app.api.health.create_notification") as mock_create,
            patch("app.api.health.connect_redis", side_effect=Exception("Redis down")),
        ):
            response = client.post("/notifications", json=VALID_JOB)
        assert response.status_code == 503
        mock_create.assert_called_once()


# ---------------------------------------------------------------------------
# NotificationJob schema validation (pure Pydantic, no HTTP)
# ---------------------------------------------------------------------------

class TestNotificationJobSchema:
    def test_valid_job_parses(self):
        from app.schemas import NotificationJob, NotificationType
        job = NotificationJob(**VALID_JOB)
        assert job.event_id == "evt-test-001"
        assert job.order_id == 1
        assert job.notification_type == NotificationType.PAYMENT_SUCCESS
        assert job.retry_count == 0  # default

    def test_retry_count_defaults_to_zero(self):
        from app.schemas import NotificationJob
        job = NotificationJob(**VALID_JOB)
        assert job.retry_count == 0

    def test_all_notification_types_valid(self):
        from app.schemas import NotificationJob, NotificationType
        for ntype in NotificationType:
            payload = {**VALID_JOB, "notification_type": ntype.value}
            job = NotificationJob(**payload)
            assert job.notification_type == ntype


# ---------------------------------------------------------------------------
# Worker processing logic
# ---------------------------------------------------------------------------

class TestWorkerProcessing:
    def _make_job_dict(self, event_id="evt-worker-001", retry_count=0):
        return {**VALID_JOB, "event_id": event_id, "retry_count": retry_count}

    def test_successful_processing(self):
        """A new job should be created, set to PROCESSING, then SENT."""
        from app.worker import process_job

        with patch("app.worker.get_notification_by_event_id", return_value=None), \
             patch("app.worker.create_notification") as mock_create, \
             patch("app.worker.update_notification_status") as mock_update, \
             patch("app.worker.send_notification"):  # no exception = success

            process_job(self._make_job_dict())

        # Should update to PROCESSING then SENT
        calls = [str(c) for c in mock_update.call_args_list]
        assert any("PROCESSING" in c for c in calls)
        assert any("SENT" in c for c in calls)

    def test_duplicate_sent_event_is_ignored(self):
        """If the DB shows the event is already SENT, do nothing."""
        from app.worker import process_job

        # Build a mock tuple where index 6 = 'SENT'
        mock_row = (1, "evt-worker-001", 1, "r@r.com", "PAYMENT_SUCCESS",
                    "msg", "SENT", 0, None, None, None)

        with patch("app.worker.get_notification_by_event_id", return_value=mock_row), \
             patch("app.worker.create_notification") as mock_create, \
             patch("app.worker.update_notification_status") as mock_update, \
             patch("app.worker.send_notification") as mock_send:

            process_job(self._make_job_dict())

        mock_create.assert_not_called()
        mock_update.assert_not_called()
        mock_send.assert_not_called()

    def test_provider_failure_increments_retry(self):
        """A provider failure should increment retry_count in DB."""
        from app.worker import process_job

        with patch("app.worker.get_notification_by_event_id", return_value=None), \
             patch("app.worker.create_notification"), \
             patch("app.worker.update_notification_status"), \
             patch("app.worker.send_notification", side_effect=RuntimeError("fail")), \
             patch("app.worker.record_delivery_failure") as mock_failure:

            # Mock increment_retry_count to return a tuple with retry_count=1 at index 7
            mock_failure.return_value = (1, "evt", 1, "r@r.com", "PAYMENT_SUCCESS",
                                         "msg", "PENDING", 1, None, None, None)
            retry = process_job(self._make_job_dict(retry_count=0))

        mock_failure.assert_called_once()
        assert retry["retry_count"] == 1

    def test_max_retry_marks_failed(self):
        """When retry_count reaches MAX_RETRIES, mark as FAILED (not requeue)."""
        from app import config as cfg
        from app.worker import process_job

        max_r = cfg.MAX_RETRIES

        with patch("app.worker.get_notification_by_event_id", return_value=None), \
             patch("app.worker.create_notification"), \
             patch("app.worker.update_notification_status"), \
             patch("app.worker.send_notification", side_effect=RuntimeError("fail")), \
             patch("app.worker.record_delivery_failure") as mock_failure:

            # Simulate reaching exactly MAX_RETRIES after increment
            mock_failure.return_value = (1, "evt", 1, "r@r.com", "PAYMENT_SUCCESS",
                                         "msg", "FAILED", max_r, None, None, None)
            assert process_job(self._make_job_dict(retry_count=max_r - 1)) is None

        mock_failure.assert_called_once_with("evt-worker-001", "fail", max_r)

    def test_database_error_after_provider_acceptance_is_not_a_delivery_failure(self):
        from psycopg import OperationalError
        from app.worker import process_job

        with (
            patch("app.worker.get_notification_by_event_id", return_value=None),
            patch("app.worker.create_notification"),
            patch("app.worker.update_notification_status", side_effect=[MagicMock(), OperationalError("db offline")]),
            patch("app.worker.send_notification"),
            patch("app.worker.record_delivery_failure") as record_failure,
        ):
            with pytest.raises(OperationalError, match="db offline"):
                process_job(self._make_job_dict())
        record_failure.assert_not_called()


class TestControlledFailureInjection:
    @pytest.mark.parametrize("status_code", [200, 429, None])
    def test_configured_provider_counts_only_observed_http_responses(self, status_code):
        import httpx
        from prometheus_client import REGISTRY
        from app.schemas import NotificationJob
        from app.worker import send_notification

        metric = "notification_provider_responses_total"
        labels = {"status_code": "429"}
        before = REGISTRY.get_sample_value(metric, labels)
        with (
            patch("app.worker.config.NOTIFICATION_PROVIDER_URL", "http://127.0.0.1:18006/notifications"),
            patch("app.worker._notification_failure_enabled", return_value=False),
            patch("app.worker.httpx.post") as post,
        ):
            if status_code is None:
                post.side_effect = httpx.ConnectError("offline")
                with pytest.raises(RuntimeError, match="without an HTTP response"):
                    send_notification(NotificationJob(**VALID_JOB))
            elif status_code == 429:
                post.return_value = httpx.Response(429)
                with pytest.raises(RuntimeError, match="HTTP 429"):
                    send_notification(NotificationJob(**VALID_JOB))
            else:
                post.return_value = httpx.Response(200)
                send_notification(NotificationJob(**VALID_JOB))

        assert REGISTRY.get_sample_value(metric, labels) - before == (1 if status_code == 429 else 0)
        from hashlib import sha256
        assert post.call_args.kwargs["headers"]["Idempotency-Key"] == sha256(VALID_JOB["event_id"].encode()).hexdigest()

    def test_send_notification_success_when_flag_false(self):
        """When SIMULATE_NOTIFICATION_FAILURE is false, send_notification succeeds."""
        from app.worker import send_notification
        from app.schemas import NotificationJob

        job = NotificationJob(**VALID_JOB)
        with patch("app.worker._notification_failure_enabled", return_value=False):
            # Should not raise
            send_notification(job)

    def test_send_notification_fails_when_flag_true(self):
        """When SIMULATE_NOTIFICATION_FAILURE is true, send_notification raises RuntimeError."""
        from app.worker import send_notification
        from app.schemas import NotificationJob

        job = NotificationJob(**VALID_JOB)
        with patch("app.worker._notification_failure_enabled", return_value=True):
            with pytest.raises(RuntimeError) as excinfo:
                send_notification(job)
            assert "[FAULT INJECTION]" in str(excinfo.value)


class TestBackoffDlqAndOutbox:
    def test_compute_retry_backoff_seconds_exponential(self):
        from app import config as cfg
        from app.worker import compute_retry_backoff_seconds

        with patch.object(cfg, "RETRY_BACKOFF_BASE_SECONDS", 1.0), patch.object(cfg, "RETRY_BACKOFF_MAX_SECONDS", 5.0):
            assert compute_retry_backoff_seconds(1) == 1.0
            assert compute_retry_backoff_seconds(2) == 2.0
            assert compute_retry_backoff_seconds(3) == 4.0
            assert compute_retry_backoff_seconds(4) == 5.0

    def test_finish_notification_schedules_delayed_zset_when_delay_positive(self):
        from app.queue.redis_client import finish_notification

        mock_redis = MagicMock()
        finish_notification(mock_redis, '{"event_id":"e1"}', retry={"event_id": "e1", "retry_count": 1}, delay_seconds=2.0)
        mock_redis.eval.assert_called_once()
        args = mock_redis.eval.call_args.args
        assert "ZADD" in args[0]

    def test_dead_letter_notification_uses_dlq_lua(self):
        from app.queue.redis_client import dead_letter_notification

        mock_redis = MagicMock()
        mock_redis.eval.return_value = 1
        moved = dead_letter_notification(mock_redis, "bad-json", "invalid_json")
        assert moved == 1
        mock_redis.eval.assert_called_once()

    def test_sweep_stale_pending_outbox_requeues_missing_events(self):
        from app.worker import sweep_stale_pending_outbox

        stale = [
            (1, "evt-missing", 10, "a@b.com", "PAYMENT_SUCCESS", "hi", "PENDING", 0, None, None, None),
            (2, "evt-present", 11, "a@b.com", "PAYMENT_SUCCESS", "hi", "PENDING", 0, None, None, None),
        ]
        mock_redis = MagicMock()
        with (
            patch("app.worker.get_stale_pending_notifications", return_value=stale),
            patch("app.worker.active_event_ids_in_redis", return_value={"evt-present"}),
            patch("app.worker.enqueue_notification") as mock_enq,
        ):
            count = sweep_stale_pending_outbox(mock_redis)

        assert count == 1
        mock_enq.assert_called_once()
        assert mock_enq.call_args.args[1]["event_id"] == "evt-missing"
