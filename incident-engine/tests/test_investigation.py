import uuid
from datetime import datetime, timezone
from typing import Any, Dict
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.db.repository import (
    create_incident,
    create_incident_evidence,
    get_incident_by_id,
)
from app.evaluation.scenarios import PAYMENT_PROVIDER_FAILURE_SCENARIO
from app.evaluation.repository import save_scenario_to_db
from app.evaluation.context_builder import (
    build_rca_investigation_context,
    RCAContextIsolationError,
)
from app.investigation import (
    ConfidenceLevel,
    SupportingEvidenceItem,
    StructuredInvestigationOutput,
    ValidationSummary,
    InvestigationResult,
    investigate_incident,
    validate_investigation_result,
    build_investigation_prompt,
    IncidentNotFoundError,
    GroundTruthLeakageError,
    ProviderAuthenticationError,
    ProviderRateLimitError,
    ProviderQuotaExceededError,
    ProviderTimeoutError,
    ProviderModelUnavailableError,
    ProviderResponseError,
    InvestigationValidationError,
    GeminiProvider,
    LLMProvider,
)

client = TestClient(app)


# ============================================================================
# Helpers and Mock Providers
# ============================================================================

class MockLLMProvider(LLMProvider):
    """Mock LLM Provider for unit tests to ensure zero external API calls."""

    def __init__(self, response_payload: Dict[str, Any], model_name: str = "gemini-3.5-flash-lite"):
        self._payload = response_payload
        self._model_name = model_name

    @property
    def provider_name(self) -> str:
        return "mock-gemini"

    @property
    def model_name(self) -> str:
        return self._model_name

    def generate_investigation(self, prompt: str, system_instruction: str, response_schema: Any) -> Dict[str, Any]:
        return self._payload

    def verify_model_availability(self) -> bool:
        return True


def create_test_incident_with_evidence():
    """Create a persistent test incident with two realistic telemetry evidence records."""
    unique_suffix = uuid.uuid4().hex[:6]
    service = f"payments-service-{unique_suffix}"
    incident_id = f"inc-{unique_suffix}-001"

    create_incident(
        incident_id=incident_id,
        service=service,
        alert_name="HighPaymentFailureRate",
        severity="critical",
        title="High payment failure rate detected",
        description="Payment failure rate increased significantly above threshold",
    )

    ev1_id = f"evi-met-failrate-{unique_suffix}"
    create_incident_evidence(
        evidence_id=ev1_id,
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failure_rate",
        value=0.28,
        metadata={"service": service, "threshold": 0.05},
        description="Observed payment failure rate of 0.28 failures/sec",
    )

    ev2_id = f"evi-met-lat-{unique_suffix}"
    create_incident_evidence(
        evidence_id=ev2_id,
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_latency_p99",
        value={"p99": 2.45, "p95": 1.12},
        metadata={"service": service, "route": "/api/v1/payments"},
        description="P99 latency elevated to 2.45s",
    )

    return incident_id, service, ev1_id, ev2_id


# ============================================================================
# Requirement 1: Context uses persisted observed evidence
# ============================================================================

def test_investigation_context_uses_persisted_evidence():
    """Verify investigation context is constructed from persisted incident and evidence records."""
    incident_id, service, ev1_id, ev2_id = create_test_incident_with_evidence()

    context = build_rca_investigation_context(incident_id)

    assert context["incident_id"] == incident_id
    assert context["service"] == service
    assert context["alert_name"] == "HighPaymentFailureRate"
    assert context["evidence_count"] >= 2

    evidence_ids = [e["evidence_id"] for e in context["observed_evidence"]]
    assert ev1_id in evidence_ids
    assert ev2_id in evidence_ids

    # Find ev1 record and verify values
    ev1_record = next(e for e in context["observed_evidence"] if e["evidence_id"] == ev1_id)
    assert ev1_record["name"] == "payment_failure_rate"
    assert ev1_record["value"] == 0.28

    ev2_record = next(e for e in context["observed_evidence"] if e["evidence_id"] == ev2_id)
    assert ev2_record["value"] == {"p99": 2.45, "p95": 1.12}


# ============================================================================
# Requirement 2: Ground-truth isolation strictly enforced
# ============================================================================

def test_ground_truth_isolation_strictly_enforced():
    """
    Verify ground truth scenario metadata does NOT leak into investigation context or prompt.
    Evaluator scenario data in the database must remain completely invisible to the agent.
    """
    incident_id, service, ev1_id, ev2_id = create_test_incident_with_evidence()

    # Save known ground truth scenario to evaluation_scenarios table
    save_scenario_to_db(PAYMENT_PROVIDER_FAILURE_SCENARIO)

    # Build investigation context and prompt
    context = build_rca_investigation_context(incident_id)
    prompt = build_investigation_prompt(context)

    # Verify no hidden ground-truth fields are present
    forbidden_keys = [
        "expected_root_cause",
        "injected_fault",
        "ground_truth",
        "scenario_ground_truth",
        "evaluation_scenario",
        "scenario_id",
        "expected_evidence",
        "expected_alert",
    ]

    for key in forbidden_keys:
        assert key not in context
        assert f'"{key}"' not in prompt

    # Verify that attempting to inject ground truth into context raises GroundTruthLeakageError
    contaminated_context = dict(context)
    contaminated_context["expected_root_cause"] = "Secret simulated fault"
    with pytest.raises(GroundTruthLeakageError):
        build_investigation_prompt(contaminated_context)


# ============================================================================
# Requirement 3: Valid structured output accepted
# ============================================================================

def test_valid_structured_output_accepted():
    """Verify that valid structured LLM output matching observed evidence is accepted."""
    incident_id, service, ev1_id, ev2_id = create_test_incident_with_evidence()

    valid_payload = {
        "incident_id": incident_id,
        "suspected_root_cause": "External payment gateway timeout causing connection pool backup",
        "supporting_evidence_ids": [ev1_id, ev2_id],
        "supporting_evidence": [
            {
                "evidence_id": ev1_id,
                "observed_value": 0.28,
                "reasoning": "Elevated failure rate of 0.28/s directly correlates with downstream timeout rate",
            },
            {
                "evidence_id": ev2_id,
                "observed_value": {"p99": 2.45, "p95": 1.12},
                "reasoning": "P99 latency spike to 2.45s confirms slow upstream response times",
            },
        ],
        "alternative_hypotheses": [
            "Database lock contention on payments ledger table",
            "Redis rate limiter cache miss exhaustion",
        ],
        "confidence": "HIGH",
        "confidence_justification": "Direct telemetry corroboration from failure rate and latency metrics with no contradictory signals",
        "missing_evidence": [
            "Downstream HTTP gateway status code breakdown",
        ],
        "recommended_next_action": "Check egress network latency and HTTP 5xx breakdown to payment provider gateway",
    }

    mock_provider = MockLLMProvider(valid_payload)
    result = investigate_incident(incident_id=incident_id, provider=mock_provider, strict=True)

    assert result.status == "success"
    assert result.incident_id == incident_id
    assert result.investigation is not None
    assert result.investigation.suspected_root_cause == "External payment gateway timeout causing connection pool backup"
    assert result.investigation.confidence == ConfidenceLevel.HIGH
    assert result.validation.is_valid is True
    assert result.validation.status == "VALID"
    assert result.validation.validated_evidence_count == 2
    assert result.validation.fabricated_evidence_count == 0
    assert len(result.validation.flags) == 0


# ============================================================================
# Requirement 4: Fabricated evidence references rejected or flagged
# ============================================================================

def test_fabricated_evidence_references_flagged_and_rejected():
    """Verify that hallucinated/fabricated evidence IDs are detected and flagged or rejected."""
    incident_id, service, ev1_id, ev2_id = create_test_incident_with_evidence()

    fake_id = "evi-hallucinated-fake-999"
    hallucinated_payload = {
        "incident_id": incident_id,
        "suspected_root_cause": "Memory leak in payments service worker",
        "supporting_evidence_ids": [fake_id],
        "supporting_evidence": [
            {
                "evidence_id": fake_id,
                "observed_value": 99.9,
                "reasoning": "Invented metric",
            }
        ],
        "alternative_hypotheses": [],
        "confidence": "HIGH",
        "confidence_justification": "Based on imaginary data",
        "missing_evidence": [],
        "recommended_next_action": "Inspect heap dump",
    }

    mock_provider = MockLLMProvider(hallucinated_payload)

    # In strict mode: raises InvestigationValidationError
    with pytest.raises(InvestigationValidationError) as exc_info:
        investigate_incident(incident_id=incident_id, provider=mock_provider, strict=True)
    assert "FABRICATED_EVIDENCE_ID" in str(exc_info.value)

    # In non-strict mode: returns flagged result
    result = investigate_incident(incident_id=incident_id, provider=mock_provider, strict=False)
    assert result.status == "flagged"
    assert result.validation.is_valid is False
    assert result.validation.status == "FLAGGED"
    assert result.validation.fabricated_evidence_count == 1
    assert any("FABRICATED_EVIDENCE_ID" in f for f in result.validation.flags)


# ============================================================================
# Requirement 5: Unsupported metric values flagged
# ============================================================================

def test_unsupported_metric_values_flagged():
    """Verify that citing a real evidence ID with an invented/hallucinated value is detected."""
    incident_id, service, ev1_id, ev2_id = create_test_incident_with_evidence()

    mismatched_payload = {
        "incident_id": incident_id,
        "suspected_root_cause": "Network partition",
        "supporting_evidence_ids": [ev1_id],
        "supporting_evidence": [
            {
                "evidence_id": ev1_id,
                "observed_value": 999.0,  # Real value is 0.28!
                "reasoning": "Claimed 999.0 instead of actual 0.28",
            }
        ],
        "alternative_hypotheses": [],
        "confidence": "HIGH",
        "confidence_justification": "Testing mismatch",
        "missing_evidence": [],
        "recommended_next_action": "Check routing tables",
    }

    mock_provider = MockLLMProvider(mismatched_payload)

    with pytest.raises(InvestigationValidationError) as exc_info:
        investigate_incident(incident_id=incident_id, provider=mock_provider, strict=True)
    assert "UNSUPPORTED_METRIC_VALUE" in str(exc_info.value)


# ============================================================================
# Requirement 6: False execution claims flagged and rejected
# ============================================================================

def test_false_execution_claims_flagged_and_rejected():
    """Verify that an agent falsely claiming to have executed remediation is detected."""
    incident_id, service, ev1_id, ev2_id = create_test_incident_with_evidence()

    execution_claim_payload = {
        "incident_id": incident_id,
        "suspected_root_cause": "Deadlock on payments table",
        "supporting_evidence_ids": [ev1_id],
        "supporting_evidence": [
            {
                "evidence_id": ev1_id,
                "observed_value": 0.28,
                "reasoning": "Corroborated",
            }
        ],
        "alternative_hypotheses": [],
        "confidence": "HIGH",
        "confidence_justification": "Corroborated",
        "missing_evidence": [],
        # False execution claim:
        "recommended_next_action": "I have restarted the payments service container and applied the database pool patch",
    }

    mock_provider = MockLLMProvider(execution_claim_payload)

    with pytest.raises(InvestigationValidationError) as exc_info:
        investigate_incident(incident_id=incident_id, provider=mock_provider, strict=True)
    assert "FALSE_EXECUTION_CLAIM" in str(exc_info.value)


# ============================================================================
# Requirement 7: Missing evidence and honest uncertainty
# ============================================================================

def test_missing_evidence_and_uncertainty_handled_honestly():
    """Verify that incidents with scarce or zero evidence are handled transparently."""
    unique_suffix = uuid.uuid4().hex[:6]
    incident_id = f"inc-empty-{unique_suffix}"

    create_incident(
        incident_id=incident_id,
        service=f"orders-service-{unique_suffix}",
        alert_name="OrdersQueueStalled",
        severity="warning",
        title="Orders queue stalled",
    )

    # Empty evidence context
    empty_evidence_payload = {
        "incident_id": incident_id,
        "suspected_root_cause": "Unknown — insufficient telemetry evidence collected so far",
        "supporting_evidence_ids": [],
        "supporting_evidence": [],
        "alternative_hypotheses": [
            "Worker process deadlock",
            "Redis broker disconnect",
        ],
        "confidence": "LOW",
        "confidence_justification": "No observed telemetry snapshots exist for this incident; root cause cannot be confirmed",
        "missing_evidence": [
            "Worker queue depth metric",
            "Redis connection pool utilization",
            "Application error logs",
        ],
        "recommended_next_action": "Trigger evidence collection snapshot via /api/v1/incidents/{incident_id}/evidence/collect",
    }

    mock_provider = MockLLMProvider(empty_evidence_payload)
    result = investigate_incident(incident_id=incident_id, provider=mock_provider, strict=True)

    assert result.status == "success"
    assert result.investigation.confidence == ConfidenceLevel.LOW
    assert len(result.investigation.missing_evidence) >= 2
    assert result.validation.is_valid is True

    # If the model claims HIGH confidence with zero evidence:
    overconfident_payload = dict(empty_evidence_payload)
    overconfident_payload["confidence"] = "HIGH"
    mock_overconfident = MockLLMProvider(overconfident_payload)

    with pytest.raises(InvestigationValidationError) as exc_info:
        investigate_incident(incident_id=incident_id, provider=mock_overconfident, strict=True)
    assert "UNJUSTIFIED_HIGH_CONFIDENCE" in str(exc_info.value)


# ============================================================================
# Requirement 8: Provider error handling (Auth, Rate Limits, Quota, Timeouts)
# ============================================================================

def test_gemini_provider_missing_api_key_raises_auth_error():
    """Verify missing GEMINI_API_KEY environment variable raises ProviderAuthenticationError."""
    with patch.dict("os.environ", {}, clear=True):
        with pytest.raises(ProviderAuthenticationError) as exc_info:
            GeminiProvider(api_key=None)
        assert "GEMINI_API_KEY" in str(exc_info.value)


def test_gemini_provider_maps_api_errors():
    """Verify GeminiProvider maps Google GenAI API errors to domain exceptions."""
    from google.genai import errors

    # Mock client
    mock_client = MagicMock()
    provider = GeminiProvider(api_key="test-key", client=mock_client)

    # 1. HTTP 401 Authentication Failure
    mock_client.models.generate_content.side_effect = errors.ClientError(
        code=401, response_json={"error": {"message": "Invalid API key"}}
    )
    with pytest.raises(ProviderAuthenticationError):
        provider.generate_investigation("prompt", "sys", StructuredInvestigationOutput)

    # 2. HTTP 429 Quota Exhaustion
    mock_client.models.generate_content.side_effect = errors.ClientError(
        code=429, response_json={"error": {"message": "Quota exceeded for quota metric 'GenerateContentRequests'"}}
    )
    with pytest.raises(ProviderQuotaExceededError):
        provider.generate_investigation("prompt", "sys", StructuredInvestigationOutput)

    # 3. HTTP 429 Rate Limit
    mock_client.models.generate_content.side_effect = errors.ClientError(
        code=429, response_json={"error": {"message": "Rate limit reached: ResourceExhausted"}}
    )
    with pytest.raises(ProviderRateLimitError):
        provider.generate_investigation("prompt", "sys", StructuredInvestigationOutput)

    # 4. HTTP 404 Model Unavailable
    mock_client.models.generate_content.side_effect = errors.ClientError(
        code=404, response_json={"error": {"message": "Model gemini-fake not found"}}
    )
    with pytest.raises(ProviderModelUnavailableError):
        provider.generate_investigation("prompt", "sys", StructuredInvestigationOutput)

    # 5. Timeout
    mock_client.models.generate_content.side_effect = TimeoutError("Connection timed out")
    with pytest.raises(ProviderTimeoutError):
        provider.generate_investigation("prompt", "sys", StructuredInvestigationOutput)

    # 6. Malformed JSON
    mock_response = MagicMock()
    mock_response.text = "{ not valid json "
    mock_client.models.generate_content.side_effect = None
    mock_client.models.generate_content.return_value = mock_response
    with pytest.raises(ProviderResponseError) as exc_info:
        provider.generate_investigation("prompt", "sys", StructuredInvestigationOutput)
    assert "Malformed JSON" in str(exc_info.value)


def test_gemini_model_availability_verification():
    """Verify verify_model_availability catches non-existent models."""
    from google.genai import errors

    mock_client = MagicMock()
    provider = GeminiProvider(api_key="test-key", model_name="gemini-unknown", client=mock_client)

    mock_client.models.get.side_effect = errors.ClientError(
        code=404, response_json={"error": {"message": "Model not found"}}
    )
    with pytest.raises(ProviderModelUnavailableError):
        provider.verify_model_availability()


def test_gemini_model_availability_timeout_fallback_success():
    """Verify verify_model_availability falls back to minimal generation probe on transient metadata timeout."""
    mock_client = MagicMock()
    provider = GeminiProvider(api_key="test-key", model_name="gemini-3.5-flash-lite", client=mock_client)

    # models.get times out with SSL handshake timeout
    mock_client.models.get.side_effect = TimeoutError("_ssl.c:983: The handshake operation timed out")

    # Minimal probe generation succeeds
    mock_probe_response = MagicMock()
    mock_probe_response.text = "pong"
    mock_client.models.generate_content.return_value = mock_probe_response

    assert provider.verify_model_availability(fallback_to_generation=True) is True
    mock_client.models.generate_content.assert_called_once()


def test_gemini_model_availability_timeout_without_fallback_raises_timeout_error():
    """Verify verify_model_availability raises ProviderTimeoutError when fallback is disabled."""
    mock_client = MagicMock()
    provider = GeminiProvider(api_key="test-key", model_name="gemini-3.5-flash-lite", client=mock_client)

    mock_client.models.get.side_effect = TimeoutError("_ssl.c:983: The handshake operation timed out")

    with pytest.raises(ProviderTimeoutError) as exc_info:
        provider.verify_model_availability(fallback_to_generation=False)
    assert "timed out" in str(exc_info.value)


def test_gemini_model_availability_probe_timeout_raises_timeout_error():
    """Verify ProviderTimeoutError is raised when both metadata lookup and fallback probe time out."""
    mock_client = MagicMock()
    provider = GeminiProvider(api_key="test-key", model_name="gemini-3.5-flash-lite", client=mock_client)

    mock_client.models.get.side_effect = TimeoutError("The handshake operation timed out")
    mock_client.models.generate_content.side_effect = TimeoutError("The read operation timed out")

    with pytest.raises(ProviderTimeoutError):
        provider.verify_model_availability(fallback_to_generation=True)


def test_gemini_model_availability_probe_detects_unavailable_model():
    """Verify fallback generation probe still surfaces ProviderModelUnavailableError if model is 404."""
    from google.genai import errors

    mock_client = MagicMock()
    provider = GeminiProvider(api_key="test-key", model_name="gemini-nonexistent", client=mock_client)

    mock_client.models.get.side_effect = TimeoutError("The handshake operation timed out")
    mock_client.models.generate_content.side_effect = errors.ClientError(
        code=404, response_json={"error": {"message": "Model not found"}}
    )

    with pytest.raises(ProviderModelUnavailableError):
        provider.verify_model_availability(fallback_to_generation=True)


def test_gemini_http_options_timeout_in_milliseconds():
    """Verify GeminiProvider converts seconds to milliseconds for google.genai types.HttpOptions."""
    with patch("google.genai.Client") as mock_client_cls:
        provider = GeminiProvider(api_key="fake-test-key", timeout_seconds=45.0)
        assert provider.timeout_seconds == 45.0
        mock_client_cls.assert_called_once()
        _, kwargs = mock_client_cls.call_args
        http_options = kwargs.get("http_options")
        assert http_options is not None
        assert http_options.timeout == 45000  # 45 seconds * 1000 = 45000 ms


# ============================================================================
# Requirement 9: HTTP Endpoint integration (/api/v1/incidents/{id}/investigate)
# ============================================================================

def test_investigate_api_endpoint_success_and_errors():
    """Verify the FastAPI HTTP endpoint for incident investigation."""
    incident_id, service, ev1_id, ev2_id = create_test_incident_with_evidence()

    valid_payload = {
        "incident_id": incident_id,
        "suspected_root_cause": "Downstream payment gateway latency",
        "supporting_evidence_ids": [ev1_id],
        "supporting_evidence": [
            {
                "evidence_id": ev1_id,
                "observed_value": 0.28,
                "reasoning": "Matches failure rate",
            }
        ],
        "alternative_hypotheses": [],
        "confidence": "HIGH",
        "confidence_justification": "Corroborated",
        "missing_evidence": [],
        "recommended_next_action": "Inspect downstream endpoint",
    }

    mock_provider = MockLLMProvider(valid_payload)

    # Patch investigate_incident to use mock provider
    with patch("app.main.investigate_incident") as mock_investigate:
        mock_investigate.return_value = InvestigationResult(
            status="success",
            incident_id=incident_id,
            investigation=StructuredInvestigationOutput.model_validate(valid_payload),
            validation=ValidationSummary(is_valid=True, status="VALID"),
            provider="mock-gemini",
            model="gemini-3.5-flash-lite",
            observed_evidence_count=2,
        )

        response = client.post(f"/api/v1/incidents/{incident_id}/investigate")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "success"
        assert data["incident_id"] == incident_id
        assert data["investigation"]["confidence"] == "HIGH"
        assert data["validation"]["is_valid"] is True

    # 404 for non-existent incident
    non_existent = f"inc-nonexistent-{uuid.uuid4().hex[:6]}"
    resp_404 = client.post(f"/api/v1/incidents/{non_existent}/investigate")
    assert resp_404.status_code == 404

    # 503 when provider auth fails
    with patch("app.main.investigate_incident", side_effect=ProviderAuthenticationError("No key")):
        resp_503 = client.post(f"/api/v1/incidents/{incident_id}/investigate")
        assert resp_503.status_code == 503
        assert "Authentication Failed" in resp_503.json()["detail"]

    # 429 when quota exceeded
    with patch("app.main.investigate_incident", side_effect=ProviderQuotaExceededError("Quota zero")):
        resp_429 = client.post(f"/api/v1/incidents/{incident_id}/investigate")
        assert resp_429.status_code == 429
        assert "Quota Exceeded" in resp_429.json()["detail"]

    # 504 on timeout
    with patch("app.main.investigate_incident", side_effect=ProviderTimeoutError("Timed out")):
        resp_504 = client.post(f"/api/v1/incidents/{incident_id}/investigate")
        assert resp_504.status_code == 504
        assert "Timed Out" in resp_504.json()["detail"]


def test_gemini_provider_retries_transient_429_and_records_tokens():
    """Verify GeminiProvider retries transient 429 rate-limit errors and captures usage metadata."""
    import json
    from google.genai import errors

    mock_client = MagicMock()
    provider = GeminiProvider(api_key="test-key", client=mock_client, max_retries=3, retry_initial_wait=0.01)

    ok_resp = MagicMock()
    ok_resp.text = json.dumps({
        "incident_id": "inc-retry-1",
        "suspected_root_cause": "Gateway 503",
        "supporting_evidence_ids": ["evi-1"],
        "supporting_evidence": [{"evidence_id": "evi-1", "observed_value": 5}],
        "alternative_hypotheses": [],
        "confidence": "HIGH",
        "confidence_justification": "Observed gateway 503s",
        "missing_evidence": [],
        "recommended_next_action": "Check upstream gateway status",
    })
    ok_resp.usage_metadata = MagicMock(prompt_token_count=100, candidates_token_count=40, total_token_count=140)

    mock_client.models.generate_content.side_effect = [
        errors.ClientError(code=429, response_json={"error": {"message": "Rate limit reached"}}),
        ok_resp,
    ]

    result = provider.generate_investigation("prompt", "sys", StructuredInvestigationOutput)
    assert result["incident_id"] == "inc-retry-1"
    assert mock_client.models.generate_content.call_count == 2
    assert provider.last_token_usage == {"prompt_token_count": 100, "candidates_token_count": 40, "total_token_count": 140}


def test_investigate_incident_uses_cache_for_unchanged_evidence():
    """Verify investigate_incident returns cached diagnosis when evidence fingerprint matches."""
    from app.investigation.service import compute_evidence_fingerprint

    evidence = [
        {"evidence_id": "evi-1", "evidence_type": "metric", "value": 8, "timestamp": "2026-12-17T00:00:00Z"},
    ]
    context = {
        "incident_id": "inc-cache-1",
        "service": "payments-service",
        "alert_name": "HighPaymentFailureRate",
        "severity": "critical",
        "title": "High failure rate",
        "description": "Test",
        "status": "OPEN",
        "occurrences": 1,
        "observed_evidence": evidence,
    }
    fp = compute_evidence_fingerprint(evidence, iterative=True, max_turns=4, strict=True)
    saved_row = {
        "completed_at": datetime.now(timezone.utc),
        "provider": "google-gemini",
        "model": "gemini-3.5-flash-lite",
        "summary": "Upstream gateway 503 outage",
        "confidence": "HIGH",
        "confidence_justification": "Cited metric evi-1",
        "evidence_ids": ["evi-1"],
        "alternative_hypotheses": [],
        "missing_evidence": [],
        "recommended_next_action": "Verify gateway recovery",
        "evidence_fingerprint": fp,
        "token_usage": {"total_token_count": 200},
    }

    with (
        patch("app.investigation.service.build_rca_investigation_context", return_value=context),
        patch("app.db.repository.get_latest_incident_investigation", return_value=saved_row),
        patch("app.investigation.agent.DiagnosticAgent") as mock_agent_cls,
    ):
        result = investigate_incident("inc-cache-1")

    assert result.cached is True
    assert result.investigation.suspected_root_cause == "Upstream gateway 503 outage"
    assert result.token_usage == {"total_token_count": 200}
    mock_agent_cls.assert_not_called()
