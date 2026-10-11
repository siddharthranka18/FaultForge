import json
from typing import Any, Dict, List, Optional
from datetime import datetime
from app.db.database import get_connection
from app.models.scenario import ScenarioGroundTruth


def save_scenario_to_db(scenario: ScenarioGroundTruth) -> Dict[str, Any]:
    """
    Persist an evaluation scenario into the isolated 'evaluation_scenarios' table.
    NOTE: Stored in a separate table, never linked to incidents or observed telemetry.
    """
    injected_json = json.dumps(scenario.injected_fault)
    evidence_json = json.dumps(scenario.expected_evidence)
    meta_json = json.dumps(scenario.metadata)

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO evaluation_scenarios (
                    scenario_id, name, description, injected_fault, affected_service,
                    expected_root_cause, expected_alert, expected_evidence, metadata, created_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (scenario_id) DO UPDATE SET
                    name = EXCLUDED.name,
                    description = EXCLUDED.description,
                    injected_fault = EXCLUDED.injected_fault,
                    affected_service = EXCLUDED.affected_service,
                    expected_root_cause = EXCLUDED.expected_root_cause,
                    expected_alert = EXCLUDED.expected_alert,
                    expected_evidence = EXCLUDED.expected_evidence,
                    metadata = EXCLUDED.metadata
                RETURNING id, scenario_id, name, description, injected_fault, affected_service,
                          expected_root_cause, expected_alert, expected_evidence, metadata, created_at;
            """, (
                scenario.scenario_id,
                scenario.name,
                scenario.description,
                injected_json,
                scenario.affected_service,
                scenario.expected_root_cause,
                scenario.expected_alert,
                evidence_json,
                meta_json,
                scenario.created_at,
            ))
            row = cur.fetchone()
            return {
                "id": row[0],
                "scenario_id": row[1],
                "name": row[2],
                "description": row[3],
                "injected_fault": row[4],
                "affected_service": row[5],
                "expected_root_cause": row[6],
                "expected_alert": row[7],
                "expected_evidence": row[8],
                "metadata": row[9],
                "created_at": row[10],
            }


def get_scenario_from_db(scenario_id: str) -> Optional[ScenarioGroundTruth]:
    """Retrieve an evaluation scenario from the database by its unique scenario_id."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT scenario_id, name, description, injected_fault, affected_service,
                       expected_root_cause, expected_alert, expected_evidence, metadata, created_at
                FROM evaluation_scenarios
                WHERE scenario_id = %s;
            """, (scenario_id,))
            row = cur.fetchone()
            if not row:
                return None
            return ScenarioGroundTruth(
                scenario_id=row[0],
                name=row[1],
                description=row[2],
                injected_fault=row[3],
                affected_service=row[4],
                expected_root_cause=row[5],
                expected_alert=row[6],
                expected_evidence=row[7],
                metadata=row[8],
                created_at=row[9],
            )


def list_scenarios_from_db() -> List[ScenarioGroundTruth]:
    """List all evaluation scenarios persisted in the evaluation_scenarios table."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT scenario_id, name, description, injected_fault, affected_service,
                       expected_root_cause, expected_alert, expected_evidence, metadata, created_at
                FROM evaluation_scenarios
                ORDER BY id ASC;
            """)
            rows = cur.fetchall()
            return [
                ScenarioGroundTruth(
                    scenario_id=r[0],
                    name=r[1],
                    description=r[2],
                    injected_fault=r[3],
                    affected_service=r[4],
                    expected_root_cause=r[5],
                    expected_alert=r[6],
                    expected_evidence=r[7],
                    metadata=r[8],
                    created_at=r[9],
                )
                for r in rows
            ]
