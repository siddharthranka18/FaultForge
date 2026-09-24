import json
from typing import Optional, Dict, Any, List, Set
from app.db.database import get_connection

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
