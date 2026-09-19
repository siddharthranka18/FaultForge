import os
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL: str = os.getenv(
    "DATABASE_URL",
    "postgresql://faultforge:faultforge_dev@127.0.0.1:5433/faultforge_incidents"
)
DATABASE_ADMIN_URL: str = os.getenv(
    "DATABASE_ADMIN_URL",
    "postgresql://faultforge:faultforge_dev@127.0.0.1:5433/postgres"
)
PORT: int = int(os.getenv("PORT", "8004"))
PROMETHEUS_URL: str = os.getenv("PROMETHEUS_URL", "http://localhost:9090")
CORRELATION_WINDOW_SECONDS: int = int(os.getenv("CORRELATION_WINDOW_SECONDS", "300"))
