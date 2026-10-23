import re
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional
from app.investigation.models import DiagnosticObservation


def sanitize_tool_error(error: Any) -> str:
    """
    Sanitize error messages to prevent leaking stack traces, credentials, or sensitive internals.
    """
    if not error:
        return "Unknown error"
    err_str = str(error)
    # Remove stack traces if present
    if "Traceback (most recent call last):" in err_str:
        lines = err_str.strip().splitlines()
        err_str = lines[-1] if lines else "Internal tool error"
    # Redact sensitive credentials/tokens
    err_str = re.sub(r'(bearer\s+)[a-zA-Z0-9_\-\.]+', r'\1[REDACTED]', err_str, flags=re.IGNORECASE)
    err_str = re.sub(r'(token[=:]\s*)[^\s&]+', r'\1[REDACTED]', err_str, flags=re.IGNORECASE)
    err_str = re.sub(r'(password[=:]\s*)[^\s&]+', r'\1[REDACTED]', err_str, flags=re.IGNORECASE)
    err_str = re.sub(r'(api_?key[=:]\s*)[^\s&]+', r'\1[REDACTED]', err_str, flags=re.IGNORECASE)
    if len(err_str) > 300:
        err_str = err_str[:300] + "..."
    return err_str.strip()


class DiagnosticTool(ABC):
    """
    Abstract base class for all restricted, read-only diagnostic tools.
    Every tool must declare its name, operational description, and parameter schema.
    Under NO circumstances may a tool perform remediation, write mutations, or shell execution.
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """Unique identifier of the diagnostic tool (e.g. 'query_prometheus_metric')."""
        pass

    @property
    @abstractmethod
    def description(self) -> str:
        """Precise operational description explaining what this tool checks and what it returns."""
        pass

    @property
    @abstractmethod
    def parameters_schema(self) -> Dict[str, Any]:
        """JSON Schema specification of allowed arguments."""
        pass

    @property
    def is_read_only(self) -> bool:
        """Enforces that this tool is strictly read-only."""
        return True

    @abstractmethod
    def execute(self, **kwargs: Any) -> DiagnosticObservation:
        """
        Execute the restricted read-only check and return a structured DiagnosticObservation.
        Must never perform side-effects or mutate system state.
        """
        pass
