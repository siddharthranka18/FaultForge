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
        "contradicted_cause_patterns": [
            r"\b(?:payment )?gateway (?:is |was |remained |stayed )?(?:healthy|operational)\b",
            r"\b(?:payment )?gateway (?:did not|never) (?:return(?:ed)?|sen[dt]|respond(?:ed)? with) (?:an? |http )?503\b",
            r"\b503(?: response(?:s)?| errors?)? (?:did|do) not (?:cause|explain)\b",
        ],
    },
)

# 2. Deterministic Database Connection Pool Starvation Scenario
DATABASE_POOL_EXHAUSTION_SCENARIO = ScenarioGroundTruth(
    scenario_id="scenario-orders-db-pool-exhaustion-002",
    name="Postgres Database Connection Pool Exhaustion",
    description=(
        "Holds all connections allowed for a dedicated orders database login. "
        "Incoming order creation requests fail due to inability to acquire a database connection."
    ),
    injected_fault={
        "fault_type": "resource_exhaustion",
        "target": "orders_postgres_login",
        "max_connections": 2,
        "description": "The orders login has no available PostgreSQL connection slots",
    },
    affected_service="orders-service",
    expected_root_cause=(
        "Orders database connection capacity exhausted, causing PostgreSQL to reject new connections"
    ),
    expected_alert="OrdersDatabaseConnectionsExhausted",
    expected_evidence=[
        "order_failure_rate > 0.05",
        "orders_failed_total increasing",
        "orders_db_connection_rejections_1m > 0",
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
        "required_keywords": ["database", "connection"],
        "partial_keywords": ["database", "connection", "postgres", "pool"],
        "causal_evidence": {"source": "prometheus", "name": "orders_db_connection_rejections_1m", "value_above": 0},
        "contradicted_cause_patterns": [
            r"\b(?:database )?connection (?:slots|pool|capacity) (?:was|were|is|are) not (?:exhausted|full|saturated)\b",
            r"\bpostgres(?:ql)? (?:did not|never) reject(?:ed)? (?:any )?(?:new )?connections\b",
        ],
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
        "contradicted_cause_patterns": [
            r"\bprovider (?:did not|never) (?:return(?:ed)?|sen[dt]|respond(?:ed)? with) (?:an? |http )?429\b",
            r"\b429(?: response(?:s)?| errors?)? (?:did|do) not (?:cause|explain)\b",
        ],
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
        "contradicted_cause_patterns": [
            r"\bdatabase (?:was|is|remained|stayed) (?:reachable|healthy|connected)\b",
            r"\bdatabase connectivity (?:was|is|remained|stayed) (?:healthy|normal|unaffected)\b",
        ],
    },
)

# 5. Deterministic Orders Service Elevated Latency / Gateway Timeout Scenario
ORDERS_SERVICE_LATENCY_SCENARIO = ScenarioGroundTruth(
    scenario_id="scenario-orders-service-latency-005",
    name="Elevated Order Processing Latency and API Timeout",
    description=(
        "Adds an internal order processing delay that exceeds the orders API deadline and returns HTTP 504."
    ),
    injected_fault={
        "fault_type": "elevated_latency",
        "target": "orders_processing_pipeline",
        "delay_ms": 2000,
        "description": "Order processing exceeds the API's one-second processing deadline",
    },
    affected_service="orders-service",
    expected_root_cause=(
        "An internal processing delay caused order creation to exceed its deadline and return a timeout"
    ),
    expected_alert="OrderProcessingTimeouts",
    expected_evidence=[
        "order_failure_rate > 0.05",
        "orders_failed_total increasing",
        "orders_processing_timeouts_1m > 0",
    ],
    created_at=datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc),
    metadata={
        "category": "performance_degradation",
        "severity": "critical",
        "difficulty": "easy",
        "deterministic": True,
        "tags": ["orders", "latency", "timeout"],
        "required_keywords": ["processing", "order"],
        "partial_keywords": ["slow", "delay", "latency", "timeout"],
        "causal_evidence": {"source": "prometheus", "name": "orders_processing_timeouts_1m", "value_above": 0},
        "contradicted_cause_patterns": [r"\border processing (?:never|did not) (?:time out|exceed (?:its|the) deadline)\b"],
    },
)

# 6. Deterministic Notification Background Worker Crash Scenario
NOTIFICATION_WORKER_CRASH_SCENARIO = ScenarioGroundTruth(
    scenario_id="scenario-notification-worker-crash-006",
    name="Notification Worker Thread Termination / Crash",
    description=(
        "Stops a dedicated worker process while idle, then queues jobs while its heartbeat expires."
    ),
    injected_fault={
        "fault_type": "process_crash",
        "target": "notification_worker_loop",
        "description": "Dedicated consumer process stops before new jobs are queued",
    },
    affected_service="notification-service",
    expected_root_cause="The notification worker stopped consuming jobs and its heartbeat expired",
    expected_alert="NotificationWorkerUnavailable",
    expected_evidence=[
        "notification_worker_heartbeat_up == 0",
        "notification_queue_depth > 0",
    ],
    created_at=datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc),
    metadata={
        "category": "process_failure",
        "severity": "critical",
        "difficulty": "medium",
        "deterministic": True,
        "tags": ["notification", "worker", "crash", "thread"],
        "required_keywords": ["worker"],
        "partial_keywords": ["worker", "process", "exception", "failure"],
        "causal_evidence": {"source": "prometheus", "name": "notification_worker_heartbeat_up", "value": 0},
        "contradicted_cause_patterns": [r"\bworker heartbeat (?:was|is|remained|stayed) (?:present|current|healthy)\b"],
    },
)

# 7. Deterministic Redis Queue Backlog / Processing Starvation Scenario
REDIS_QUEUE_BACKLOG_SCENARIO = ScenarioGroundTruth(
    scenario_id="scenario-redis-queue-backlog-007",
    name="Redis Queue Saturation and Message Processing Backlog",
    description=(
        "Adds a controlled worker processing delay so delivery throughput falls below the rate of incoming jobs."
    ),
    injected_fault={
        "fault_type": "queue_backlog",
        "target": "redis_notification_queue",
        "processing_delay_seconds": 3,
        "description": "Notification jobs accumulate while the worker remains active",
    },
    affected_service="notification-service",
    expected_root_cause="The active notification worker processes jobs too slowly, causing the Redis queue to build up",
    expected_alert="NotificationQueueBacklog",
    expected_evidence=[
        "notification_queue_depth >= 5",
        "notification_worker_heartbeat_up == 1",
        "notification_processing_delay_seconds_1m > 0",
    ],
    created_at=datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc),
    metadata={
        "category": "queue_congestion",
        "severity": "warning",
        "difficulty": "medium",
        "deterministic": True,
        "tags": ["notification", "redis", "queue", "backlog"],
        "required_keywords": ["notification", "processing"],
        "partial_keywords": ["redis", "queue", "backlog", "congestion"],
        "causal_evidence": {"source": "prometheus", "name": "notification_processing_delay_seconds_1m", "value_above": 0},
        "contradicted_cause_patterns": [r"\bprocessing (?:delay|latency) (?:was|is|remained|stayed) (?:normal|unaffected)\b"],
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
