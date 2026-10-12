from typing import Optional, List


class InvestigationError(Exception):
    """Base exception for all investigation engine errors."""
    pass


class IncidentNotFoundError(InvestigationError):
    """Raised when the specified incident ID does not exist."""
    pass


class GroundTruthLeakageError(InvestigationError):
    """Raised when ground truth information leaks into the investigation workflow."""
    pass


class ProviderAuthenticationError(InvestigationError):
    """Raised when LLM provider authentication fails (missing, invalid, or forbidden API key)."""
    pass


class ProviderRateLimitError(InvestigationError):
    """Raised when LLM provider rate limits are exceeded (HTTP 429)."""
    pass


class ProviderQuotaExceededError(InvestigationError):
    """Raised when LLM provider quota, credits, or free-tier usage are exhausted."""
    pass


class ProviderTimeoutError(InvestigationError):
    """Raised when LLM provider request times out."""
    pass


class ProviderModelUnavailableError(InvestigationError):
    """Raised when the requested model is not found or unavailable in the account project."""
    pass


class ProviderResponseError(InvestigationError):
    """Raised when LLM provider returns an invalid, empty, or malformed response."""
    pass


class InvestigationValidationError(InvestigationError):
    """Raised when investigation result fails validation (e.g. fabricated evidence references)."""
    def __init__(self, message: str, flags: Optional[List[str]] = None):
        super().__init__(message)
        self.flags = flags or []


class ToolExecutionError(InvestigationError):
    """Raised when a diagnostic tool execution fails."""
    pass


class DisallowedActionError(InvestigationError):
    """Raised when an agent requests an action or tool outside the permitted whitelist."""
    pass


class SecurityViolationError(DisallowedActionError):
    """Raised when an agent attempts shell execution or prohibited remediation commands."""
    pass


class MaxIterationsReachedError(InvestigationError):
    """Raised when an agent exceeds the maximum allowed diagnostic iterations without concluding."""
    pass
