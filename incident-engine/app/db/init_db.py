import os
# pyrefly: ignore [missing-import]
import psycopg
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://faultforge:faultforge_dev@127.0.0.1:15433/faultforge_incidents"
)
DATABASE_ADMIN_URL = os.getenv(
    "DATABASE_ADMIN_URL",
    "postgresql://faultforge:faultforge_dev@127.0.0.1:15433/postgres"
)

def create_database_if_not_exists():
    """Ensure the faultforge_incidents database exists on the PostgreSQL instance."""
    print("Checking if 'faultforge_incidents' database exists...")
    with psycopg.connect(DATABASE_ADMIN_URL, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = 'faultforge_incidents';")
            exists = cur.fetchone()
            if not exists:
                print("Database 'faultforge_incidents' does not exist. Creating...")
                cur.execute("CREATE DATABASE faultforge_incidents;")
                print("Database 'faultforge_incidents' created successfully.")
            else:
                print("Database 'faultforge_incidents' already exists.")

def init_db():
    """Create tables and indexes in the faultforge_incidents database."""
    create_database_if_not_exists()

    print("Initializing tables in 'faultforge_incidents'...")
    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        with conn.cursor() as cur:
            # 1. Main Incidents Table
            cur.execute("""
                CREATE TABLE IF NOT EXISTS incidents (
                    id SERIAL PRIMARY KEY,
                    incident_id VARCHAR(64) UNIQUE NOT NULL,
                    service VARCHAR(64) NOT NULL,
                    alert_name VARCHAR(128) NOT NULL,
                    severity VARCHAR(32) NOT NULL,
                    status VARCHAR(32) NOT NULL DEFAULT 'OPEN',
                    title VARCHAR(255) NOT NULL,
                    description TEXT,
                    evidence JSONB,
                    occurrences INTEGER NOT NULL DEFAULT 1,
                    detected_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    last_seen_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    resolved_at TIMESTAMP,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
            """)

            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_incidents_lookup 
                ON incidents (service, alert_name, status);
            """)

            cur.execute("""
                DROP INDEX IF EXISTS uq_incidents_open_service_alert;
            """)

            # 2. Correlated Alerts Timeline Table
            cur.execute("""
                CREATE TABLE IF NOT EXISTS incident_alerts (
                    id SERIAL PRIMARY KEY,
                    incident_id VARCHAR(64) NOT NULL REFERENCES incidents(incident_id) ON DELETE CASCADE,
                    alert_name VARCHAR(128) NOT NULL,
                    service VARCHAR(64) NOT NULL,
                    severity VARCHAR(32) NOT NULL,
                    status VARCHAR(32) NOT NULL,
                    value VARCHAR(64),
                    raw_payload JSONB,
                    received_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
            """)

            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_incident_alerts_incident_id
                ON incident_alerts (incident_id);
            """)

            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_incident_alerts_episode_id
                ON incident_alerts ((raw_payload->>'episode_id'))
                WHERE raw_payload->>'episode_id' IS NOT NULL;
            """)

            # 3. Telemetry Evidence Table
            cur.execute("""
                CREATE TABLE IF NOT EXISTS incident_evidence (
                    id SERIAL PRIMARY KEY,
                    evidence_id VARCHAR(64) UNIQUE NOT NULL,
                    incident_id VARCHAR(64) NOT NULL REFERENCES incidents(incident_id) ON DELETE CASCADE,
                    evidence_type VARCHAR(32) NOT NULL,
                    source VARCHAR(64) NOT NULL,
                    name VARCHAR(128) NOT NULL,
                    value JSONB NOT NULL,
                    timestamp TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
                    description TEXT,
                    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
            """)

            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_incident_evidence_incident_id 
                ON incident_evidence (incident_id);
            """)

            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_incident_evidence_type
                ON incident_evidence (evidence_type);
            """)

            # 4. Evaluation Scenarios / Ground Truth Table (Strictly separated from operational telemetry)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS evaluation_scenarios (
                    id SERIAL PRIMARY KEY,
                    scenario_id VARCHAR(128) UNIQUE NOT NULL,
                    name VARCHAR(256) NOT NULL,
                    description TEXT,
                    injected_fault JSONB NOT NULL,
                    affected_service VARCHAR(64) NOT NULL,
                    expected_root_cause TEXT NOT NULL,
                    expected_alert VARCHAR(128) NOT NULL,
                    expected_evidence JSONB NOT NULL,
                    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
                    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
            """)

            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_eval_scenarios_service 
                ON evaluation_scenarios (affected_service);
            """)

            cur.execute("""
                CREATE TABLE IF NOT EXISTS incident_investigations (
                    id BIGSERIAL PRIMARY KEY,
                    incident_id VARCHAR(64) NOT NULL REFERENCES incidents(incident_id) ON DELETE CASCADE,
                    completed_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    summary JSONB NOT NULL
                );
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_incident_investigations_latest
                ON incident_investigations (incident_id, completed_at DESC, id DESC);
            """)

    print("Incident, alert, evidence, investigation, and evaluation tables initialized successfully.")

if __name__ == "__main__":
    init_db()
