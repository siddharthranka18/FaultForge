import pytest
import httpx
import psycopg
from fastapi.testclient import TestClient
from unittest.mock import patch, MagicMock
from app.main import app
from app.metrics import payment_gateway_responses_total

client = TestClient(app)

def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["service"] == "payments-service"


def test_database_failure_is_visible_even_when_payment_api_is_reachable():
    with patch("app.db.database.psycopg.connect", side_effect=psycopg.OperationalError("test DSN must stay private")):
        assert client.get("/health").status_code == 200
        database_health = client.get("/health/db")
        metrics = client.get("/metrics")

    assert database_health.status_code == 503
    assert database_health.json()["detail"]["database"] == "unreachable"
    assert "test DSN" not in database_health.text
    assert "payment_database_up 0.0" in metrics.text


@pytest.mark.parametrize(("simulated", "gateway_status", "expected_status"), [
    (True, 503, "FAILED"),
    (False, 503, "FAILED"),
    (False, 200, "SUCCESS"),
])
def test_payment_gateway_status_records_only_actual_upstream_responses(simulated, gateway_status, expected_status):
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    pending = (1, 1, 10, "PENDING", None, None, now, now)
    sample = payment_gateway_responses_total.labels(status_code="503")
    before = sample._value.get()

    def update(payment_id, status, transaction_reference=None, failure_reason=None):
        return (payment_id, 1, 10, status, transaction_reference, failure_reason, now, now)

    with (
        patch("app.main.PAYMENT_GATEWAY_URL", "http://127.0.0.1:18005/payments"),
        patch("app.main._payment_failure_enabled", return_value=False),
        patch("app.main.get_payment_by_id", return_value=pending),
        patch("app.main.update_payment_status", side_effect=update),
        patch("app.main.httpx.post", return_value=httpx.Response(gateway_status)) as gateway,
    ):
        response = client.post(f"/payments/1/process?simulate_failure={str(simulated).lower()}")

    assert response.status_code == 200
    assert response.json()["status"] == expected_status
    assert gateway.call_count == (0 if simulated else 1)
    assert sample._value.get() - before == (1 if not simulated and gateway_status == 503 else 0)
