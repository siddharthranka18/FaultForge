from contextlib import asynccontextmanager
import logging
from pathlib import Path
from typing import Annotated, List, Literal, Optional, Union
from fastapi import FastAPI, HTTPException, Query, Response, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from psycopg import Error as DatabaseError
from app.db.database import close_pool, get_connection
from app.models.schemas import (
    AlertsRequest,
    AlertmanagerWebhookPayload,
    AlertItem,
    AlertsResponse,
    IncidentActionDetail,
    ResolveIncidentResponse,
    PollerStatusResponse,
    IncidentEvidenceResponse,
)
from app.db.repository import get_incident_by_id, get_evidence_by_incident_id, list_incidents
from app.detection.detector import normalize_alert
from app.detection.poller import poller
from app.evidence import collect_incident_evidence
from app.evaluation.benchmark_reports import BenchmarkIndex, BenchmarkRun, get_benchmark_run, list_benchmark_runs
from app.incident.manager import handle_firing_alert, resolve_incident_by_id
from app.incident.postmortem import build_incident_history, save_validated_diagnosis
from app.models.postmortem import IncidentHistoryResponse, IncidentListResponse, PostmortemResponse
from app.investigation import (
    investigate_incident,
    IncidentNotFoundError,
    ProviderAuthenticationError,
    ProviderQuotaExceededError,
    ProviderRateLimitError,
    ProviderModelUnavailableError,
    ProviderTimeoutError,
    InvestigationValidationError,
    GroundTruthLeakageError,
    InvestigationError,
    SecurityViolationError,
    DisallowedActionError,
    ToolExecutionError,
)

logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    if poller.enabled:
        poller.start()
    yield
    await poller.stop()
    close_pool()

app = FastAPI(title="FaultForge Incident Engine", version="1.0.0", lifespan=lifespan)
DASHBOARD = Path(__file__).with_name("dashboard")
app.mount("/dashboard/assets", StaticFiles(directory=DASHBOARD / "assets"), name="dashboard-assets")


@app.get("/dashboard", include_in_schema=False)
def incident_dashboard():
    return FileResponse(DASHBOARD / "index.html", media_type="text/html")


@app.get("/dashboard/benchmarks", include_in_schema=False)
def benchmark_dashboard():
    return FileResponse(DASHBOARD / "benchmarks.html", media_type="text/html")


@app.get("/api/v1/benchmarks", response_model=BenchmarkIndex)
def list_benchmarks_endpoint():
    return list_benchmark_runs()


@app.get("/api/v1/benchmarks/{run_id}", response_model=BenchmarkRun)
def get_benchmark_endpoint(run_id: str):
    try:
        report = get_benchmark_run(run_id)
    except (OSError, ValueError) as err:
        raise HTTPException(status_code=422, detail="The benchmark report could not be read") from err
    if report is None:
        raise HTTPException(status_code=404, detail="Benchmark run not found")
    return report


@app.get("/health")
def health_check():
    """Health check verifying Incident Engine and PostgreSQL connectivity."""
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1;")
                cur.fetchone()
        return {
            "status": "ok",
            "service": "incident-engine",
            "database": "connected"
        }
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Database connection failed: {exc}"
        )

@app.post("/api/v1/alerts", response_model=AlertsResponse, status_code=status.HTTP_200_OK)
def receive_alerts(payload: AlertsRequest, response: Response):
    """
    Ingest Prometheus / Alertmanager-style alert events.
    Normalizes alerts, creates new incidents if none active for (service, alert_name),
    and stores alerts in incident_alerts.
    """
    if isinstance(payload, AlertmanagerWebhookPayload):
        alert_items = payload.alerts
    elif isinstance(payload, AlertItem):
        alert_items = [payload]
    else:
        raise HTTPException(status_code=422, detail="Unsupported payload format")

    results: List[IncidentActionDetail] = []
    has_created = False

    for item in alert_items:
        signal = normalize_alert(item)
        if signal.status == "firing":
            outcome = handle_firing_alert(signal)
            if outcome.get("action") == "CREATED":
                has_created = True
            results.append(IncidentActionDetail(**outcome))

    if has_created:
        response.status_code = status.HTTP_201_CREATED

    return AlertsResponse(
        status="success",
        processed_count=len(alert_items),
        incidents=results
    )

@app.post(
    "/api/v1/incidents/{incident_id}/resolve",
    response_model=ResolveIncidentResponse,
    status_code=status.HTTP_200_OK,
)
def resolve_incident_endpoint(incident_id: str):
    """
    Resolve an incident by its unique ID:
    - Changes status from OPEN -> RESOLVED
    - Populates resolved_at timestamp and updates updated_at
    - Preserves occurrences and incident_id
    - Returns 404 if the incident_id does not exist
    - Safely handles already-resolved incidents without modifying resolved_at
    """
    result = resolve_incident_by_id(incident_id)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Incident '{incident_id}' not found",
        )

    return ResolveIncidentResponse(**result)

@app.get(
    "/api/v1/poller/status",
    response_model=PollerStatusResponse,
    status_code=status.HTTP_200_OK,
)
def get_poller_status():
    """Report whether polling is enabled, running, last poll times, and alert metrics."""
    return poller.get_status()

@app.get("/api/v1/incidents", response_model=IncidentListResponse)
def list_incidents_endpoint(
    state: Literal["OPEN", "RESOLVED"] | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """List saved incidents, newest first."""
    try:
        incidents = list_incidents(state, limit + 1, offset)
        return {"incidents": incidents[:limit], "has_more": len(incidents) > limit}
    except DatabaseError as err:
        logger.warning("Incident list unavailable: %s", type(err).__name__)
        raise HTTPException(status_code=503, detail="Incident records are unavailable") from err


@app.get("/api/v1/incidents/{incident_id}", response_model=IncidentHistoryResponse)
def get_incident_history(incident_id: str):
    """Read the stored timeline, investigation, and recovery details for any incident."""
    try:
        incident = get_incident_by_id(incident_id)
        if incident is None:
            raise HTTPException(status_code=404, detail=f"Incident '{incident_id}' not found")
        return build_incident_history(incident)
    except DatabaseError as err:
        logger.warning("Incident history unavailable for %s: %s", incident_id, type(err).__name__)
        raise HTTPException(status_code=503, detail="Incident records are unavailable") from err


@app.get(
    "/api/v1/incidents/{incident_id}/evidence",
    response_model=IncidentEvidenceResponse,
    status_code=status.HTTP_200_OK,
)
def get_incident_evidence_endpoint(incident_id: str, name: Optional[str] = None):
    """
    Retrieve all persisted evidence for the specified incident ordered chronologically.
    - Preserves all historical observations across multiple collection runs.
    - Optional `name` parameter filters history for a specific metric.
    - Returns 404 if incident does not exist.
    - Returns empty evidence collection if incident exists but has no evidence.
    - Reads persisted evidence only; does not trigger new evidence collection.
    """
    incident = get_incident_by_id(incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Incident '{incident_id}' not found",
        )

    evidence_items = get_evidence_by_incident_id(incident_id, name=name)
    return IncidentEvidenceResponse(
        status="success",
        incident_id=incident_id,
        count=len(evidence_items),
        evidence=evidence_items,
    )


@app.get(
    "/api/v1/incidents/{incident_id}/postmortem",
    response_model=PostmortemResponse,
    responses={404: {"description": "Incident not found"}, 409: {"description": "Incident is not resolved"}},
)
def get_incident_postmortem(incident_id: str):
    """Build a resolved incident's report from saved records without calling Gemini or writing data."""
    try:
        incident = get_incident_by_id(incident_id)
        if incident is None:
            raise HTTPException(status_code=404, detail=f"Incident '{incident_id}' not found")
        if incident["status"] != "RESOLVED" or incident["resolved_at"] is None:
            raise HTTPException(status_code=409, detail="Postmortems are available after an incident is resolved")
        return PostmortemResponse.model_validate(build_incident_history(incident).model_dump())
    except DatabaseError as err:
        logger.warning("Postmortem records unavailable for %s: %s", incident_id, type(err).__name__)
        raise HTTPException(status_code=503, detail="Postmortem records are unavailable") from err


@app.post(
    "/api/v1/incidents/{incident_id}/evidence/collect",
    status_code=status.HTTP_200_OK,
)
def collect_incident_evidence_endpoint(incident_id: str):
    """
    Trigger an on-demand evidence collection snapshot for an incident.
    Stores new immutable evidence observations without mutating incident lifecycle.
    """
    incident = get_incident_by_id(incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Incident '{incident_id}' not found",
        )

    result = collect_incident_evidence(incident_id)
    return {
        "status": "success" if result.success else "error",
        "incident_id": result.incident_id,
        "collected_count": result.collected_count,
        "collection_timestamp": result.collection_timestamp.isoformat() if result.collection_timestamp else None,
        "queries_attempted": result.queries_attempted,
        "evidence": result.evidence,
        "error": result.error,
    }


@app.post(
    "/api/v1/incidents/{incident_id}/investigate",
    status_code=status.HTTP_200_OK,
)
def investigate_incident_endpoint(
    incident_id: str,
    strict: bool = True,
    iterative: bool = True,
    max_turns: int = 4,
    force_refresh: bool = False,
):
    """
    Trigger an AI-assisted root cause investigation for an incident.
    - If iterative=True (default, Feature 2): Activates DiagnosticAgent with restricted read-only diagnostic tools.
    - If iterative=False (Feature 1 baseline): Executes single-shot diagnosis over fixed snapshot.
    - Enforces ground-truth isolation structurally.
    - Enforces strict security boundaries (zero remediation authority, zero shell access).
    - Validates evidence references, metric values, and diagnostic recommendations.
    """
    try:
        kwargs = {"force_refresh": True} if force_refresh else {}
        result = investigate_incident(
            incident_id=incident_id,
            strict=strict,
            iterative=iterative,
            max_turns=max_turns,
            **kwargs,
        )
        try:
            result.postmortem_saved = save_validated_diagnosis(result)
        except DatabaseError as err:
            logger.warning("Could not save the investigation for %s: %s", incident_id, type(err).__name__)
            result.postmortem_saved = False
        return result
    except IncidentNotFoundError as err:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(err),
        )
    except SecurityViolationError as err:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Security Violation: {err}",
        )
    except DisallowedActionError as err:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Disallowed Action: {err}",
        )
    except ToolExecutionError as err:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Diagnostic Tool Execution Error: {err}",
        )
    except ProviderAuthenticationError as err:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"LLM Provider Authentication Failed: {err}",
        )
    except ProviderQuotaExceededError as err:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"LLM Provider Quota Exceeded: {err}",
        )
    except ProviderRateLimitError as err:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"LLM Provider Rate Limit Exceeded: {err}",
        )
    except ProviderModelUnavailableError as err:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"LLM Provider Model Unavailable: {err}",
        )
    except ProviderTimeoutError as err:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail=f"LLM Request Timed Out: {err}",
        )
    except InvestigationValidationError as err:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Investigation Output Validation Failed: {err}",
        )
    except GroundTruthLeakageError as err:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Ground Truth Isolation Violation: {err}",
        )
    except InvestigationError as err:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Investigation Failed: {err}",
        )

