from prometheus_client import Counter

orders_created_total = Counter(
    "orders_created_total",
    "Total number of orders successfully created",
)

orders_failed_total = Counter(
    "orders_failed_total",
    "Total number of orders that failed to be created",
)
