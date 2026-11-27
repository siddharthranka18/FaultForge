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
        "required_keywords": ["payment", "gateway"],
        "partial_keywords": ["timeout", "latency", "external", "third-party", "provider", "503"],
        "causal_evidence": [{
            "evidence_type": "log",
            "source": "payments-service",
            "name": "payment_gateway_response",
            "value": {"status_code": 503},
        }, {
            "evidence_type": "metric",
            "source": "prometheus",
            "name": "payment_gateway_503_responses_1m",
            "metadata": {"job": "payments-service", "status_code": "503"},
            "value_above": 0,
        }],
        "causal_claim_keywords": ["503"],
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
        "required_keywords": ["database", "pool"],
        "partial_keywords": ["database", "connection", "postgres", "pool"],
    },
)

# 3. Deterministic Downstream Rate Limiting Scenario
NOTIFICATION_RATE_LIMIT_SCENARIO = ScenarioGroundTruth(
    scenario_id="scenario-notification-rate-limit-003",
    name="Notification Downstream Provider 429 Rate Limit",
    description=(
        "Simulates downstream email/SMS provider enforcing strict rate limits with HTTP 429 responses. "
        "The worker retries delivery and records jobs as failed when they exhaust their retry budget."
    ),
    injected_fault={
        "fault_type": "rate_limiting",
        "target": "external_notification_api",
        "http_status": 429,
        "description": "Downstream notification gateway throttling requests with HTTP 429 Too Many Requests",
    },
    affected_service="notification-service",
    expected_root_cause=(
        "The downstream notification provider returned HTTP 429 and caused repeated delivery attempts"
    ),
    expected_alert="ExcessiveNotificationRetries",
    expected_evidence=[
        "notification_failure_rate > 0.05",
        "notification_retries_total increasing",
        "notification_retry_rate > 0.1",
        "notification_provider_429_responses_1m > 0",
        "service_up == 1",
    ],
    created_at=datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc),
    metadata={
        "category": "rate_limiting",
        "severity": "warning",
        "difficulty": "easy",
        "deterministic": True,
        "tags": ["notification", "rate_limit", "retries"],
        "required_keywords": ["429"],
        "partial_keywords": ["notification", "provider", "retries", "throttl"],
        "causal_evidence": {
            "evidence_type": "metric",
            "source": "prometheus",
            "name": "notification_provider_429_responses_1m",
            "metadata": {"job": "notification-service", "status_code": "429"},
            "value_above": 0,
        },
    },
)

# 4. Deterministic Postgres Database Down / Unreachable Scenario
PAYMENTS_DB_UNREACHABLE_SCENARIO = ScenarioGroundTruth(
    scenario_id="scenario-payments-db-unreachable-004",
    name="Postgres Database Unreachable for Payments Service",
    description=(
        "Simulates PostgreSQL database port or network connectivity failure. "
        "The payments service responds to /health/db with HTTP 503 and reports its database unreachable."
    ),
    injected_fault={
        "fault_type": "database_connectivity",
        "target": "postgres_database",
        "port": 5432,
        "error": "connection_refused",
        "description": "The payments API cannot connect to PostgreSQL and stays reachable over HTTP",
    },
    affected_service="payments-service",
    expected_root_cause="The payments service could not connect to its configured PostgreSQL database",
    expected_alert="PaymentDatabaseUnreachable",
    expected_evidence=[
        "payment_database_up == 0",
        "up{job=payments-service} == 1",
        "/health/db HTTP 503, database_status=unreachable",
    ],
    created_at=datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc),
    metadata={
        "category": "database_connectivity",
        "severity": "critical",
        "difficulty": "medium",
        "deterministic": True,
        "tags": ["payments", "database", "postgres", "connectivity"],
        "required_keywords": ["database"],
        "partial_keywords": ["database", "connection", "unreachable", "postgres"],
        "causal_evidence": {
            "evidence_type": "diagnostic_check",
            "source": "service_health",
            "name": "payments-service_health",
            "value": {"status_code": 503, "database_status": "unreachable"},
        },
    },
)

# 5. Deterministic Orders Service Elevated Latency / Gateway Timeout Scenario
ORDERS_SERVICE_LATENCY_SCENARIO = ScenarioGroundTruth(
    scenario_id="scenario-orders-service-latency-005",
    name="Elevated Order Processing Latency and Gateway Timeout",
    description=(
        "Simulates high internal processing delays in orders-service exceeding client timeout thresholds, "
        "causing request timeouts and high order failure rates."
    ),
    injected_fault={
        "fault_type": "elevated_latency",
        "target": "orders_processing_pipeline",
        "delay_ms": 6000,
        "description": "Severe order processing latency inducing client-side request timeout",
    },
    affected_service="orders-service",
    expected_root_cause=(
        "Elevated internal processing latency and gateway timeouts during order creation"
    ),
    expected_alert="HighOrderFailureRate",
    expected_evidence=[
        "order_failure_rate > 0.05",
        "orders_failed_total increasing",
        "order_latency_p99 elevated",
    ],
    created_at=datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc),
    metadata={
        "category": "performance_degradation",
        "severity": "critical",
        "difficulty": "easy",
        "deterministic": True,
        "tags": ["orders", "latency", "timeout"],
        "required_keywords": ["latency", "timeout"],
        "partial_keywords": ["slow", "delay", "latency", "timeout"],
    },
)

# 6. Deterministic Notification Background Worker Crash Scenario
NOTIFICATION_WORKER_CRASH_SCENARIO = ScenarioGroundTruth(
    scenario_id="scenario-notification-worker-crash-006",
    name="Notification Worker Thread Termination / Crash",
    description=(
        "Simulates worker loop unhandled exception leading to consumer termination "
        "and inability to process notifications."
    ),
    injected_fault={
        "fault_type": "process_crash",
        "target": "notification_worker_loop",
        "exit_code": 1,
        "description": "Worker loop unhandled exception leading to consumer termination",
    },
    affected_service="notification-service",
    expected_root_cause=(
        "Notification worker thread crash or unhandled exception stopping message consumption"
    ),
    expected_alert="HighNotificationFailureRate",
    expected_evidence=[
        "notification_failure_rate > 0.05",
        "notifications_failed_total increasing",
        "service_health failure",
    ],
    created_at=datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc),
    metadata={
        "category": "process_failure",
        "severity": "critical",
        "difficulty": "medium",
        "deterministic": True,
        "tags": ["notification", "worker", "crash", "thread"],
        "required_keywords": ["worker", "crash"],
        "partial_keywords": ["worker", "process", "exception", "failure"],
    },
)

# 7. Deterministic Redis Queue Backlog / Processing Starvation Scenario
REDIS_QUEUE_BACKLOG_SCENARIO = ScenarioGroundTruth(
    scenario_id="scenario-redis-queue-backlog-007",
    name="Redis Queue Saturation and Message Processing Backlog",
    description=(
        "Simulates extreme message queue depth buildup in Redis notification queue, "
        "causing processing starvation and worker retry exhaustion."
    ),
    injected_fault={
        "fault_type": "queue_backlog",
        "target": "redis_notification_queue",
        "queue_length": 5000,
        "description": "Redis job queue congestion causing message processing starvation",
    },
    affected_service="notification-service",
    expected_root_cause=(
        "Redis message queue saturation and backlog causing notification processing starvation and retry exhaustion"
    ),
    expected_alert="ExcessiveNotificationRetries",
    expected_evidence=[
        "notification_retry_rate > 0.1",
        "notification_retries_total increasing",
        "redis_queue_length > 1000",
    ],
    created_at=datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc),
    metadata={
        "category": "queue_congestion",
        "severity": "warning",
        "difficulty": "medium",
        "deterministic": True,
        "tags": ["notification", "redis", "queue", "backlog"],
        "required_keywords": ["redis", "queue"],
        "partial_keywords": ["redis", "queue", "backlog", "congestion"],
    },
)


class ScenarioRegistry:
    """
    Catalog and registry of deterministic benchmark evaluation scenarios.
    Keeps scenarios strictly isolated from operational incident telemetry.
    """

    def __init__(self):
        self._scenarios: Dict[str, ScenarioGroundTruth] = {}
        # Pre-register default benchmark scenarios (representing 7 realistic failure modes)
        self.register(PAYMENT_PROVIDER_FAILURE_SCENARIO)
        self.register(DATABASE_POOL_EXHAUSTION_SCENARIO)
        self.register(NOTIFICATION_RATE_LIMIT_SCENARIO)
        self.register(PAYMENTS_DB_UNREACHABLE_SCENARIO)
        self.register(ORDERS_SERVICE_LATENCY_SCENARIO)
        self.register(NOTIFICATION_WORKER_CRASH_SCENARIO)
        self.register(REDIS_QUEUE_BACKLOG_SCENARIO)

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
