"""
main.py — FaultForge Notification Worker: FastAPI server entry point.

Run with:
    uvicorn app.main:app --reload --port 8003

Exposes:
    GET  /health
    GET  /health/db
    GET  /health/redis
    POST /notifications  (enqueues job → Redis; never processes inline)
"""

from fastapi import FastAPI
from prometheus_fastapi_instrumentator import Instrumentator
from app.api.health import router

app = FastAPI(title="FaultForge Notification Worker", version="1.0.0")

Instrumentator().instrument(app).expose(app)

app.include_router(router)
