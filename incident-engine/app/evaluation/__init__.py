"""
Evaluation and Ground Truth package for FaultForge.
Maintains known scenario causes completely separate from observed evidence.
"""

from app.models.scenario import ScenarioGroundTruth
from app.evaluation.scenarios import (
    PAYMENT_PROVIDER_FAILURE_SCENARIO,
    DATABASE_POOL_EXHAUSTION_SCENARIO,
    NOTIFICATION_RATE_LIMIT_SCENARIO,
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
    evaluate_rca_prediction,
    RCAScorecard,
)
from app.evaluation.repository import (
    save_scenario_to_db,
    get_scenario_from_db,
    list_scenarios_from_db,
)

__all__ = [
    "ScenarioGroundTruth",
    "PAYMENT_PROVIDER_FAILURE_SCENARIO",
    "DATABASE_POOL_EXHAUSTION_SCENARIO",
    "NOTIFICATION_RATE_LIMIT_SCENARIO",
    "ScenarioRegistry",
    "get_scenario_registry",
    "get_scenario",
    "list_scenarios",
    "build_rca_investigation_context",
    "verify_rca_context_isolation",
    "RCAContextIsolationError",
    "evaluate_rca_prediction",
    "RCAScorecard",
    "save_scenario_to_db",
    "get_scenario_from_db",
    "list_scenarios_from_db",
]
