import os
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL: str = os.getenv(
    "DATABASE_URL",
    "postgresql://faultforge:faultforge_dev@127.0.0.1:15433/faultforge_incidents"
)
DATABASE_ADMIN_URL: str = os.getenv(
    "DATABASE_ADMIN_URL",
    "postgresql://faultforge:faultforge_dev@127.0.0.1:15433/postgres"
)
PORT: int = int(os.getenv("PORT", "8004"))
PROMETHEUS_URL: str = os.getenv("PROMETHEUS_URL", "http://localhost:9090")
CORRELATION_WINDOW_SECONDS: int = int(os.getenv("CORRELATION_WINDOW_SECONDS", "300"))
PROMETHEUS_POLL_INTERVAL_SECONDS: int = int(os.getenv("PROMETHEUS_POLL_INTERVAL_SECONDS", "10"))
ENABLE_PROMETHEUS_POLLING: bool = os.getenv("ENABLE_PROMETHEUS_POLLING", "true").lower() in ("true", "1", "yes")
PROMETHEUS_REQUEST_TIMEOUT_SECONDS: float = float(os.getenv("PROMETHEUS_REQUEST_TIMEOUT_SECONDS", "5.0"))

# Google Gemini LLM Provider Configuration
GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
GEMINI_REQUEST_TIMEOUT_SECONDS: float = float(os.getenv("GEMINI_REQUEST_TIMEOUT_SECONDS", "30.0"))
