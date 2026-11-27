from prometheus_client import Counter

orders_created_total = Counter(
    "orders_created_total",
    "Total number of orders successfully created",
)

orders_failed_total = Counter(
    "orders_failed_total",
    "Total number of orders that failed to be created",
)

orders_db_connection_rejections_total = Counter(
    "orders_db_connection_rejections_total",
    "Order requests rejected because PostgreSQL had no available connection slots for the service",
)

orders_processing_timeouts_total = Counter(
    "orders_processing_timeouts_total",
    "Order creation requests that exceeded their processing deadline",
)
