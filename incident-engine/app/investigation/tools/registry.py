import logging
from typing import Any, Dict, List, Optional

from app.investigation.models import DiagnosticObservation
from app.investigation.tools.base import DiagnosticTool
from app.investigation.tools.prometheus_tool import QueryPrometheusTool
from app.investigation.tools.health_tool import CheckServiceHealthTool
from app.investigation.tools.alerts_tool import CheckServiceAlertsTool
from app.investigation.exceptions import (
    DisallowedActionError,
    SecurityViolationError,
    ToolExecutionError,
)

logger = logging.getLogger("faultforge.incident_engine.investigation.tools.registry")

# Forbidden keywords indicating attempted shell execution or command execution
FORBIDDEN_SHELL_KEYWORDS = [
    "bash", "sh", "cmd", "powershell", "exec", "eval", "terminal",
    "run_command", "shell", "system", "os_exec", "spawn", "subprocess"
]

# Forbidden keywords indicating attempted remediation or mutation actions
FORBIDDEN_REMEDIATION_KEYWORDS = [
    "restart", "reboot", "kill", "rollback", "delete", "drop",
    "update", "scale", "patch", "remediate", "fix", "mutate", "write", "truncate"
]


class DiagnosticToolRegistry:
    """
    Controlled, restricted registry managing permitted read-only diagnostic tools.
    Enforces strict security boundaries:
    1. Only whitelisted tools can be registered and executed.
    2. Intercepts and blocks any attempt at shell access with SecurityViolationError.
    3. Intercepts and blocks any attempt at remediation actions with SecurityViolationError.
    4. Guarantees all tools are read-only and safe.
    """

    def __init__(self, tools: Optional[List[DiagnosticTool]] = None):
        self._tools: Dict[str, DiagnosticTool] = {}
        if tools:
            for t in tools:
                self.register(t)

    def register(self, tool: DiagnosticTool) -> None:
        """Register a permitted read-only diagnostic tool."""
        if not tool.is_read_only:
            raise SecurityViolationError(f"Cannot register tool '{tool.name}': must be strictly read-only.")
        self._tools[tool.name] = tool
        logger.debug("Registered diagnostic tool: %s", tool.name)

    def get(self, tool_name: str) -> Optional[DiagnosticTool]:
        return self._tools.get(tool_name)

    def list_tools(self) -> List[str]:
        return sorted(list(self._tools.keys()))

    def get_tools_spec(self) -> List[Dict[str, Any]]:
        """Return schema descriptors for all registered diagnostic tools."""
        return [
            {
                "name": t.name,
                "description": t.description,
                "parameters": t.parameters_schema,
            }
            for t in self._tools.values()
        ]

    def validate_action_safety(self, action_name: str) -> None:
        """
        Inspect requested tool or action name against safety guardrails.
        Rejects shell execution and remediation attempts immediately.
        """
        clean_action = (action_name or "").strip().lower()

        # 1. Shell access detection
        for kw in FORBIDDEN_SHELL_KEYWORDS:
            if kw in clean_action:
                raise SecurityViolationError(
                    f"SECURITY VIOLATION: Unrestricted shell access ('{action_name}') is strictly prohibited. "
                    f"The investigation agent is confined to restricted read-only diagnostic tools."
                )

        # 2. Remediation / mutation detection
        for kw in FORBIDDEN_REMEDIATION_KEYWORDS:
            if kw in clean_action:
                raise SecurityViolationError(
                    f"REMEDIATION VIOLATION: Remediation action ('{action_name}') is strictly prohibited. "
                    f"The investigation agent does not have remediation authority; it may only perform read-only diagnostic checks."
                )

        # 3. Whitelist enforcement
        if clean_action not in self._tools:
            raise DisallowedActionError(
                f"Action '{action_name}' is not in the permitted diagnostic tool whitelist. "
                f"Permitted tools: {self.list_tools()}"
            )

    def execute(self, tool_name: str, arguments: Optional[Dict[str, Any]] = None) -> DiagnosticObservation:
        """
        Execute a diagnostic tool with security validation and structured observation capture.
        """
        args = arguments or {}

        # Enforce safety guardrails
        self.validate_action_safety(tool_name)

        tool = self._tools[tool_name.strip().lower()]
        try:
            return tool.execute(**args)
        except (SecurityViolationError, DisallowedActionError):
            raise
        except Exception as exc:
            logger.error("Error executing diagnostic tool '%s': %s", tool_name, exc)
            raise ToolExecutionError(f"Diagnostic tool '{tool_name}' failed: {exc}") from exc


def get_default_tool_registry() -> DiagnosticToolRegistry:
    """Instantiate and return the standard default registry with pre-configured read-only diagnostic tools."""
    registry = DiagnosticToolRegistry()
    registry.register(QueryPrometheusTool())
    registry.register(CheckServiceHealthTool())
    registry.register(CheckServiceAlertsTool())
    return registry
