from datetime import datetime, timezone
from typing import Dict, List, Optional
from app.models.scenario import ScenarioGroundTruth


# ============================================================================
# Deterministic Benchmark Scenarios
# ============================================================================

# 1. Deterministic Payment Provider Failure Scenario
PAYMENT_PROVIDER_FAILURE_SCENARIO = ScenarioGroundTruth(
    scenario_id="scenario-payment-provider-failure-001",
    name="Payment Gateway Service Outage",
    description=(
        "Simulates an unannounced outage of the third-party upstream merchant payment processor API. "
        "The external provider returns HTTP 503 Service Unavailable, inducing timeout errors and a "
        "rapid surge in payment failures while the payments-service itself remains healthy."
    ),
    injected_fault={
        "fault_type": "dependency_outage",
        "target": "external_payment_gateway",
        "http_status": 503,
        "latency_ms": 4500,
        "description": "Upstream merchant payment processor rejecting requests with HTTP 503 and high latency",
    },
    affected_service="payments-service",
    expected_root_cause=(
        "Third-party payment gateway latency spike and HTTP 503 response errors causing transaction processing failures"
    ),
    expected_alert="HighPaymentFailureRate",
    expected_evidence=[
        "payment_failure_rate > 0.05",
        "payment_failures_total increasing",
        "payments_success_total dropping to near zero",
        "service_up == 1",
    ],
    # Fixed UTC timestamp ensures complete determinism across test runs
    created_at=datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc),
    metadata={
        "category": "third_party_dependency",
        "severity": "critical",
        "difficulty": "medium",
        "deterministic": True,
        "tags": ["payments", "third-party", "gateway", "outage"],
    },
)

# 2. Deterministic Database Connection Pool Starvation Scenario
DATABASE_POOL_EXHAUSTION_SCENARIO = ScenarioGroundTruth(
    scenario_id="scenario-orders-db-pool-exhaustion-002",
    name="Postgres Database Connection Pool Exhaustion",
    description=(
        "Simulates connection pool leakage in orders-service leading to connection exhaustion. "
        "Incoming order creation requests fail due to inability to acquire a database connection."
    ),
    injected_fault={
        "fault_type": "resource_exhaustion",
        "target": "postgres_connection_pool",
        "max_connections": 20,
        "active_leaked_connections": 20,
        "description": "Postgres connection pool saturation caused by unclosed database connections",
    },
    affected_service="orders-service",
    expected_root_cause=(
        "Database connection pool capacity exhausted leading to order query rejection and creation failures"
    ),
    expected_alert="HighOrderFailureRate",
    expected_evidence=[
        "order_failure_rate > 0.05",
        "orders_failed_total increasing",
        "orders_created_total flatlined",
        "service_up == 1",
    ],
    created_at=datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc),
    metadata={
        "category": "resource_exhaustion",
        "severity": "critical",
        "difficulty": "medium",
        "deterministic": True,
        "tags": ["orders", "postgres", "connection_pool"],
    },
)

# 3. Deterministic Downstream Rate Limiting Scenario
NOTIFICATION_RATE_LIMIT_SCENARIO = ScenarioGroundTruth(
    scenario_id="scenario-notification-rate-limit-003",
    name="Notification Downstream Provider 429 Rate Limit",
    description=(
        "Simulates downstream email/SMS provider enforcing strict rate limits with HTTP 429 responses. "
        "The worker exhausts maximum retry budgets causing high retry rates and DLQ spillover."
    ),
    injected_fault={
        "fault_type": "rate_limiting",
        "target": "external_notification_api",
        "http_status": 429,
        "description": "Downstream notification gateway throttling requests with HTTP 429 Too Many Requests",
    },
    affected_service="notification-service",
    expected_root_cause=(
        "Downstream email gateway HTTP 429 rate limit responses forcing excessive worker retries and queue starvation"
    ),
    expected_alert="ExcessiveNotificationRetries",
    expected_evidence=[
        "notification_failure_rate > 0.05",
        "notification_retries_total increasing",
        "notification_retry_rate > 0.1",
        "service_up == 1",
    ],
    created_at=datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc),
    metadata={
        "category": "rate_limiting",
        "severity": "warning",
        "difficulty": "easy",
        "deterministic": True,
        "tags": ["notification", "rate_limit", "retries"],
    },
)


class ScenarioRegistry:
    """
    Catalog and registry of deterministic benchmark evaluation scenarios.
    Keeps scenarios strictly isolated from operational incident telemetry.
    """

    def __init__(self):
        self._scenarios: Dict[str, ScenarioGroundTruth] = {}
        # Pre-register default benchmark scenarios
        self.register(PAYMENT_PROVIDER_FAILURE_SCENARIO)
        self.register(DATABASE_POOL_EXHAUSTION_SCENARIO)
        self.register(NOTIFICATION_RATE_LIMIT_SCENARIO)

    def register(self, scenario: ScenarioGroundTruth) -> None:
        """Register or update a benchmark scenario."""
        self._scenarios[scenario.scenario_id] = scenario

    def get(self, scenario_id: str) -> Optional[ScenarioGroundTruth]:
        """Retrieve a scenario by its unique scenario_id."""
        return self._scenarios.get(scenario_id)

    def list(self) -> List[ScenarioGroundTruth]:
        """Return all registered benchmark scenarios."""
        return list(self._scenarios.values())

    def get_for_alert(self, service: str, alert_name: str) -> Optional[ScenarioGroundTruth]:
        """Find matching ground truth scenario based on service and alert rule."""
        svc_clean = (service or "").lower()
        alt_clean = (alert_name or "").lower()
        for s in self._scenarios.values():
            if s.affected_service.lower() in svc_clean and s.expected_alert.lower() in alt_clean:
                return s
        return None


# Global singleton registry
_global_registry = ScenarioRegistry()


def get_scenario_registry() -> ScenarioRegistry:
    """Return the global ScenarioRegistry singleton."""
    return _global_registry


def get_scenario(scenario_id: str) -> Optional[ScenarioGroundTruth]:
    """Retrieve a benchmark scenario by ID."""
    return _global_registry.get(scenario_id)


def list_scenarios() -> List[ScenarioGroundTruth]:
    """Return all registered benchmark scenarios."""
    return _global_registry.list()
