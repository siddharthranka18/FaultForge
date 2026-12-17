import json
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Optional, Dict, Any, List, Set, Union
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from app.db.database import get_connection
from app.models.evidence import generate_evidence_id

def get_active_incident_by_service_alert(service: str, alert_name: str) -> Optional[Dict[str, Any]]:
    """Search faultforge_incidents for an active OPEN incident matching (service, alert_name)."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, incident_id, service, alert_name, severity, status, 
                       title, description, evidence, occurrences, detected_at, last_seen_at, resolved_at
                FROM incidents
                WHERE service = %s AND alert_name = %s AND status = 'OPEN'
                ORDER BY id DESC
                LIMIT 1;
            """, (service, alert_name))
            row = cur.fetchone()
            if not row:
                return None
            return {
                "id": row[0],
                "incident_id": row[1],
                "service": row[2],
                "alert_name": row[3],
                "severity": row[4],
                "status": row[5],
                "title": row[6],
                "description": row[7],
                "evidence": row[8],
                "occurrences": row[9],
                "detected_at": row[10],
                "last_seen_at": row[11],
                "resolved_at": row[12],
            }

def create_incident(
    incident_id: str,
    service: str,
    alert_name: str,
    severity: str,
    title: str,
    description: Optional[str] = None,
    evidence: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Create and persist a new incident with status = OPEN and occurrences = 1."""
    evidence_json = json.dumps(evidence) if evidence else None
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO incidents (
                    incident_id, service, alert_name, severity, status,
                    title, description, evidence, occurrences
                )
                VALUES (%s, %s, %s, %s, 'OPEN', %s, %s, %s, 1)
                RETURNING id, incident_id, service, alert_name, severity, status,
                          title, description, evidence, occurrences, detected_at, last_seen_at;
            """, (
                incident_id, service, alert_name, severity,
                title, description, evidence_json
            ))
            row = cur.fetchone()
            return {
                "id": row[0],
                "incident_id": row[1],
                "service": row[2],
                "alert_name": row[3],
                "severity": row[4],
                "status": row[5],
                "title": row[6],
                "description": row[7],
                "evidence": row[8],
                "occurrences": row[9],
                "detected_at": row[10],
                "last_seen_at": row[11],
            }


def upsert_open_incident_with_alert(
    candidate_incident_id: str,
    service: str,
    alert_name: str,
    severity: str,
    title: str,
    description: Optional[str] = None,
    evidence: Optional[Dict[str, Any]] = None,
    alert_status: str = "firing",
    alert_value: Optional[str] = None,
    raw_payload: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Atomically create a new OPEN incident or correlate into the active one using a xact advisory lock."""
    evidence_json = json.dumps(evidence) if evidence else None
    payload_json = json.dumps(raw_payload) if raw_payload else None
    lock_key = f"faultforge:incident:{service}:{alert_name}"
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0));", (lock_key,))
            cur.execute("""
                SELECT id, incident_id, service, alert_name, severity, status,
                       title, description, evidence, occurrences, detected_at, last_seen_at
                FROM incidents
                WHERE service = %s AND alert_name = %s AND status = 'OPEN'
                ORDER BY id DESC
                LIMIT 1
                FOR UPDATE;
            """, (service, alert_name))
            existing = cur.fetchone()
            if existing:
                cur.execute("""
                    UPDATE incidents
                    SET occurrences = occurrences + 1,
                        last_seen_at = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s
                    RETURNING id, incident_id, service, alert_name, severity, status,
                              title, description, evidence, occurrences, detected_at, last_seen_at;
                """, (existing[0],))
                row = cur.fetchone()
                created = False
            else:
                cur.execute("""
                    INSERT INTO incidents (
                        incident_id, service, alert_name, severity, status,
                        title, description, evidence, occurrences
                    )
                    VALUES (%s, %s, %s, %s, 'OPEN', %s, %s, %s, 1)
                    RETURNING id, incident_id, service, alert_name, severity, status,
                              title, description, evidence, occurrences, detected_at, last_seen_at;
                """, (
                    candidate_incident_id, service, alert_name, severity,
                    title, description, evidence_json,
                ))
                row = cur.fetchone()
                created = True

            resolved_incident_id = row[1]
            cur.execute("""
                INSERT INTO incident_alerts (
                    incident_id, alert_name, service, severity, status, value, raw_payload
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s);
            """, (
                resolved_incident_id, alert_name, service, severity, alert_status, alert_value, payload_json
            ))
            return {
                "created": created,
                "id": row[0],
                "incident_id": resolved_incident_id,
                "service": row[2],
                "alert_name": row[3],
                "severity": row[4],
                "status": row[5],
                "title": row[6],
                "description": row[7],
                "evidence": row[8],
                "occurrences": row[9],
                "detected_at": row[10],
                "last_seen_at": row[11],
            }

def create_incident_alert(
    incident_id: str,
    alert_name: str,
    service: str,
    severity: str,
    status: str,
    value: Optional[str] = None,
    raw_payload: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Store an individual alert event linked to an incident in incident_alerts."""
    payload_json = json.dumps(raw_payload) if raw_payload else None
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO incident_alerts (
                    incident_id, alert_name, service, severity, status, value, raw_payload
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id, incident_id, alert_name, service, severity, status, value, received_at;
            """, (
                incident_id, alert_name, service, severity, status, value, payload_json
            ))
            row = cur.fetchone()
            return {
                "id": row[0],
                "incident_id": row[1],
                "alert_name": row[2],
                "service": row[3],
                "severity": row[4],
                "status": row[5],
                "value": row[6],
                "received_at": row[7],
            }

def correlate_incident(incident_id: str) -> Dict[str, Any]:
    """Increment occurrences and update last_seen_at/updated_at for an existing OPEN incident."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE incidents
                SET occurrences = occurrences + 1,
                    last_seen_at = CURRENT_TIMESTAMP,
                    updated_at = CURRENT_TIMESTAMP
                WHERE incident_id = %s AND status = 'OPEN'
                RETURNING id, incident_id, service, alert_name, severity, status,
                          title, description, evidence, occurrences, detected_at, last_seen_at;
            """, (incident_id,))
            row = cur.fetchone()
            return {
                "id": row[0],
                "incident_id": row[1],
                "service": row[2],
                "alert_name": row[3],
                "severity": row[4],
                "status": row[5],
                "title": row[6],
                "description": row[7],
                "evidence": row[8],
                "occurrences": row[9],
                "detected_at": row[10],
                "last_seen_at": row[11],
            }


def upsert_open_incident_with_alert(
    candidate_incident_id: str,
    service: str,
    alert_name: str,
    severity: str,
    title: str,
    description: Optional[str] = None,
    evidence: Optional[Dict[str, Any]] = None,
    alert_status: str = "firing",
    alert_value: Optional[str] = None,
    raw_payload: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Atomically create a new OPEN incident or correlate into the active one using a xact advisory lock."""
    evidence_json = json.dumps(evidence) if evidence else None
    payload_json = json.dumps(raw_payload) if raw_payload else None
    lock_key = f"faultforge:incident:{service}:{alert_name}"
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0));", (lock_key,))
            cur.execute("""
                SELECT id, incident_id, service, alert_name, severity, status,
                       title, description, evidence, occurrences, detected_at, last_seen_at
                FROM incidents
                WHERE service = %s AND alert_name = %s AND status = 'OPEN'
                ORDER BY id DESC
                LIMIT 1
                FOR UPDATE;
            """, (service, alert_name))
            existing = cur.fetchone()
            if existing:
                cur.execute("""
                    UPDATE incidents
                    SET occurrences = occurrences + 1,
                        last_seen_at = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s
                    RETURNING id, incident_id, service, alert_name, severity, status,
                              title, description, evidence, occurrences, detected_at, last_seen_at;
                """, (existing[0],))
                row = cur.fetchone()
                created = False
            else:
                cur.execute("""
                    INSERT INTO incidents (
                        incident_id, service, alert_name, severity, status,
                        title, description, evidence, occurrences
                    )
                    VALUES (%s, %s, %s, %s, 'OPEN', %s, %s, %s, 1)
                    RETURNING id, incident_id, service, alert_name, severity, status,
                              title, description, evidence, occurrences, detected_at, last_seen_at;
                """, (
                    candidate_incident_id, service, alert_name, severity,
                    title, description, evidence_json,
                ))
                row = cur.fetchone()
                created = True

            resolved_incident_id = row[1]
            cur.execute("""
                INSERT INTO incident_alerts (
                    incident_id, alert_name, service, severity, status, value, raw_payload
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s);
            """, (
                resolved_incident_id, alert_name, service, severity, alert_status, alert_value, payload_json
            ))
            return {
                "created": created,
                "id": row[0],
                "incident_id": resolved_incident_id,
                "service": row[2],
                "alert_name": row[3],
                "severity": row[4],
                "status": row[5],
                "title": row[6],
                "description": row[7],
                "evidence": row[8],
                "occurrences": row[9],
                "detected_at": row[10],
                "last_seen_at": row[11],
            }

def resolve_incident(incident_id: str) -> Optional[Dict[str, Any]]:
    """
    Resolve an active OPEN incident:
    - Change status from OPEN to RESOLVED
    - Set resolved_at to CURRENT_TIMESTAMP
    - Update updated_at to CURRENT_TIMESTAMP
    - Keep occurrences and incident_id unchanged
    - Returns updated incident or None if incident not found or not in OPEN status
    """
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE incidents
                SET status = 'RESOLVED',
                    resolved_at = CURRENT_TIMESTAMP,
                    updated_at = CURRENT_TIMESTAMP
                WHERE incident_id = %s AND status = 'OPEN'
                RETURNING id, incident_id, service, alert_name, severity, status, 
                          title, description, evidence, occurrences, detected_at, last_seen_at, resolved_at,
                          created_at, updated_at;
            """, (incident_id,))
            row = cur.fetchone()
            if not row:
                return None
            return {
                "id": row[0],
                "incident_id": row[1],
                "service": row[2],
                "alert_name": row[3],
                "severity": row[4],
                "status": row[5],
                "title": row[6],
                "description": row[7],
                "evidence": row[8],
                "occurrences": row[9],
                "detected_at": row[10],
                "last_seen_at": row[11],
                "resolved_at": row[12],
                "created_at": row[13],
                "updated_at": row[14],
            }

def get_incident_by_id(incident_id: str) -> Optional[Dict[str, Any]]:
    """Retrieve an incident by its unique incident_id."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, incident_id, service, alert_name, severity, status, 
                       title, description, evidence, occurrences, detected_at, last_seen_at, resolved_at,
                       created_at, updated_at
                FROM incidents
                WHERE incident_id = %s;
            """, (incident_id,))
            row = cur.fetchone()
            if not row:
                return None
            return {
                "id": row[0],
                "incident_id": row[1],
                "service": row[2],
                "alert_name": row[3],
                "severity": row[4],
                "status": row[5],
                "title": row[6],
                "description": row[7],
                "evidence": row[8],
                "occurrences": row[9],
                "detected_at": row[10],
                "last_seen_at": row[11],
                "resolved_at": row[12],
                "created_at": row[13],
                "updated_at": row[14],
            }

def list_incidents(state: Optional[str], limit: int, offset: int) -> List[Dict[str, Any]]:
    """Read the incident list in detection order, with stable ordering for tied timestamps."""
    with get_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("""
            SELECT incident_id, title, service, alert_name, severity, status,
                   detected_at AT TIME ZONE 'UTC' AS detected_at
            FROM incidents
            WHERE (%s::text IS NULL OR status = %s)
            ORDER BY detected_at DESC, id DESC
            LIMIT %s OFFSET %s;
        """, (state, state, limit, offset))
        return cur.fetchall()


def get_alerts_by_incident_id(incident_id: str) -> List[Dict[str, Any]]:
    """Retrieve all correlated raw alert records for a specific incident."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, incident_id, alert_name, service, severity, status, value, received_at
                FROM incident_alerts
                WHERE incident_id = %s
                ORDER BY id ASC;
            """, (incident_id,))
            rows = cur.fetchall()
            return [
                {
                    "id": r[0],
                    "incident_id": r[1],
                    "alert_name": r[2],
                    "service": r[3],
                    "severity": r[4],
                    "status": r[5],
                    "value": r[6],
                    "received_at": r[7],
                }
                for r in rows
            ]

def is_alert_episode_ingested(episode_id: str) -> bool:
    """Check if an alert episode has already been ingested into incident_alerts."""
    if not episode_id:
        return False
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT 1
                FROM incident_alerts
                WHERE raw_payload->>'episode_id' = %s
                LIMIT 1;
            """, (episode_id,))
            return cur.fetchone() is not None

def get_all_ingested_episode_ids() -> Set[str]:
    """Retrieve all previously ingested alert episode IDs across restarts."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT DISTINCT raw_payload->>'episode_id'
                FROM incident_alerts
                WHERE raw_payload->>'episode_id' IS NOT NULL;
            """)
            rows = cur.fetchall()
            return {r[0] for r in rows if r[0]}


def get_open_prometheus_incidents() -> List[Dict[str, str]]:
    """Find open incidents with a recorded Prometheus episode for restart recovery."""
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT i.incident_id, i.service, i.alert_name
            FROM incidents i
            WHERE i.status = 'OPEN' AND EXISTS (
                SELECT 1 FROM incident_alerts a
                WHERE a.incident_id = i.incident_id
                  AND a.raw_payload->>'source' = 'prometheus_poller'
                  AND a.raw_payload->>'episode_id' IS NOT NULL
            );
        """)
        return [dict(incident_id=key, service=service, alert_name=alert) for key, service, alert in cur.fetchall()]

def create_incident_evidence(
    incident_id: str,
    evidence_type: str,
    source: str,
    name: str,
    value: Any,
    evidence_id: Optional[str] = None,
    timestamp: Optional[datetime] = None,
    metadata: Optional[Dict[str, Any]] = None,
    description: Optional[str] = None,
    *,
    connection: Optional[Connection] = None,
) -> Dict[str, Any]:
    """Store a structured telemetry evidence record linked to an incident in incident_evidence."""
    if not evidence_id:
        evidence_id = generate_evidence_id(evidence_type)
    if timestamp is None:
        timestamp = datetime.now(timezone.utc)

    val_json = json.dumps(value)
    meta_json = json.dumps(metadata if metadata is not None else {})

    with (nullcontext(connection) if connection is not None else get_connection()) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO incident_evidence (
                    evidence_id, incident_id, evidence_type, source, name,
                    value, timestamp, metadata, description
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, evidence_id, incident_id, evidence_type, source, name,
                          value, timestamp, metadata, description, created_at;
            """, (
                evidence_id, incident_id, str(evidence_type), source, name,
                val_json, timestamp, meta_json, description
            ))
            row = cur.fetchone()
            return {
                "id": row[0],
                "evidence_id": row[1],
                "incident_id": row[2],
                "evidence_type": row[3],
                "source": row[4],
                "name": row[5],
                "value": row[6],
                "timestamp": row[7],
                "metadata": row[8],
                "description": row[9],
                "created_at": row[10],
            }


def save_incident_investigation(incident_id: str, completed_at: datetime, summary: Dict[str, Any]) -> None:
    """Save a completed investigation separately from the telemetry used in future RCA runs."""
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute("""
            INSERT INTO incident_investigations (incident_id, completed_at, summary)
            VALUES (%s, %s, %s);
        """, (incident_id, completed_at, Jsonb(summary)))


def get_latest_incident_investigation(incident_id: str) -> Optional[Dict[str, Any]]:
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT completed_at, summary
            FROM incident_investigations
            WHERE incident_id = %s
            ORDER BY completed_at DESC, id DESC
            LIMIT 1;
        """, (incident_id,))
        row = cur.fetchone()
        return {**row[1], "completed_at": row[0]} if row else None

def get_evidence_by_incident_id(
    incident_id: str,
    name: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Retrieve all evidence records linked to a specific incident, optionally filtered by metric name."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            if name:
                cur.execute("""
                    SELECT id, evidence_id, incident_id, evidence_type, source, name,
                           value, timestamp, metadata, description, created_at
                    FROM incident_evidence
                    WHERE incident_id = %s AND name = %s
                    ORDER BY timestamp ASC, id ASC;
                """, (incident_id, name))
            else:
                cur.execute("""
                    SELECT id, evidence_id, incident_id, evidence_type, source, name,
                           value, timestamp, metadata, description, created_at
                    FROM incident_evidence
                    WHERE incident_id = %s
                    ORDER BY timestamp ASC, id ASC;
                """, (incident_id,))
            rows = cur.fetchall()
            return [
                {
                    "id": r[0],
                    "evidence_id": r[1],
                    "incident_id": r[2],
                    "evidence_type": r[3],
                    "source": r[4],
                    "name": r[5],
                    "value": r[6],
                    "timestamp": r[7],
                    "metadata": r[8],
                    "description": r[9],
                    "created_at": r[10],
                }
                for r in rows
            ]

def get_evidence_history_for_metric(incident_id: str, metric_name: str) -> List[Dict[str, Any]]:
    """Retrieve chronological observation history of a specific metric for an incident."""
    return get_evidence_by_incident_id(incident_id, name=metric_name)

def get_evidence_by_id(evidence_id: str) -> Optional[Dict[str, Any]]:
    """Retrieve a single evidence record by its unique evidence_id."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, evidence_id, incident_id, evidence_type, source, name,
                       value, timestamp, metadata, description, created_at
                FROM incident_evidence
                WHERE evidence_id = %s;
            """, (evidence_id,))
            row = cur.fetchone()
            if not row:
                return None
            return {
                "id": row[0],
                "evidence_id": row[1],
                "incident_id": row[2],
                "evidence_type": row[3],
                "source": row[4],
                "name": row[5],
                "value": row[6],
                "timestamp": row[7],
                "metadata": row[8],
                "description": row[9],
                "created_at": row[10],
            }
