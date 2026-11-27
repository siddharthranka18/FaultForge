from prometheus_client import Counter, Gauge

payments_created_total = Counter(
    "payments_created_total",
    "Total number of payments successfully created",
)

payments_creation_failed_total = Counter(
    "payments_creation_failed_total",
    "Total number of payments that failed to be created",
)

payment_attempts_total = Counter(
    "payment_attempts_total",
    "Total number of payment processing attempts",
)

payments_success_total = Counter(
    "payments_success_total",
    "Total number of payments successfully processed",
)

payment_failures_total = Counter(
    "payment_failures_total",
    "Total number of payment processing failures",
)

payment_gateway_responses_total = Counter(
    "payment_gateway_responses_total",
    "HTTP responses received from the configured payment gateway",
    ["status_code"],
)
payment_gateway_responses_total.labels(status_code="503")

payment_database_up = Gauge(
    "payment_database_up",
    "Whether the payments service can connect to and query its database (1 = reachable, 0 = probe failed)",
)
