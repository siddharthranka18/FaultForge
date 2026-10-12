"""
FaultForge — Live Smoke Test for Google Gemini Provider (Phase 7, Feature 1)

This script performs an optional live integration check against the real Google Gemini API.
It requires GEMINI_API_KEY to be set in your environment.
It NEVER runs automatically as part of the automated test suite to prevent API quota consumption.

Usage:
  # PowerShell
  $env:GEMINI_API_KEY = "your-api-key"
  $env:GEMINI_MODEL = "gemini-2.5-flash-lite"  # or another available model
  python scripts/live_smoke_test_gemini.py

  # Bash
  export GEMINI_API_KEY="your-api-key"
  export GEMINI_MODEL="gemini-2.5-flash-lite"
  python scripts/live_smoke_test_gemini.py
"""

import os
import sys
from pathlib import Path

# Add incident-engine to sys.path so app modules can be loaded
incident_engine_dir = Path(__file__).resolve().parent.parent / "incident-engine"
sys.path.insert(0, str(incident_engine_dir))

from dotenv import load_dotenv
repo_root = Path(__file__).resolve().parent.parent
load_dotenv(incident_engine_dir / ".env")
load_dotenv(repo_root / ".env")
load_dotenv()
# Fallback to .env.example if key was placed there
if not os.getenv("GEMINI_API_KEY"):
    load_dotenv(repo_root / ".env.example")
if not os.getenv("GEMINI_API_KEY"):
    load_dotenv(incident_engine_dir / ".env.example")


def main():
    print("=" * 60)
    print("FaultForge — Optional Live Gemini Smoke Test")
    print("=" * 60)

    api_key = os.getenv("GEMINI_API_KEY")
    model_name = os.getenv("GEMINI_MODEL", "gemini-2.5-flash-lite")

    if not api_key:
        print("[SKIPPED] GEMINI_API_KEY is not set in the environment.")
        print()
        print("To run this live test:")
        print("  1. Obtain an API key from Google AI Studio (https://aistudio.google.com/)")
        print("  2. Set the environment variable:")
        print("     PowerShell: $env:GEMINI_API_KEY='your-api-key'")
        print("     CMD:        set GEMINI_API_KEY=your-api-key")
        print("     Bash:       export GEMINI_API_KEY='your-api-key'")
        print("  3. Run: python scripts/live_smoke_test_gemini.py")
        print("=" * 60)
        sys.exit(0)

    print(f"[*] API Key detected: {api_key[:6]}...{api_key[-4:]}")
    print(f"[*] Target Model:     {model_name}")

    try:
        from app.investigation import (
            GeminiProvider,
            StructuredInvestigationOutput,
            SYSTEM_INSTRUCTION,
            build_investigation_prompt,
            validate_investigation_result,
            ProviderAuthenticationError,
            ProviderModelUnavailableError,
            ProviderRateLimitError,
            ProviderQuotaExceededError,
            ProviderTimeoutError,
        )

        provider = GeminiProvider(api_key=api_key, model_name=model_name)

        print("\n[Step 1] Verifying model availability...")
        try:
            available = provider.verify_model_availability()
            print(f"  [+] Model '{model_name}' is accessible: {available}")
        except ProviderModelUnavailableError as err:
            print(f"  [!] Configured model '{model_name}' is not accessible: {err}")
            print("      Tip: try setting GEMINI_MODEL to an accessible model (e.g. gemini-2.5-flash-lite or gemini-3.5-flash-lite)")
            sys.exit(1)
        except ProviderTimeoutError as err:
            print(f"  [!] Model metadata lookup timed out: {err}")
            print("      Proceeding to direct generation test to verify access...")

        print("\n[Step 2] Sending single minimal investigation query...")
        synthetic_context = {
            "incident_id": "inc-live-smoke-001",
            "service": "payments-service",
            "alert_name": "HighPaymentFailureRate",
            "severity": "critical",
            "title": "High payment failure rate detected",
            "description": "Payment failures exceeded threshold of 0.05 failures/sec",
            "status": "OPEN",
            "occurrences": 3,
            "detected_at": "2026-10-11T12:00:00Z",
            "last_seen_at": "2026-10-11T12:05:00Z",
            "observed_evidence": [
                {
                    "evidence_id": "evi-met-failrate-live",
                    "evidence_type": "metric",
                    "source": "prometheus",
                    "name": "payment_failure_rate",
                    "value": 0.28,
                    "metadata": {"route": "/api/v1/payments", "status": "502"},
                    "description": "Payment failure rate spike to 0.28 failures/sec",
                },
                {
                    "evidence_id": "evi-met-lat-live",
                    "evidence_type": "metric",
                    "source": "prometheus",
                    "name": "payment_latency_p99",
                    "value": 2.45,
                    "metadata": {"service": "payments-service"},
                    "description": "P99 latency elevated to 2.45s",
                },
            ],
            "evidence_count": 2,
        }

        prompt = build_investigation_prompt(synthetic_context)
        raw_output = provider.generate_investigation(
            prompt=prompt,
            system_instruction=SYSTEM_INSTRUCTION,
            response_schema=StructuredInvestigationOutput,
        )

        print("  [+] Received structured response from Gemini!")

        parsed = StructuredInvestigationOutput.model_validate(raw_output)
        print(f"      Suspected Root Cause: {parsed.suspected_root_cause}")
        print(f"      Confidence:           {parsed.confidence.value} ({parsed.confidence_justification})")
        print(f"      Supporting IDs:       {parsed.supporting_evidence_ids}")
        print(f"      Next Action:          {parsed.recommended_next_action}")

        print("\n[Step 3] Validating model grounding against supplied evidence...")
        validation = validate_investigation_result(
            output=parsed,
            supplied_evidence=synthetic_context["observed_evidence"],
            expected_incident_id=synthetic_context["incident_id"],
            strict=True,
        )
        print(f"  [+] Validation status: {validation.status}")
        print(f"      Validated Evidence: {validation.validated_evidence_count}")
        print(f"      Fabricated Evidence: {validation.fabricated_evidence_count}")
        print(f"      Validation Flags: {validation.flags}")

        print("\n" + "=" * 60)
        print("ALL LIVE SMOKE TESTS COMPLETED SUCCESSFULLY!")
        print("=" * 60)

    except ProviderAuthenticationError as err:
        print(f"\n[FAILED] Authentication error: {err}")
        sys.exit(1)
    except (ProviderRateLimitError, ProviderQuotaExceededError) as err:
        print(f"\n[FAILED] Rate limit or quota error: {err}")
        sys.exit(1)
    except ProviderTimeoutError as err:
        print(f"\n[FAILED] Timeout error: {err}")
        sys.exit(1)
    except Exception as exc:
        print(f"\n[FAILED] Unexpected test error: {exc}")
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
