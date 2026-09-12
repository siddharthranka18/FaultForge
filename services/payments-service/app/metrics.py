from prometheus_client import Counter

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
