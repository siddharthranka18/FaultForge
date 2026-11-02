"""
Evaluation and Ground Truth package for FaultForge.
Maintains known scenario causes completely separate from observed evidence.
"""

from typing import Any

from app.models.scenario import ScenarioGroundTruth
from app.evaluation.scenarios import (
    PAYMENT_PROVIDER_FAILURE_SCENARIO,
    DATABASE_POOL_EXHAUSTION_SCENARIO,
    NOTIFICATION_RATE_LIMIT_SCENARIO,
    PAYMENTS_DB_UNREACHABLE_SCENARIO,
    ORDERS_SERVICE_LATENCY_SCENARIO,
    NOTIFICATION_WORKER_CRASH_SCENARIO,
    REDIS_QUEUE_BACKLOG_SCENARIO,
    ScenarioRegistry,
    get_scenario_registry,
    get_scenario,
    list_scenarios,
)
from app.evaluation.context_builder import (
    build_rca_investigation_context,
    verify_rca_context_isolation,
    RCAContextIsolationError,
)
from app.evaluation.evaluator import (
    DiagnosisCorrectness,
    FailureStage,
    EvidenceQualityMetrics,
    DiagnosticEfficiencyMetrics,
    RCAScorecard,
    evaluate_rca_prediction,
)
from app.evaluation.repository import (
    save_scenario_to_db,
    get_scenario_from_db,
    list_scenarios_from_db,
)


def __getattr__(name: str) -> Any:
    """Lazy-load benchmark orchestrator to avoid circular imports during app.main initialization."""
    if name in (
        "BenchmarkRunner",
        "BenchmarkReport",
        "BenchmarkScenarioResult",
        "DeterministicBenchmarkMockProvider",
    ):
        from app.evaluation import benchmark
        return getattr(benchmark, name)
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


__all__ = [
    "ScenarioGroundTruth",
    "PAYMENT_PROVIDER_FAILURE_SCENARIO",
    "DATABASE_POOL_EXHAUSTION_SCENARIO",
    "NOTIFICATION_RATE_LIMIT_SCENARIO",
    "PAYMENTS_DB_UNREACHABLE_SCENARIO",
    "ORDERS_SERVICE_LATENCY_SCENARIO",
    "NOTIFICATION_WORKER_CRASH_SCENARIO",
    "REDIS_QUEUE_BACKLOG_SCENARIO",
    "ScenarioRegistry",
    "get_scenario_registry",
    "get_scenario",
    "list_scenarios",
    "build_rca_investigation_context",
    "verify_rca_context_isolation",
    "RCAContextIsolationError",
    "DiagnosisCorrectness",
    "FailureStage",
    "EvidenceQualityMetrics",
    "DiagnosticEfficiencyMetrics",
    "RCAScorecard",
    "evaluate_rca_prediction",
    "BenchmarkScenarioResult",
    "BenchmarkReport",
    "BenchmarkRunner",
    "DeterministicBenchmarkMockProvider",
    "save_scenario_to_db",
    "get_scenario_from_db",
    "list_scenarios_from_db",
]
