from prometheus_client import Counter

notifications_queued_total = Counter(
    "notifications_queued_total",
    "Total number of notification jobs successfully pushed to Redis",
)

notifications_queue_failed_total = Counter(
    "notifications_queue_failed_total",
    "Total number of notification jobs that failed to enqueue",
)

notifications_processed_total = Counter(
    "notifications_processed_total",
    "Total number of notification jobs successfully sent",
)

notifications_failed_total = Counter(
    "notifications_failed_total",
    "Total number of notification jobs that exhausted all retries",
)

notification_retries_total = Counter(
    "notification_retries_total",
    "Total number of notification retry attempts",
)

notification_provider_responses_total = Counter(
    "notification_provider_responses_total",
    "HTTP responses received from the configured notification provider",
    ["status_code"],
)
notification_provider_responses_total.labels(status_code="429")

notification_processing_delay_seconds_total = Counter(
    "notification_processing_delay_seconds_total",
    "Seconds spent in the controlled notification job processing delay",
)

notifications_dlq_total = Counter(
    "notifications_dlq_total",
    "Total number of notification jobs moved to the dead-letter queue",
)
