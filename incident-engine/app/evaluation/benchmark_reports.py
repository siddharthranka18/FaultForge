import json
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from app.evaluation.benchmark import BenchmarkReport
from app.evaluation.evaluator import DiagnosisCorrectness, FailureStage


REPORTS_DIR = Path(__file__).resolve().parents[3] / "evaluation" / "reports"


class ScenarioResultView(BaseModel):
    name: str
    service: str
    correctness: DiagnosisCorrectness | None = None
    diagnosis: str | None = None
    confidence: str | None = None
    validation_passed: bool | None = None
    tool_calls_count: int | None = None
    failure_stage: str | None = None


class BenchmarkRunSummary(BaseModel):
    run_id: str
    mode: Literal["mock", "live"]
    source: Literal["benchmark", "smoke_suite"]
    timestamp: datetime | None
    date_only: bool = False
    total_scenarios: int


class BenchmarkRun(BenchmarkRunSummary):
    scenarios: list[ScenarioResultView]


class BenchmarkIndex(BaseModel):
    runs: list[BenchmarkRunSummary]
    unreadable_count: int


class SavedSmokeResult(BaseModel):
    case: str
    service: str
    scenario_name: str | None = None
    diagnosis: str | None = None
    confidence: str | None = None
    evaluation: str | None = None
    validation_passed: bool | None = None
    tool_calls_count: int | None = None
    failed_stage: str | None = None
    passed: bool


class SavedSmokeReport(BaseModel):
    mode: Literal["live", "telemetry-only"]
    timestamp: datetime | None = None
    run_date: date | None = Field(default=None, alias="date")
    results: list[SavedSmokeResult]


def _report_paths():
    for directory in (REPORTS_DIR, REPORTS_DIR / "generated"):
        for pattern in ("benchmark_report_*.json", "service_smoke_suite_*.json"):
            for path in directory.glob(pattern):
                if path.is_file() and not path.is_symlink():
                    run_id = path.stem if directory == REPORTS_DIR else f"generated-{path.stem}"
                    yield run_id, path


def _smoke_result(result: SavedSmokeResult) -> ScenarioResultView:
    try:
        correctness = DiagnosisCorrectness(result.evaluation)
    except ValueError:
        correctness = None

    # The runner uses "investigation" for both a low grade and a failed execution.
    failure_stage = result.failed_stage
    if correctness is not None and failure_stage == "investigation":
        failure_stage = None
    if not result.passed and correctness is None and failure_stage is None:
        failure_stage = "setup"

    return ScenarioResultView(
        name=result.scenario_name or result.case.replace("-", " ").capitalize(),
        service={"payments": "payments-service", "orders": "orders-service", "notifications": "notification-service"}.get(
            result.service, result.service,
        ),
        correctness=correctness, diagnosis=result.diagnosis, confidence=result.confidence,
        validation_passed=result.validation_passed, tool_calls_count=result.tool_calls_count,
        failure_stage=failure_stage,
    )


def _read_run(run_id: str, path: Path) -> BenchmarkRun | None:
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    date_only = False
    if path.name.startswith("benchmark_report_"):
        report = BenchmarkReport.model_validate(payload)
        if not report.scenario_results or report.total_scenarios != len(report.scenario_results):
            raise ValueError("Invalid benchmark scenario count")
        scenarios = []
        for result in report.scenario_results:
            evaluated = result.failure_stage == FailureStage.NONE
            recorded_fields = result.model_fields_set
            scenarios.append(ScenarioResultView(
                name=result.scenario_name, service=result.affected_service,
                correctness=result.correctness if evaluated and "correctness" in recorded_fields else None,
                diagnosis=result.predicted_root_cause, confidence=result.confidence,
                validation_passed=result.validation_passed if evaluated and "validation_passed" in recorded_fields else None,
                tool_calls_count=result.tool_calls_count if evaluated and "tool_calls_count" in recorded_fields else None,
                failure_stage=result.failure_stage.value if not evaluated else None,
            ))
        mode, source, timestamp = report.mode, "benchmark", report.timestamp
    else:
        smoke = SavedSmokeReport.model_validate(payload)
        if smoke.mode == "telemetry-only":
            return None
        if not smoke.results:
            raise ValueError("No smoke scenarios were recorded")
        scenarios = [_smoke_result(result) for result in smoke.results]
        mode, source, timestamp = "live", "smoke_suite", smoke.timestamp
        if timestamp is None and smoke.run_date is not None:
            timestamp = datetime.combine(smoke.run_date, time.min, timezone.utc)
            date_only = True

    if timestamp is not None and timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return BenchmarkRun(
        run_id=run_id, mode=mode, source=source, timestamp=timestamp, date_only=date_only,
        total_scenarios=len(scenarios), scenarios=scenarios,
    )


def list_benchmark_runs() -> BenchmarkIndex:
    runs = []
    unreadable = 0
    for run_id, path in _report_paths():
        try:
            run = _read_run(run_id, path)
        except (OSError, ValueError):
            unreadable += 1
            continue
        if run is not None:
            runs.append(run)
    runs.sort(key=lambda run: (run.timestamp or datetime.min.replace(tzinfo=timezone.utc), run.run_id), reverse=True)
    return BenchmarkIndex(runs=runs, unreadable_count=unreadable)


def get_benchmark_run(run_id: str) -> BenchmarkRun | None:
    for candidate, path in _report_paths():
        if candidate == run_id:
            return _read_run(run_id, path)
    return None
