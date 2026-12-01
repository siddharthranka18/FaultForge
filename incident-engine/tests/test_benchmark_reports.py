import json

from fastapi.testclient import TestClient

from app.evaluation import benchmark_reports
from app.main import app


client = TestClient(app)


def write_report(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


def test_benchmark_catalog_reads_live_and_mock_sources(tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark_reports, "REPORTS_DIR", tmp_path)
    generated = tmp_path / "generated"
    generated.mkdir()
    benchmark_scenario = {
        "scenario_id": "payments", "scenario_name": "Payment gateway outage", "affected_service": "payments-service",
        "expected_root_cause": "Internal evaluation fixture", "error_message": "Private raw error",
        "correctness": "CORRECT", "validation_passed": True, "tool_calls_count": 1,
    }
    benchmark = {"timestamp": "2026-11-30T12:00:00Z", "total_scenarios": 1}
    write_report(tmp_path / "benchmark_report_mock_test.json", {
        **benchmark, "mode": "mock", "scenario_results": [benchmark_scenario],
    })
    write_report(tmp_path / "benchmark_report_live_test.json", {
        **benchmark, "mode": "live", "scenario_results": [{
            **benchmark_scenario, "failure_stage": "GEMINI_API_FAILURE", "correctness": "INCONCLUSIVE",
        }],
    })
    write_report(generated / "service_smoke_suite_test.json", {
        "mode": "live", "timestamp": "2026-12-02T12:00:00Z", "results": [
            {"case": "gateway-503", "service": "payments", "evaluation": "CORRECT", "passed": True,
             "confidence": "HIGH", "validation_passed": True, "tool_calls_count": 0},
            {"case": "redis-backlog", "service": "notifications", "evaluation": "PARTIAL", "passed": False,
             "failed_stage": "investigation"},
        ],
    })

    index = client.get("/api/v1/benchmarks").json()
    run = index["runs"][0]
    assert len(index["runs"]) == 3 and index["unreadable_count"] == 0
    assert run["run_id"] == "generated-service_smoke_suite_test"
    assert run["mode"] == "live" and run["source"] == "smoke_suite" and run["total_scenarios"] == 2
    assert "scenarios" not in run

    smoke = client.get(f"/api/v1/benchmarks/{run['run_id']}").json()["scenarios"]
    assert smoke[0]["correctness"] == "CORRECT" and smoke[0]["tool_calls_count"] == 0
    assert smoke[1]["correctness"] == "PARTIAL" and smoke[1]["failure_stage"] is None
    assert smoke[1]["validation_passed"] is None and smoke[1]["tool_calls_count"] is None

    mock = client.get("/api/v1/benchmarks/benchmark_report_mock_test")
    assert mock.json()["mode"] == "mock" and mock.json()["source"] == "benchmark"
    assert "Internal evaluation fixture" not in mock.text and "Private raw error" not in mock.text
    failure = client.get("/api/v1/benchmarks/benchmark_report_live_test").json()["scenarios"][0]
    assert failure["failure_stage"] == "GEMINI_API_FAILURE" and failure["correctness"] is None
    assert failure["validation_passed"] is None and failure["tool_calls_count"] is None


def test_bad_reports_do_not_hide_available_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark_reports, "REPORTS_DIR", tmp_path)
    (tmp_path / "benchmark_report_broken.json").write_text("{", encoding="utf-8")
    write_report(tmp_path / "service_smoke_suite_telemetry.json", {"mode": "telemetry-only", "results": []})
    write_report(tmp_path / "service_smoke_suite_old.json", {
        "mode": "live", "date": "2026-11-30", "results": [
            {"case": "database-unreachable", "service": "payments", "failed_stage": "recovery", "passed": False},
        ],
    })

    index = client.get("/api/v1/benchmarks").json()
    assert index["unreadable_count"] == 1
    assert [run["run_id"] for run in index["runs"]] == ["service_smoke_suite_old"]
    assert index["runs"][0]["date_only"] is True
    assert client.get("/api/v1/benchmarks/benchmark_report_broken").status_code == 422
    assert client.get("/api/v1/benchmarks/service_smoke_suite_telemetry").status_code == 404
    assert client.get("/api/v1/benchmarks/unknown").status_code == 404
