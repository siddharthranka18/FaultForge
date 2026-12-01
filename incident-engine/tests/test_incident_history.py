from uuid import uuid4

from fastapi.testclient import TestClient

from app.db.repository import create_incident, resolve_incident
from app.main import app


client = TestClient(app)


def test_incident_list_filters_and_paginates_saved_statuses():
    first, second = [f"inc-dashboard-{uuid4().hex[:12]}" for _ in range(2)]
    for incident_id in (first, second):
        create_incident(incident_id, "dashboard-test", "DashboardTest", "warning", "Dashboard test")
    resolve_incident(second)

    first_page = client.get("/api/v1/incidents?limit=1").json()
    assert first_page["has_more"] is True
    assert first_page["incidents"][0]["incident_id"] == second
    next_page = client.get("/api/v1/incidents?limit=1&offset=1").json()
    assert next_page["incidents"][0]["incident_id"] == first
    opened = client.get("/api/v1/incidents?state=OPEN&limit=1").json()["incidents"]
    resolved = client.get("/api/v1/incidents?state=RESOLVED&limit=1").json()["incidents"]
    assert opened[0]["incident_id"] == first and opened[0]["status"] == "OPEN"
    assert resolved[0]["incident_id"] == second and resolved[0]["status"] == "RESOLVED"
    assert client.get("/api/v1/incidents?limit=0").status_code == 422


def test_incident_history_supports_open_incidents_and_preserves_the_resolved_postmortem():
    incident_id = f"inc-dashboard-{uuid4().hex[:12]}"
    create_incident(incident_id, "dashboard-test", "DashboardTest", "warning", "Dashboard test")
    path = f"/api/v1/incidents/{incident_id}"

    response = client.get(path)
    assert response.status_code == 200
    history = response.json()
    assert history["title"] == "Dashboard test"
    assert history["status"] == "OPEN" and history["resolved_at"] is None
    assert [event["kind"] for event in history["timeline"]] == ["detected"]
    assert history["recovery"]["status"] == "not_recorded"
    assert client.get(f"{path}/postmortem").status_code == 409
    assert client.get("/api/v1/incidents/dashboard-test-unknown").status_code == 404

    resolve_incident(incident_id)
    history = client.get(path).json()
    postmortem = client.get(f"{path}/postmortem").json()
    assert history["status"] == "RESOLVED"
    assert history.pop("title") == "Dashboard test"
    history.pop("description")
    assert history == postmortem
