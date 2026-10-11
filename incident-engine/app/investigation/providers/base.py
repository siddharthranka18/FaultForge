from abc import ABC, abstractmethod
from typing import Any, Dict, Optional, Type
from pydantic import BaseModel


class LLMProvider(ABC):
    """
    Abstract interface for LLM providers.
    Decouples the investigation workflow from specific model vendors,
    allowing Google Gemini, Groq, Anthropic, or local models to be used
    without rewriting investigation logic.
    """

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Vendor identifier (e.g. 'google-gemini')."""
        pass

    @property
    @abstractmethod
    def model_name(self) -> str:
        """Active model identifier (e.g. 'gemini-2.5-flash-lite')."""
        pass

    @abstractmethod
    def generate_investigation(
        self,
        prompt: str,
        system_instruction: str,
        response_schema: Type[BaseModel],
    ) -> Dict[str, Any]:
        """
        Send prompt to LLM and return structured JSON dictionary matching response_schema.
        Must map vendor-specific errors to standardized investigation exceptions.
        """
        pass

    @abstractmethod
    def verify_model_availability(self) -> bool:
        """
        Check that the configured model is available and accessible.
        Raises ProviderModelUnavailableError if unavailable.
        """
        pass
