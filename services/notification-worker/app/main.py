"""
main.py — FaultForge Notification Worker: FastAPI server entry point.

Run with:
    uvicorn app.main:app --reload --port 8003
"""

# ── Multiprocess metrics setup — MUST come before any prometheus_client import ──
import os
_mp_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".prometheus_multiproc")
os.environ.setdefault("PROMETHEUS_MULTIPROC_DIR", _mp_dir)
os.makedirs(os.environ["PROMETHEUS_MULTIPROC_DIR"], exist_ok=True)
# ─────────────────────────────────────────────────────────────────────────────

from fastapi import FastAPI, Response
from redis import RedisError
from prometheus_client import CollectorRegistry, generate_latest, multiprocess, CONTENT_TYPE_LATEST
from prometheus_client.core import GaugeMetricFamily
from prometheus_fastapi_instrumentator import Instrumentator
from app import config
from app.api.health import router
from app.queue.redis_client import connect_redis

app = FastAPI(title="FaultForge Notification Worker", version="1.0.0")

# Instrument HTTP metrics but don't auto-expose /metrics
Instrumentator().instrument(app)


class QueueTelemetry:
    def collect(self):
        try:
            with connect_redis(socket_connect_timeout=2, socket_timeout=2) as redis:
                depth = redis.llen(config.REDIS_QUEUE)
                inflight = redis.llen(config.REDIS_INFLIGHT)
                heartbeat = redis.exists(config.WORKER_HEARTBEAT_KEY)
                delayed = redis.zcard(config.REDIS_DELAYED)
                dlq = redis.llen(config.REDIS_DLQ)
        except RedisError:
            return
        yield GaugeMetricFamily("notification_queue_depth", "Jobs waiting in the Redis notification queue", value=depth)
        yield GaugeMetricFamily("notification_inflight_depth", "Claimed notification jobs awaiting acknowledgement", value=inflight)
        yield GaugeMetricFamily("notification_worker_heartbeat_up", "Whether a notification worker has refreshed its Redis heartbeat recently", value=heartbeat)
        if isinstance(delayed, (int, float)):
            yield GaugeMetricFamily("notification_delayed_depth", "Notification retries waiting for exponential backoff", value=delayed)
        if isinstance(dlq, (int, float)):
            yield GaugeMetricFamily("notification_dlq_depth", "Poison-pill or invalid jobs in the dead-letter queue", value=dlq)

@app.get("/metrics")
def metrics():
    """Aggregate metrics from all processes (API + worker) via shared multiproc dir."""
    registry = CollectorRegistry()
    multiprocess.MultiProcessCollector(registry)
    registry.register(QueueTelemetry())
    return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

app.include_router(router)
