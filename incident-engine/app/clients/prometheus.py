import logging
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple, Union
import httpx
from pydantic import BaseModel, Field

from app.config import (
    PROMETHEUS_URL,
    PROMETHEUS_REQUEST_TIMEOUT_SECONDS,
)

logger = logging.getLogger("faultforge.incident_engine.prometheus_client")


class PrometheusStatus(str, Enum):
    SUCCESS = "success"
    ERROR = "error"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    MALFORMED = "malformed"


class PrometheusMetricSeries(BaseModel):
    """
    Represents an individual metric time series or sample returned by Prometheus.
    """
    metric: Dict[str, str] = Field(
        default_factory=dict,
        description="Labels associated with the metric series"
    )
    value: Optional[float] = Field(
        default=None,
        description="Parsed numerical metric value (float or None if NaN/unparseable)"
    )
    raw_value: Optional[str] = Field(
        default=None,
        description="Raw string value returned by Prometheus API"
    )
    timestamp: Optional[float] = Field(
        default=None,
        description="Evaluation timestamp in unix seconds"
    )
    values: Optional[List[Tuple[float, float]]] = Field(
        default=None,
        description="Historical timestamp-value pairs if query evaluated to a matrix"
    )

    @property
    def metric_name(self) -> Optional[str]:
        """Returns the __name__ label of the metric if present."""
        return self.metric.get("__name__")

    @property
    def labels(self) -> Dict[str, str]:
        """Alias for metric label dictionary."""
        return self.metric


class PrometheusQueryResult(BaseModel):
    """
    Structured, safe response returned from Prometheus query execution.
    Never crashes caller; contains status, data, and diagnostic details.
    """
    success: bool = Field(
        ...,
        description="True if query completed successfully and parsed correctly"
    )
    status: PrometheusStatus = Field(
        ...,
        description="Execution status: success, error, unavailable, timeout, malformed"
    )
    query: str = Field(
        ...,
        description="The PromQL query expression evaluated"
    )
    result_type: Optional[str] = Field(
        default=None,
        description="Prometheus resultType: vector, matrix, scalar, string"
    )
    results: List[PrometheusMetricSeries] = Field(
        default_factory=list,
        description="Parsed metric time series results"
    )
    error_message: Optional[str] = Field(
        default=None,
        description="Diagnostic error details if query failed or encountered issues"
    )
    raw_data: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Raw data dictionary from Prometheus API response if available"
    )

    @property
    def is_empty(self) -> bool:
        """True if the query completed successfully but returned no metric series."""
        return len(self.results) == 0

    @property
    def has_data(self) -> bool:
        """True if the query succeeded and returned one or more metric series."""
        return self.success and len(self.results) > 0

    @property
    def first_value(self) -> Optional[float]:
        """Helper to get the numerical value of the first series if available."""
        if self.results and self.results[0].value is not None:
            return self.results[0].value
        return None

    @property
    def first_metric(self) -> Optional[Dict[str, str]]:
        """Helper to get the labels of the first series if available."""
        if self.results:
            return self.results[0].metric
        return None

    @property
    def series_count(self) -> int:
        """Count of metric series returned."""
        return len(self.results)


class PrometheusClientError(Exception):
    """Base exception for Prometheus client errors."""
    pass


class PrometheusUnavailableError(PrometheusClientError):
    """Raised when Prometheus server cannot be reached."""
    pass


class PrometheusTimeoutError(PrometheusClientError):
    """Raised when a query to Prometheus times out."""
    pass


class PrometheusResponseError(PrometheusClientError):
    """Raised when Prometheus returns an API error or invalid response."""
    pass


class PrometheusClient:
    """
    Dedicated, resilient Prometheus client for executing PromQL queries.
    Provides instant query execution, structured response parsing, and robust error handling.
    Configured via environment / app.config.PROMETHEUS_URL without hardcoded endpoints.
    """

    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout: Optional[float] = None,
    ):
        self.base_url: str = (base_url or PROMETHEUS_URL).rstrip("/")
        self.timeout: float = (
            timeout if timeout is not None else PROMETHEUS_REQUEST_TIMEOUT_SECONDS
        )

    def _format_time_param(
        self, time_val: Optional[Union[datetime, float, int, str]]
    ) -> Optional[str]:
        """Format an evaluation time parameter into string acceptable by Prometheus."""
        if time_val is None:
            return None
        if isinstance(time_val, datetime):
            return time_val.isoformat()
        return str(time_val)

    def _parse_sample_value(self, val_str: Any) -> Optional[float]:
        """Safely parse Prometheus sample string value into float."""
        if val_str is None:
            return None
        try:
            return float(val_str)
        except (ValueError, TypeError):
            return None

    def _parse_response(
        self, query: str, body: Dict[str, Any]
    ) -> PrometheusQueryResult:
        """Parse raw Prometheus HTTP API JSON into structured PrometheusQueryResult."""
        if not isinstance(body, dict):
            return PrometheusQueryResult(
                success=False,
                status=PrometheusStatus.MALFORMED,
                query=query,
                error_message="Prometheus response body is not a JSON object",
                raw_data=None,
            )

        api_status = body.get("status")
        if api_status != "success":
            err_msg = (
                body.get("error")
                or f"Prometheus query returned status '{api_status}'"
            )
            return PrometheusQueryResult(
                success=False,
                status=PrometheusStatus.ERROR,
                query=query,
                error_message=err_msg,
                raw_data=body,
            )

        data = body.get("data")
        if not isinstance(data, dict):
            return PrometheusQueryResult(
                success=False,
                status=PrometheusStatus.MALFORMED,
                query=query,
                error_message="Missing or invalid 'data' object in Prometheus response",
                raw_data=body,
            )

        result_type = data.get("resultType")
        raw_result = data.get("result")

        parsed_series: List[PrometheusMetricSeries] = []

        if result_type == "vector":
            if not isinstance(raw_result, list):
                return PrometheusQueryResult(
                    success=False,
                    status=PrometheusStatus.MALFORMED,
                    query=query,
                    error_message=f"Expected list for vector result, got {type(raw_result).__name__}",
                    raw_data=body,
                )
            for item in raw_result:
                if not isinstance(item, dict):
                    continue
                metric = dict(item.get("metric", {}))
                val_tuple = item.get("value")
                ts = None
                raw_v = None
                num_v = None
                if isinstance(val_tuple, (list, tuple)) and len(val_tuple) >= 2:
                    try:
                        ts = float(val_tuple[0])
                    except (ValueError, TypeError):
                        ts = None
                    raw_v = str(val_tuple[1])
                    num_v = self._parse_sample_value(raw_v)

                parsed_series.append(
                    PrometheusMetricSeries(
                        metric=metric,
                        value=num_v,
                        raw_value=raw_v,
                        timestamp=ts,
                    )
                )

        elif result_type == "scalar":
            # scalar result is [timestamp, "value"]
            ts = None
            raw_v = None
            num_v = None
            if isinstance(raw_result, (list, tuple)) and len(raw_result) >= 2:
                try:
                    ts = float(raw_result[0])
                except (ValueError, TypeError):
                    ts = None
                raw_v = str(raw_result[1])
                num_v = self._parse_sample_value(raw_v)

            parsed_series.append(
                PrometheusMetricSeries(
                    metric={},
                    value=num_v,
                    raw_value=raw_v,
                    timestamp=ts,
                )
            )

        elif result_type == "matrix":
            if not isinstance(raw_result, list):
                return PrometheusQueryResult(
                    success=False,
                    status=PrometheusStatus.MALFORMED,
                    query=query,
                    error_message=f"Expected list for matrix result, got {type(raw_result).__name__}",
                    raw_data=body,
                )
            for item in raw_result:
                if not isinstance(item, dict):
                    continue
                metric = dict(item.get("metric", {}))
                raw_values = item.get("values", [])
                parsed_values: List[Tuple[float, float]] = []
                last_ts = None
                last_num_v = None
                last_raw_v = None

                if isinstance(raw_values, list):
                    for v_pair in raw_values:
                        if isinstance(v_pair, (list, tuple)) and len(v_pair) >= 2:
                            try:
                                v_ts = float(v_pair[0])
                                v_val = float(v_pair[1])
                                parsed_values.append((v_ts, v_val))
                                last_ts = v_ts
                                last_num_v = v_val
                                last_raw_v = str(v_pair[1])
                            except (ValueError, TypeError):
                                pass

                parsed_series.append(
                    PrometheusMetricSeries(
                        metric=metric,
                        value=last_num_v,
                        raw_value=last_raw_v,
                        timestamp=last_ts,
                        values=parsed_values if parsed_values else None,
                    )
                )

        elif result_type == "string":
            # string result is [timestamp, "value"]
            ts = None
            raw_v = None
            if isinstance(raw_result, (list, tuple)) and len(raw_result) >= 2:
                try:
                    ts = float(raw_result[0])
                except (ValueError, TypeError):
                    ts = None
                raw_v = str(raw_result[1])

            parsed_series.append(
                PrometheusMetricSeries(
                    metric={},
                    value=None,
                    raw_value=raw_v,
                    timestamp=ts,
                )
            )

        else:
            # Result type could be unknown or empty
            return PrometheusQueryResult(
                success=False,
                status=PrometheusStatus.MALFORMED,
                query=query,
                error_message=f"Unknown Prometheus resultType: '{result_type}'",
                raw_data=body,
            )

        return PrometheusQueryResult(
            success=True,
            status=PrometheusStatus.SUCCESS,
            query=query,
            result_type=result_type,
            results=parsed_series,
            error_message=None,
            raw_data=body,
        )

    async def query(
        self,
        query: str,
        time: Optional[Union[datetime, float, int, str]] = None,
        timeout: Optional[float] = None,
    ) -> PrometheusQueryResult:
        """
        Execute an instant PromQL query asynchronously against Prometheus.
        Returns a structured PrometheusQueryResult. Catches all network/timeout/parse
        errors to ensure the Incident Engine never crashes.
        """
        endpoint = f"{self.base_url}/api/v1/query"
        req_timeout = timeout if timeout is not None else self.timeout

        params: Dict[str, Any] = {"query": query}
        formatted_time = self._format_time_param(time)
        if formatted_time:
            params["time"] = formatted_time

        try:
            async with httpx.AsyncClient(timeout=req_timeout) as client:
                resp = await client.get(endpoint, params=params)

            if resp.status_code >= 400:
                err_msg = ""
                try:
                    body = resp.json()
                    err_msg = body.get("error", "")
                except Exception:
                    pass
                if not err_msg:
                    err_msg = f"HTTP {resp.status_code}: {resp.text}"

                if resp.status_code in (502, 503, 504):
                    logger.warning("Prometheus service unavailable (%s): %s", query, err_msg)
                    return PrometheusQueryResult(
                        success=False,
                        status=PrometheusStatus.UNAVAILABLE,
                        query=query,
                        error_message=f"Prometheus unavailable (HTTP {resp.status_code}): {err_msg}",
                    )

                logger.warning("Prometheus query error (%s): %s", query, err_msg)
                return PrometheusQueryResult(
                    success=False,
                    status=PrometheusStatus.ERROR,
                    query=query,
                    error_message=err_msg,
                )

            body = resp.json()
            return self._parse_response(query, body)

        except (httpx.ConnectError, httpx.NetworkError) as exc:
            logger.warning("Prometheus connection failed for query '%s': %s", query, exc)
            return PrometheusQueryResult(
                success=False,
                status=PrometheusStatus.UNAVAILABLE,
                query=query,
                error_message=f"Prometheus connection failed: {exc}",
            )

        except httpx.TimeoutException as exc:
            logger.warning("Prometheus query timed out for '%s': %s", query, exc)
            return PrometheusQueryResult(
                success=False,
                status=PrometheusStatus.TIMEOUT,
                query=query,
                error_message=f"Prometheus query timed out after {req_timeout}s: {exc}",
            )

        except (ValueError, TypeError) as exc:
            logger.warning("Malformed response from Prometheus for query '%s': %s", query, exc)
            return PrometheusQueryResult(
                success=False,
                status=PrometheusStatus.MALFORMED,
                query=query,
                error_message=f"Malformed Prometheus response: {exc}",
            )

        except Exception as exc:
            logger.warning("Unexpected error querying Prometheus for '%s': %s", query, exc)
            return PrometheusQueryResult(
                success=False,
                status=PrometheusStatus.ERROR,
                query=query,
                error_message=f"Unexpected Prometheus query failure: {exc}",
            )

    def query_sync(
        self,
        query: str,
        time: Optional[Union[datetime, float, int, str]] = None,
        timeout: Optional[float] = None,
    ) -> PrometheusQueryResult:
        """
        Execute an instant PromQL query synchronously against Prometheus.
        Returns a structured PrometheusQueryResult. Catches all network/timeout/parse
        errors to ensure caller never crashes.
        """
        endpoint = f"{self.base_url}/api/v1/query"
        req_timeout = timeout if timeout is not None else self.timeout

        params: Dict[str, Any] = {"query": query}
        formatted_time = self._format_time_param(time)
        if formatted_time:
            params["time"] = formatted_time

        try:
            with httpx.Client(timeout=req_timeout) as client:
                resp = client.get(endpoint, params=params)

            if resp.status_code >= 400:
                err_msg = ""
                try:
                    body = resp.json()
                    err_msg = body.get("error", "")
                except Exception:
                    pass
                if not err_msg:
                    err_msg = f"HTTP {resp.status_code}: {resp.text}"

                if resp.status_code in (502, 503, 504):
                    logger.warning("Prometheus service unavailable (%s): %s", query, err_msg)
                    return PrometheusQueryResult(
                        success=False,
                        status=PrometheusStatus.UNAVAILABLE,
                        query=query,
                        error_message=f"Prometheus unavailable (HTTP {resp.status_code}): {err_msg}",
                    )

                logger.warning("Prometheus query error (%s): %s", query, err_msg)
                return PrometheusQueryResult(
                    success=False,
                    status=PrometheusStatus.ERROR,
                    query=query,
                    error_message=err_msg,
                )

            body = resp.json()
            return self._parse_response(query, body)

        except (httpx.ConnectError, httpx.NetworkError) as exc:
            logger.warning("Prometheus connection failed for query '%s': %s", query, exc)
            return PrometheusQueryResult(
                success=False,
                status=PrometheusStatus.UNAVAILABLE,
                query=query,
                error_message=f"Prometheus connection failed: {exc}",
            )

        except httpx.TimeoutException as exc:
            logger.warning("Prometheus query timed out for '%s': %s", query, exc)
            return PrometheusQueryResult(
                success=False,
                status=PrometheusStatus.TIMEOUT,
                query=query,
                error_message=f"Prometheus query timed out after {req_timeout}s: {exc}",
            )

        except (ValueError, TypeError) as exc:
            logger.warning("Malformed response from Prometheus for query '%s': %s", query, exc)
            return PrometheusQueryResult(
                success=False,
                status=PrometheusStatus.MALFORMED,
                query=query,
                error_message=f"Malformed Prometheus response: {exc}",
            )

        except Exception as exc:
            logger.warning("Unexpected error querying Prometheus for '%s': %s", query, exc)
            return PrometheusQueryResult(
                success=False,
                status=PrometheusStatus.ERROR,
                query=query,
                error_message=f"Unexpected Prometheus query failure: {exc}",
            )

    # Convenience aliases matching domain terminology
    instant_query = query
    instant_query_sync = query_sync

    async def check_health(self) -> bool:
        """Asynchronously verify if the Prometheus server is responsive."""
        res = await self.query("up", timeout=2.0)
        return res.success

    def check_health_sync(self) -> bool:
        """Synchronously verify if the Prometheus server is responsive."""
        res = self.query_sync("up", timeout=2.0)
        return res.success
