"""
FaultForge — Live Smoke Test for Iterative Diagnostic Agent (Phase 7, Feature 2)

This script performs an optional live integration check of the multi-turn DiagnosticAgent
against Google Gemini and restricted read-only diagnostic tools (Prometheus & Service Health).
It requires GEMINI_API_KEY to be set in your environment.

Usage:
  # PowerShell
  $env:GEMINI_API_KEY = "your-api-key"
  $env:GEMINI_MODEL = "gemini-2.5-flash-lite"
  python scripts/live_smoke_test_iterative_agent.py

  # Bash
  export GEMINI_API_KEY="your-api-key"
  export GEMINI_MODEL="gemini-2.5-flash-lite"
  python scripts/live_smoke_test_iterative_agent.py
"""

import os
import sys
from pathlib import Path

# Add incident-engine to sys.path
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
    print("=" * 70)
    print("FaultForge — Live Iterative Diagnostic Agent Smoke Test (Feature 2)")
    print("=" * 70)

    api_key = os.getenv("GEMINI_API_KEY")
    model_name = os.getenv("GEMINI_MODEL", "gemini-2.5-flash-lite")

    if not api_key:
        print("[SKIPPED] GEMINI_API_KEY is not set in the environment.")
        print()
        print("To run this live test:")
        print("  1. Obtain an API key from Google AI Studio (https://aistudio.google.com/)")
        print("  2. Set the environment variable:")
        print("     PowerShell: $env:GEMINI_API_KEY='your-api-key'")
        print("     Bash:       export GEMINI_API_KEY='your-api-key'")
        print("  3. Run: python scripts/live_smoke_test_iterative_agent.py")
        print("=" * 70)
        sys.exit(0)

    print(f"[*] API Key detected: {api_key[:6]}...{api_key[-4:]}")
    print(f"[*] Target Model:     {model_name}")

    try:
        from app.investigation import (
            GeminiProvider,
            DiagnosticAgent,
            DiagnosticToolRegistry,
            QueryPrometheusTool,
            CheckServiceHealthTool,
            CheckServiceAlertsTool,
            ProviderAuthenticationError,
            ProviderModelUnavailableError,
            ProviderRateLimitError,
            ProviderQuotaExceededError,
            ProviderTimeoutError,
        )

        provider = GeminiProvider(api_key=api_key, model_name=model_name)

        print("\n[Step 1] Verifying Gemini model availability...")
        try:
            available = provider.verify_model_availability()
            print(f"  [+] Model '{model_name}' is accessible: {available}")
        except ProviderModelUnavailableError as err:
            print(f"  [!] Configured model '{model_name}' is not accessible: {err}")
            sys.exit(1)

        print("\n[Step 2] Initializing restricted read-only diagnostic tools...")
        registry = DiagnosticToolRegistry()
        registry.register(QueryPrometheusTool())
        registry.register(CheckServiceHealthTool())
        registry.register(CheckServiceAlertsTool())
        print(f"  [+] Registered safe diagnostic tools: {registry.list_tools()}")

        print("\n[Step 3] Initializing DiagnosticAgent with multi-turn reasoning...")
        agent = DiagnosticAgent(
            provider=provider,
            tool_registry=registry,
            max_turns=3,
            persist_evidence=False,  # Keep smoke test isolated from production DB records
        )

        synthetic_context = {
            "incident_id": "inc-live-diag-001",
            "service": "payments-service",
            "alert_name": "HighPaymentFailureRate",
            "severity": "critical",
            "title": "Payment failures exceeded threshold",
            "description": "Payment failure rate elevated to 0.28 failures/sec",
            "status": "OPEN",
            "occurrences": 2,
            "detected_at": "2026-10-12T12:00:00Z",
            "last_seen_at": "2026-10-12T12:05:00Z",
            "observed_evidence": [
                {
                    "evidence_id": "evi-met-failrate-live",
                    "evidence_type": "metric",
                    "source": "prometheus",
                    "name": "payment_failure_rate",
                    "value": 0.28,
                    "metadata": {"service": "payments-service"},
                    "description": "Observed failure rate 0.28 failures/sec",
                }
            ],
            "evidence_count": 1,
        }

        print("\n[Step 4] Launching iterative investigation...")
        result = agent.investigate(
            incident_id=synthetic_context["incident_id"],
            strict=True,
            context=synthetic_context,
        )

        print(f"\n[+] Investigation Completed!")
        print(f"    Mode:                       {result.investigation_mode}")
        print(f"    Status:                     {result.status}")
        print(f"    Turns Executed:             {result.iterations_count}")
        print(f"    Diagnostic Tools Used:      {result.diagnostic_checks_performed}")
        print(f"    Total Accumulated Evidence: {result.observed_evidence_count}")

        print(f"\n[Step 5] Investigation Trace:")
        for step in result.investigation_trace:
            print(f"  - Turn {step.turn}: action={step.action}")
            print(f"    Thought: {step.thought[:120]}...")
            if step.tool_call:
                print(f"    Tool: {step.tool_call.tool_name}({step.tool_call.arguments})")
            if step.observation:
                print(f"    Obs Evidence ID: {step.observation.evidence_id} (value={step.observation.observed_value})")
            if step.revised_hypotheses:
                print(f"    Revised Hypotheses: {step.revised_hypotheses}")

        print(f"\n[Step 6] Final Root Cause Analysis:")
        inv = result.investigation
        print(f"    Suspected Root Cause:     {inv.suspected_root_cause}")
        print(f"    Confidence:               {inv.confidence.value} ({inv.confidence_justification})")
        print(f"    Supporting Evidence IDs:  {inv.supporting_evidence_ids}")
        print(f"    Recommended Next Action:  {inv.recommended_next_action}")

        print(f"\n[Step 7] Validation Summary:")
        print(f"    Is Valid:                 {result.validation.is_valid}")
        print(f"    Status:                   {result.validation.status}")
        print(f"    Validated Evidence Count: {result.validation.validated_evidence_count}")
        print(f"    Fabricated Count:         {result.validation.fabricated_evidence_count}")

        print("\n" + "=" * 70)
        print("ALL LIVE ITERATIVE DIAGNOSTIC TESTS COMPLETED SUCCESSFULLY!")
        print("=" * 70)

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
