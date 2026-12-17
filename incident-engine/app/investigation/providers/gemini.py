import json
import logging
import os
from typing import Any, Dict, Optional, Type
from pydantic import BaseModel
from tenacity import Retrying, retry_if_exception, stop_after_attempt, wait_exponential_jitter

from app.config import (
    GEMINI_API_KEY,
    GEMINI_MODEL,
    GEMINI_REQUEST_TIMEOUT_SECONDS,
)
from app.investigation.exceptions import (
    ProviderAuthenticationError,
    ProviderRateLimitError,
    ProviderQuotaExceededError,
    ProviderTimeoutError,
    ProviderModelUnavailableError,
    ProviderResponseError,
)
from app.investigation.providers.base import LLMProvider

logger = logging.getLogger("faultforge.incident_engine.investigation.gemini")


def sanitize_schema_for_gemini(schema_or_model: Any) -> Any:
    """
    Remove 'additionalProperties' from JSON schema recursively.
    Google GenAI in Developer API mode (non-Vertex) rejects schemas with additionalProperties.
    """
    if hasattr(schema_or_model, "model_json_schema"):
        raw = schema_or_model.model_json_schema()
    elif isinstance(schema_or_model, dict):
        import copy
        raw = copy.deepcopy(schema_or_model)
    else:
        return schema_or_model

    def _strip(d: Any) -> Any:
        if isinstance(d, dict):
            d.pop("additionalProperties", None)
            d.pop("additional_properties", None)
            for v in d.values():
                _strip(v)
        elif isinstance(d, list):
            for item in d:
                _strip(item)
        return d

    return _strip(raw)


def _is_transient_gemini_error(exc: BaseException) -> bool:
    """Retry only transient rate limits, timeouts, and 5xx server failures."""
    if isinstance(exc, (ProviderRateLimitError, ProviderTimeoutError)):
        return True
    if isinstance(exc, ProviderResponseError):
        msg = str(exc).lower()
        return any(tok in msg for tok in ("http 500", "http 502", "http 503", "http 504", "unavailable", "server error"))
    return False


class GeminiProvider(LLMProvider):
    """
    Google Gemini provider implementing LLMProvider using the official `google-genai` SDK.
    Supports structured output schema generation, transient retries, token telemetry, and error mapping.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model_name: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        client: Optional[Any] = None,
        max_retries: int = 3,
        retry_initial_wait: float = 0.25,
    ):
        self._model_name = (
            model_name
            or os.getenv("GEMINI_MODEL")
            or GEMINI_MODEL
            or "gemini-3.5-flash-lite"
        )
        self._timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else float(os.getenv("GEMINI_REQUEST_TIMEOUT_SECONDS", GEMINI_REQUEST_TIMEOUT_SECONDS))
        )
        self._max_retries = max(1, max_retries)
        self._retry_initial_wait = max(0.0, retry_initial_wait)
        self.last_token_usage: Optional[Dict[str, int]] = None

        resolved_api_key = api_key or os.getenv("GEMINI_API_KEY")

        if client is not None:
            self._client = client
        else:
            if not resolved_api_key:
                raise ProviderAuthenticationError(
                    "GEMINI_API_KEY environment variable is not set. "
                    "Please configure a valid Google Gemini API key to enable AI investigations."
                )
            try:
                from google import genai
                from google.genai import types

                # Note: google.genai types.HttpOptions expects timeout in milliseconds.
                # Passing float seconds (e.g. 30.0) causes httpx to set timeout to 30ms (0.03s),
                # which results in premature SSL handshake or read timeouts.
                timeout_ms = int(self._timeout_seconds * 1000) if self._timeout_seconds else None
                http_options = types.HttpOptions(timeout=timeout_ms) if timeout_ms else None
                self._client = genai.Client(
                    api_key=resolved_api_key,
                    http_options=http_options,
                )
            except Exception as exc:
                logger.error("Failed to initialize Google GenAI Client: %s", exc)
                raise ProviderAuthenticationError(
                    f"Failed to initialize Gemini client: {exc}"
                ) from exc

    @property
    def provider_name(self) -> str:
        return "google-gemini"

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def timeout_seconds(self) -> float:
        return self._timeout_seconds

    @property
    def client(self) -> Any:
        return self._client

    def _invoke_generate_once(self, prompt: str, config: Any) -> Any:
        from google.genai import errors

        try:
            return self._client.models.generate_content(
                model=self._model_name,
                contents=prompt,
                config=config,
            )
        except errors.APIError as err:
            self._handle_api_error(err)
        except (TimeoutError, Exception) as exc:
            exc_str = str(exc).lower()
            if "timeout" in exc_str or "timed out" in exc_str or "handshake" in exc_str:
                raise ProviderTimeoutError(
                    f"Gemini request timed out after {self._timeout_seconds}s: {exc}"
                ) from exc
            if "authentication" in exc_str or "api_key" in exc_str:
                raise ProviderAuthenticationError(
                    f"Gemini authentication failed: {exc}"
                ) from exc
            logger.error("Unexpected error communicating with Gemini API: %s", exc)
            raise ProviderResponseError(
                f"Gemini API request failed: {exc}"
            ) from exc

    @staticmethod
    def _extract_token_usage(response: Any) -> Optional[Dict[str, int]]:
        usage = getattr(response, "usage_metadata", None)
        if usage is None:
            return None
        stats: Dict[str, int] = {}
        for field in ("prompt_token_count", "candidates_token_count", "total_token_count"):
            val = getattr(usage, field, None)
            if isinstance(val, int):
                stats[field] = val
        return stats or None

    def generate_investigation(
        self,
        prompt: str,
        system_instruction: str,
        response_schema: Type[BaseModel],
    ) -> Dict[str, Any]:
        """
        Invoke Gemini model using GenerateContentConfig with structured JSON schema
        and bounded exponential backoff on transient failures.
        """
        from google.genai import types

        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            response_mime_type="application/json",
            response_schema=sanitize_schema_for_gemini(response_schema),
            temperature=0.1,
        )

        retrying = Retrying(
            stop=stop_after_attempt(self._max_retries),
            wait=wait_exponential_jitter(initial=self._retry_initial_wait, max=4.0),
            retry=retry_if_exception(_is_transient_gemini_error),
            reraise=True,
        )
        response = retrying(self._invoke_generate_once, prompt, config)
        self.last_token_usage = self._extract_token_usage(response)
        if self.last_token_usage:
            logger.info("Gemini usage for %s: %s", self._model_name, self.last_token_usage)

        if not response or not getattr(response, "text", None):
            raise ProviderResponseError("Gemini returned an empty or missing response text.")

        raw_text = response.text.strip()
        try:
            parsed = json.loads(raw_text)
            if not isinstance(parsed, dict):
                raise ProviderResponseError(
                    f"Expected JSON object from Gemini, got {type(parsed).__name__}"
                )
            return parsed
        except json.JSONDecodeError as jde:
            logger.error("Failed to parse Gemini JSON output: %s (Raw: %s)", jde, raw_text)
            raise ProviderResponseError(
                f"Malformed JSON returned by Gemini: {jde}"
            ) from jde

    def verify_model_availability(self, fallback_to_generation: bool = True) -> bool:
        """
        Verify that the configured model exists and can be retrieved with the current credentials.
        If the metadata check encounters a transient connection/read timeout,
        optionally falls back to verifying via a lightweight generation probe.
        """
        from google.genai import errors, types

        # Step 1: Attempt standard metadata lookup
        try:
            model_info = self._client.models.get(model=self._model_name)
            return bool(model_info)
        except errors.APIError as err:
            if getattr(err, "code", None) == 404 or "not found" in str(err).lower():
                raise ProviderModelUnavailableError(
                    f"Configured Gemini model '{self._model_name}' was not found or is unavailable for this project."
                ) from err
            self._handle_api_error(err)
        except Exception as exc:
            exc_str = str(exc).lower()
            if "not found" in exc_str or "404" in exc_str:
                raise ProviderModelUnavailableError(
                    f"Configured Gemini model '{self._model_name}' is not found: {exc}"
                ) from exc

            is_timeout = (
                isinstance(exc, TimeoutError)
                or "timeout" in exc_str
                or "timed out" in exc_str
                or "handshake" in exc_str
            )
            if not is_timeout:
                logger.error("Error verifying Gemini model availability: %s", exc)
                raise ProviderResponseError(
                    f"Failed to verify model '{self._model_name}': {exc}"
                ) from exc

            if not fallback_to_generation:
                raise ProviderTimeoutError(
                    f"Gemini model availability check timed out after {self._timeout_seconds}s: {exc}"
                ) from exc

            # Step 2: Fallback verification via minimal generation probe
            logger.warning(
                "Model metadata lookup timed out (%s); attempting fallback verification via minimal generation probe.",
                exc,
            )
            try:
                probe_config = types.GenerateContentConfig(max_output_tokens=1)
                probe_response = self._client.models.generate_content(
                    model=self._model_name,
                    contents="ping",
                    config=probe_config,
                )
                return bool(probe_response and getattr(probe_response, "text", None) is not None)
            except errors.APIError as probe_err:
                if getattr(probe_err, "code", None) == 404 or "not found" in str(probe_err).lower():
                    raise ProviderModelUnavailableError(
                        f"Configured Gemini model '{self._model_name}' was not found or is unavailable for this project."
                    ) from probe_err
                self._handle_api_error(probe_err)
            except Exception as probe_exc:
                probe_str = str(probe_exc).lower()
                if "not found" in probe_str or "404" in probe_str:
                    raise ProviderModelUnavailableError(
                        f"Configured Gemini model '{self._model_name}' is not found: {probe_exc}"
                    ) from probe_exc
                if isinstance(probe_exc, TimeoutError) or "timeout" in probe_str or "timed out" in probe_str or "handshake" in probe_str:
                    raise ProviderTimeoutError(
                        f"Gemini model verification fallback timed out after {self._timeout_seconds}s: {probe_exc}"
                    ) from probe_exc
                logger.error("Error during fallback model verification: %s", probe_exc)
                raise ProviderResponseError(
                    f"Failed to verify model '{self._model_name}' during fallback: {probe_exc}"
                ) from probe_exc

    def _handle_api_error(self, err: Any) -> None:
        """Map google.genai.errors.APIError status codes and messages to domain exceptions."""
        code = getattr(err, "code", None)
        msg = str(err).lower()

        if code in (401, 403) or "api key" in msg or "permission_denied" in msg:
            raise ProviderAuthenticationError(
                f"Gemini authentication or permission failure (HTTP {code}): {err}"
            ) from err

        if code == 404 or "not found" in msg:
            raise ProviderModelUnavailableError(
                f"Configured Gemini model '{self._model_name}' is unavailable or not found (HTTP 404): {err}"
            ) from err

        if code == 429 or "resource_exhausted" in msg:
            if "quota" in msg or "credit" in msg or "billing" in msg:
                raise ProviderQuotaExceededError(
                    f"Gemini quota or credit limit exhausted (HTTP 429): {err}"
                ) from err
            raise ProviderRateLimitError(
                f"Gemini rate limit exceeded (HTTP 429): {err}"
            ) from err

        if code in (500, 502, 503, 504) or "server" in msg or "unavailable" in msg:
            raise ProviderResponseError(
                f"Gemini service unavailable or server error (HTTP {code}): {err}"
            ) from err

        raise ProviderResponseError(f"Gemini API error (HTTP {code}): {err}") from err
