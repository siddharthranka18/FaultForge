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
from prometheus_client import CollectorRegistry, generate_latest, multiprocess, CONTENT_TYPE_LATEST
from prometheus_fastapi_instrumentator import Instrumentator
from app.api.health import router

app = FastAPI(title="FaultForge Notification Worker", version="1.0.0")

# Instrument HTTP metrics but don't auto-expose /metrics
Instrumentator().instrument(app)

@app.get("/metrics")
def metrics():
    """Aggregate metrics from all processes (API + worker) via shared multiproc dir."""
    registry = CollectorRegistry()
    multiprocess.MultiProcessCollector(registry)
    return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

app.include_router(router)
