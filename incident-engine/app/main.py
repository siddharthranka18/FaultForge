from fastapi import FastAPI, HTTPException
from app.db.database import get_connection

app = FastAPI(title="FaultForge Incident Engine", version="1.0.0")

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
