from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
import httpx
import pytest

from app.clients.prometheus import (
    PrometheusClient,
    PrometheusStatus,
    PrometheusQueryResult,
    PrometheusMetricSeries,
)
from app.config import PROMETHEUS_URL


def test_client_initialization_defaults():
    """Client defaults to app.config.PROMETHEUS_URL and default timeout."""
    client = PrometheusClient()
    assert client.base_url == PROMETHEUS_URL.rstrip("/")
    assert client.timeout == 5.0

    # Strips trailing slash
    custom = PrometheusClient(base_url="http://custom-prom:9090/", timeout=12.5)
    assert custom.base_url == "http://custom-prom:9090"
    assert custom.timeout == 12.5


@pytest.mark.anyio
async def test_instant_query_vector_success_async():
    """Successful instant vector query parses metrics, values, and timestamps."""
    client = PrometheusClient(base_url="http://mock-prom:9090")

    mock_payload = {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [
                {
                    "metric": {
                        "__name__": "payment_failures_total",
                        "service": "payments-service",
                        "instance": "host.docker.internal:8002",
                    },
                    "value": [1791608039.123, "0.25"],
                },
                {
                    "metric": {
                        "__name__": "payment_failures_total",
                        "service": "orders-service",
                        "instance": "host.docker.internal:8001",
                    },
                    "value": [1791608039.123, "0.01"],
                },
            ],
        },
    }

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = mock_payload

    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = mock_resp

        result = await client.query("payment_failures_total")

        assert result.success is True
        assert result.status == PrometheusStatus.SUCCESS
        assert result.query == "payment_failures_total"
        assert result.result_type == "vector"
        assert result.has_data is True
        assert result.is_empty is False
        assert result.series_count == 2

        # Check first series
        first = result.results[0]
        assert first.metric_name == "payment_failures_total"
        assert first.labels["service"] == "payments-service"
        assert first.value == 0.25
        assert first.raw_value == "0.25"
        assert first.timestamp == 1791608039.123
        assert result.first_value == 0.25

        # Check second series
        second = result.results[1]
        assert second.labels["service"] == "orders-service"
        assert second.value == 0.01

        # Check request parameters
        mock_get.assert_called_once()
        args, kwargs = mock_get.call_args
        assert args[0] == "http://mock-prom:9090/api/v1/query"
        assert kwargs["params"] == {"query": "payment_failures_total"}


@pytest.mark.anyio
async def test_instant_query_empty_result():
    """Empty result returns success=True with is_empty=True and empty series list."""
    client = PrometheusClient(base_url="http://mock-prom:9090")

    mock_payload = {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [],
        },
    }

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = mock_payload

    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = mock_resp

        result = await client.query("non_existent_metric{job='unknown'}")

        assert result.success is True
        assert result.status == PrometheusStatus.SUCCESS
        assert result.is_empty is True
        assert result.has_data is False
        assert result.series_count == 0
        assert result.first_value is None
        assert result.first_metric is None
        assert result.error_message is None


@pytest.mark.anyio
async def test_instant_query_scalar_and_matrix_parsing():
    """Scalar and matrix Prometheus result types are parsed into structured models."""
    client = PrometheusClient(base_url="http://mock-prom:9090")

    # 1. Scalar query (e.g. time() or scalar(rate(...)))
    scalar_payload = {
        "status": "success",
        "data": {
            "resultType": "scalar",
            "result": [1791608000.0, "42.0"],
        },
    }
    mock_scalar_resp = MagicMock()
    mock_scalar_resp.status_code = 200
    mock_scalar_resp.json.return_value = scalar_payload

    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = mock_scalar_resp
        scalar_res = await client.query("scalar_expr")

        assert scalar_res.success is True
        assert scalar_res.result_type == "scalar"
        assert scalar_res.first_value == 42.0
        assert scalar_res.results[0].timestamp == 1791608000.0

    # 2. Matrix query (range query subexpression)
    matrix_payload = {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [
                {
                    "metric": {"__name__": "latency", "route": "/orders"},
                    "values": [
                        [1791608000.0, "0.15"],
                        [1791608010.0, "0.22"],
                    ],
                }
            ],
        },
    }
    mock_matrix_resp = MagicMock()
    mock_matrix_resp.status_code = 200
    mock_matrix_resp.json.return_value = matrix_payload

    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = mock_matrix_resp
        matrix_res = await client.query("latency[1m]")

        assert matrix_res.success is True
        assert matrix_res.result_type == "matrix"
        assert matrix_res.series_count == 1
        series = matrix_res.results[0]
        assert series.value == 0.22  # latest value
        assert len(series.values) == 2
        assert series.values[0] == (1791608000.0, 0.15)
        assert series.values[1] == (1791608010.0, 0.22)


@pytest.mark.anyio
async def test_prometheus_unavailable_does_not_crash_engine():
    """Connection errors are safely captured without crashing the Incident Engine."""
    client = PrometheusClient(base_url="http://unreachable-prom:9090")

    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_get.side_effect = httpx.ConnectError("Connection refused by target")

        result = await client.query("up")

        assert result.success is False
        assert result.status == PrometheusStatus.UNAVAILABLE
        assert result.is_empty is True
        assert "connection failed" in result.error_message.lower()
        assert result.raw_data is None


@pytest.mark.anyio
async def test_prometheus_timeout_handling():
    """Timeout exceptions return a safe timeout status without raising."""
    client = PrometheusClient(base_url="http://mock-prom:9090", timeout=2.0)

    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_get.side_effect = httpx.TimeoutException("Request timed out after 2.0s")

        result = await client.query("heavy_aggregation_query")

        assert result.success is False
        assert result.status == PrometheusStatus.TIMEOUT
        assert "timed out after 2.0s" in result.error_message


@pytest.mark.anyio
async def test_prometheus_http_error_response():
    """Prometheus API error responses (e.g. invalid PromQL) are structured cleanly."""
    client = PrometheusClient(base_url="http://mock-prom:9090")

    mock_error_payload = {
        "status": "error",
        "errorType": "bad_data",
        "error": "1:5: parse error: unexpected character inside identifier: '@'",
    }

    mock_resp = MagicMock()
    mock_resp.status_code = 400
    mock_resp.text = str(mock_error_payload)
    mock_resp.json.return_value = mock_error_payload

    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = mock_resp

        result = await client.query("invalid@@@promql")

        assert result.success is False
        assert result.status == PrometheusStatus.ERROR
        assert "parse error" in result.error_message
        assert result.is_empty is True


@pytest.mark.anyio
async def test_prometheus_503_service_unavailable():
    """HTTP 502/503 status code is recognized as unavailable status."""
    client = PrometheusClient(base_url="http://mock-prom:9090")

    mock_resp = MagicMock()
    mock_resp.status_code = 503
    mock_resp.text = "Service Unavailable"
    mock_resp.json.side_effect = ValueError("No JSON")

    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = mock_resp

        result = await client.query("up")

        assert result.success is False
        assert result.status == PrometheusStatus.UNAVAILABLE
        assert "503" in result.error_message


@pytest.mark.anyio
async def test_prometheus_malformed_json_response():
    """Non-JSON or invalid response structure is safely handled as MALFORMED."""
    client = PrometheusClient(base_url="http://mock-prom:9090")

    # Case 1: JSON body with unexpected data format
    mock_resp1 = MagicMock()
    mock_resp1.status_code = 200
    mock_resp1.json.return_value = {"status": "success", "data": "unexpected_string_not_dict"}

    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = mock_resp1
        res1 = await client.query("up")
        assert res1.success is False
        assert res1.status == PrometheusStatus.MALFORMED
        assert "Missing or invalid 'data'" in res1.error_message

    # Case 2: JSON decode failure
    mock_resp2 = MagicMock()
    mock_resp2.status_code = 200
    mock_resp2.json.side_effect = ValueError("Invalid JSON token")

    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = mock_resp2
        res2 = await client.query("up")
        assert res2.success is False
        assert res2.status == PrometheusStatus.MALFORMED


def test_query_sync_wrapper():
    """query_sync executes synchronous instant queries and returns structured results."""
    client = PrometheusClient(base_url="http://mock-prom:9090")

    mock_payload = {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [
                {
                    "metric": {"__name__": "up", "job": "prometheus"},
                    "value": [1791608000.0, "1"],
                }
            ],
        },
    }

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = mock_payload

    with patch("httpx.Client.get") as mock_get:
        mock_get.return_value = mock_resp

        result = client.query_sync("up")

        assert result.success is True
        assert result.status == PrometheusStatus.SUCCESS
        assert result.first_value == 1.0
        assert result.first_metric["job"] == "prometheus"

    # Synchronous error handling
    with patch("httpx.Client.get") as mock_get:
        mock_get.side_effect = httpx.ConnectError("Network is unreachable")
        err_res = client.query_sync("up")
        assert err_res.success is False
        assert err_res.status == PrometheusStatus.UNAVAILABLE


def test_real_prometheus_integration_live():
    """
    Integration verification against the real local Prometheus instance (if running).
    Gracefully skips if Prometheus is not running, ensuring unit tests never fail.
    """
    client = PrometheusClient()
    # Check if Prometheus is reachable on the configured host/port
    if not client.check_health_sync():
        pytest.skip("Local Prometheus instance is not reachable, skipping live verification.")

    # Execute a real PromQL instant query
    result = client.query_sync("up")
    assert result.success is True
    assert result.status == PrometheusStatus.SUCCESS
    assert result.result_type == "vector"
    assert result.has_data is True
    assert result.series_count > 0
    # Every 'up' metric series should have __name__ == 'up'
    for series in result.results:
        assert series.metric_name == "up"
        assert series.value in (0.0, 1.0)
        assert series.timestamp is not None
