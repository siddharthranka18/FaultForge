import os
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL: str = os.getenv("DATABASE_URL", "postgresql://faultforge:faultforge_dev@127.0.0.1:15433/faultforge_notifications")

REDIS_HOST: str = os.getenv("REDIS_HOST", "127.0.0.1")
REDIS_PORT: int = int(os.getenv("REDIS_PORT", "6379"))
REDIS_QUEUE: str = os.getenv("REDIS_QUEUE", "notification_jobs")
REDIS_INFLIGHT = f"{REDIS_QUEUE}:inflight"
REDIS_DELAYED = f"{REDIS_QUEUE}:delayed"
REDIS_DLQ = f"{REDIS_QUEUE}:dlq"
WORKER_HEARTBEAT_KEY = f"{REDIS_QUEUE}:worker_heartbeat"
WORKER_HEARTBEAT_TTL_SECONDS = 20

WORKER_ID: str = os.getenv("WORKER_ID", "notification-worker-1")

POLL_TIMEOUT: int = int(os.getenv("POLL_TIMEOUT", "5"))
MAX_RETRIES: int = int(os.getenv("MAX_RETRIES", "3"))
RETRY_BACKOFF_BASE_SECONDS: float = float(os.getenv("RETRY_BACKOFF_BASE_SECONDS", "0.5"))
RETRY_BACKOFF_MAX_SECONDS: float = float(os.getenv("RETRY_BACKOFF_MAX_SECONDS", "30.0"))
MAX_POISON_ATTEMPTS: int = int(os.getenv("MAX_POISON_ATTEMPTS", "5"))
OUTBOX_SWEEP_INTERVAL_SECONDS: float = float(os.getenv("OUTBOX_SWEEP_INTERVAL_SECONDS", "30.0"))
OUTBOX_SWEEP_AGE_SECONDS: int = int(os.getenv("OUTBOX_SWEEP_AGE_SECONDS", "60"))
NOTIFICATION_PROVIDER_URL = os.getenv("NOTIFICATION_PROVIDER_URL")
NOTIFICATION_PROVIDER_TIMEOUT_SECONDS = float(os.getenv("NOTIFICATION_PROVIDER_TIMEOUT_SECONDS", "5"))

SIMULATE_NOTIFICATION_FAILURE: bool = os.getenv(
    "SIMULATE_NOTIFICATION_FAILURE",
    os.getenv("SIMULATE_PROVIDER_FAILURE", "false")
).lower() == "true"
SIMULATE_PROVIDER_FAILURE: bool = SIMULATE_NOTIFICATION_FAILURE
PROCESSING_DELAY_SECONDS: float = float(os.getenv("PROCESSING_DELAY_SECONDS", "0"))
