import uuid
from datetime import datetime, timezone
import pytest
from pydantic import ValidationError

from app.models.evidence import EvidenceModel, EvidenceType, generate_evidence_id
from app.db.repository import (
    create_incident,
    resolve_incident,
    get_incident_by_id,
    create_incident_evidence,
    get_evidence_by_incident_id,
    get_evidence_by_id,
)


# ============================================================================
# Validation Tests (Requirement 8)
# ============================================================================

def test_valid_metric_evidence():
    """Verify valid metric evidence schema with scalar and structured fields."""
    ev = EvidenceModel(
        incident_id="inc-payments-001",
        evidence_type=EvidenceType.METRIC,
        source="prometheus",
        name="payment_failures_total",
        value=0.25,
        labels={"job": "payments-service", "instance": "host.docker.internal:8002"},
        description="Payment failure rate exceeded threshold",
    )

    assert ev.evidence_id.startswith("evi-metric-")
    assert ev.incident_id == "inc-payments-001"
    assert ev.evidence_type == EvidenceType.METRIC
    assert ev.source == "prometheus"
    assert ev.name == "payment_failures_total"
    assert ev.value == 0.25
    assert ev.labels == {"job": "payments-service", "instance": "host.docker.internal:8002"}
    assert ev.metadata == ev.labels
    assert ev.description == "Payment failure rate exceeded threshold"
    assert isinstance(ev.timestamp, datetime)


def test_valid_health_evidence():
    """Verify valid health evidence schema with dictionary value."""
    health_payload = {"status": "DEGRADED", "latency_ms": 450, "pool_available": 0}
    ev = EvidenceModel(
        incident_id="inc-orders-002",
        evidence_type=EvidenceType.HEALTH,
        source="health_check",
        name="database_connection_pool",
        value=health_payload,
        metadata={"component": "postgres", "check_type": "liveness"},
    )

    assert ev.evidence_type == EvidenceType.HEALTH
    assert ev.value == health_payload
    assert ev.value["status"] == "DEGRADED"
    assert ev.metadata["component"] == "postgres"


def test_valid_alert_evidence():
    """Verify valid alert evidence schema."""
    ev = EvidenceModel(
        incident_id="inc-notif-003",
        evidence_type=EvidenceType.ALERT,
        source="alertmanager",
        name="HighNotificationFailureRate",
        value="firing",
        labels={"severity": "critical", "service": "notification-service"},
    )

    assert ev.evidence_type == EvidenceType.ALERT
    assert ev.value == "firing"
    assert ev.labels["severity"] == "critical"


def test_valid_log_and_timeline_evidence():
    """Verify log and timeline evidence types are supported."""
    log_ev = EvidenceModel(
        incident_id="inc-log-004",
        evidence_type="log",
        source="app_logs",
        name="payment_timeout_stacktrace",
        value={"log_level": "ERROR", "message": "Connection timed out to payment gateway"},
    )
    assert log_ev.evidence_type == EvidenceType.LOG

    timeline_ev = EvidenceModel(
        incident_id="inc-log-004",
        evidence_type="timeline",
        source="engine_detector",
        name="incident_detected_event",
        value={"event": "FIRST_ALERT_RECEIVED", "delta_seconds": 0},
    )
    assert timeline_ev.evidence_type == EvidenceType.TIMELINE


def test_required_fields_validation():
    """Verify missing required fields raise Pydantic ValidationError."""
    # Missing incident_id
    with pytest.raises(ValidationError):
        EvidenceModel(
            evidence_type="metric",
            source="prometheus",
            name="cpu_usage",
            value=85.0,
        )

    # Missing evidence_type
    with pytest.raises(ValidationError):
        EvidenceModel(
            incident_id="inc-test-001",
            source="prometheus",
            name="cpu_usage",
            value=85.0,
        )

    # Missing source
    with pytest.raises(ValidationError):
        EvidenceModel(
            incident_id="inc-test-001",
            evidence_type="metric",
            name="cpu_usage",
            value=85.0,
        )

    # Missing name
    with pytest.raises(ValidationError):
        EvidenceModel(
            incident_id="inc-test-001",
            evidence_type="metric",
            source="prometheus",
            value=85.0,
        )

    # Missing value
    with pytest.raises(ValidationError):
        EvidenceModel(
            incident_id="inc-test-001",
            evidence_type="metric",
            source="prometheus",
            name="cpu_usage",
        )


def test_invalid_evidence_type_rejected():
    """Verify that unknown/unsupported evidence types are rejected with ValidationError."""
    with pytest.raises(ValidationError):
        EvidenceModel(
            incident_id="inc-test-001",
            evidence_type="unsupported_type",
            source="custom_tool",
            name="custom_stat",
            value=100,
        )


def test_structured_metadata_and_labels_preserved():
    """Verify metadata/labels preserve complex structured types (not converted to strings)."""
    complex_metadata = {
        "tags": ["prod", "payment", "eu-west"],
        "threshold": 0.05,
        "is_simulated": True,
        "nested_eval": {
            "window": "1m",
            "samples": [0.12, 0.20, 0.28],
            "config": {"retries": 3},
        },
    }

    ev = EvidenceModel(
        incident_id="inc-test-struct",
        evidence_type=EvidenceType.METRIC,
        source="prometheus",
        name="payment_failure_eval",
        value={"current_rate": 0.28},
        metadata=complex_metadata,
    )

    assert ev.metadata["tags"] == ["prod", "payment", "eu-west"]
    assert isinstance(ev.metadata["threshold"], float)
    assert ev.metadata["is_simulated"] is True
    assert ev.metadata["nested_eval"]["samples"] == [0.12, 0.20, 0.28]
    assert ev.labels == ev.metadata

    # Reject non-dictionary metadata
    with pytest.raises(ValidationError):
        EvidenceModel(
            incident_id="inc-test-struct",
            evidence_type=EvidenceType.METRIC,
            source="prometheus",
            name="bad_meta",
            value=1,
            metadata="this should be a dictionary",  # pyrefly: ignore
        )


# ============================================================================
# Persistence Tests in PostgreSQL (Requirement 9)
# ============================================================================

def test_evidence_stored_against_existing_incident():
    """Verify evidence can be stored and retrieved against an existing incident in PostgreSQL."""
    unique_service = f"srv-evi-{uuid.uuid4().hex[:6]}"
    incident_id = f"inc-{unique_service}-001"

    # Create parent incident
    created_inc = create_incident(
        incident_id=incident_id,
        service=unique_service,
        alert_name="HighLatency",
        severity="critical",
        title="High latency on service",
    )
    assert created_inc["incident_id"] == incident_id

    # Persist evidence
    custom_evidence_id = f"evi-met-{uuid.uuid4().hex[:8]}"
    evidence_record = create_incident_evidence(
        evidence_id=custom_evidence_id,
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="http_request_duration_seconds",
        value={"p99": 1.45, "p95": 0.82},
        metadata={"route": "/api/v1/checkout", "status": "500"},
        description="P99 latency spike on checkout route",
    )

    assert evidence_record["evidence_id"] == custom_evidence_id
    assert evidence_record["incident_id"] == incident_id
    assert evidence_record["evidence_type"] == "metric"
    assert evidence_record["source"] == "prometheus"
    assert evidence_record["name"] == "http_request_duration_seconds"
    assert evidence_record["value"] == {"p99": 1.45, "p95": 0.82}
    assert evidence_record["metadata"]["route"] == "/api/v1/checkout"
    assert evidence_record["description"] == "P99 latency spike on checkout route"

    # Retrieve by evidence_id
    fetched_single = get_evidence_by_id(custom_evidence_id)
    assert fetched_single is not None
    assert fetched_single["evidence_id"] == custom_evidence_id
    assert fetched_single["name"] == "http_request_duration_seconds"


def test_multiple_evidence_records_belong_to_one_incident():
    """Verify multiple distinct evidence records can be attached to the same incident."""
    unique_service = f"srv-multi-{uuid.uuid4().hex[:6]}"
    incident_id = f"inc-{unique_service}-multi"

    create_incident(
        incident_id=incident_id,
        service=unique_service,
        alert_name="PaymentDegradation",
        severity="critical",
        title="Multi-evidence incident",
    )

    # 1. Metric evidence
    create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="failure_rate",
        value=0.35,
    )

    # 2. Health check evidence
    create_incident_evidence(
        incident_id=incident_id,
        evidence_type="health",
        source="health_checker",
        name="gateway_ping",
        value={"reachable": False, "http_status": 503},
    )

    # 3. Log evidence
    create_incident_evidence(
        incident_id=incident_id,
        evidence_type="log",
        source="loki",
        name="payment_processor_error_log",
        value="ConnectionResetError: Remote gateway disconnected unexpectedly",
    )

    # Retrieve all evidence for the incident
    evidence_list = get_evidence_by_incident_id(incident_id)
    assert len(evidence_list) == 3

    types = {item["evidence_type"] for item in evidence_list}
    assert types == {"metric", "health", "log"}

    names = {item["name"] for item in evidence_list}
    assert names == {"failure_rate", "gateway_ping", "payment_processor_error_log"}


def test_evidence_remains_available_after_incident_resolution():
    """
    Verify that evidence remains fully intact and queryable after an incident is RESOLVED.
    Evidence must NOT be deleted or altered by the resolution lifecycle.
    """
    unique_service = f"srv-pres-{uuid.uuid4().hex[:6]}"
    incident_id = f"inc-{unique_service}-preserve"

    create_incident(
        incident_id=incident_id,
        service=unique_service,
        alert_name="ThreadDeadlock",
        severity="critical",
        title="Incident with evidence before resolution",
    )

    # Attach evidence while OPEN
    evidence_item = create_incident_evidence(
        incident_id=incident_id,
        evidence_type="timeline",
        source="detector",
        name="initial_detection_timeline",
        value={"phase": "DETECTION", "score": 0.95},
        metadata={"detector": "prom_poller"},
    )
    evi_id = evidence_item["evidence_id"]

    # Verify incident is OPEN
    inc_before = get_incident_by_id(incident_id)
    assert inc_before["status"] == "OPEN"

    # Resolve incident
    resolved_inc = resolve_incident(incident_id)
    assert resolved_inc is not None
    assert resolved_inc["status"] == "RESOLVED"
    assert resolved_inc["resolved_at"] is not None

    # Verify evidence still exists and is unchanged
    fetched_evidence = get_evidence_by_incident_id(incident_id)
    assert len(fetched_evidence) == 1
    assert fetched_evidence[0]["evidence_id"] == evi_id
    assert fetched_evidence[0]["name"] == "initial_detection_timeline"
    assert fetched_evidence[0]["value"] == {"phase": "DETECTION", "score": 0.95}

    fetched_single = get_evidence_by_id(evi_id)
    assert fetched_single is not None
    assert fetched_single["evidence_id"] == evi_id


def test_evidence_creation_does_not_change_incident_lifecycle_state():
    """Verify that creating evidence does not affect OPEN/RESOLVED status or occurrences."""
    unique_service = f"srv-lifec-{uuid.uuid4().hex[:6]}"
    incident_id = f"inc-{unique_service}-lifecycle"

    create_incident(
        incident_id=incident_id,
        service=unique_service,
        alert_name="DiskFull",
        severity="warning",
        title="Check lifecycle independence",
    )

    inc_initial = get_incident_by_id(incident_id)
    assert inc_initial["status"] == "OPEN"
    assert inc_initial["occurrences"] == 1
    assert inc_initial["resolved_at"] is None

    # Add evidence
    create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="node_exporter",
        name="disk_free_percent",
        value=4.2,
    )

    # Check incident was NOT modified
    inc_after = get_incident_by_id(incident_id)
    assert inc_after["status"] == "OPEN"
    assert inc_after["occurrences"] == 1
    assert inc_after["resolved_at"] is None
