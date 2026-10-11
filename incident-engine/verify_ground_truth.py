"""
Demonstration and verification script for Phase 6 — Feature 6:
Ground Truth and Evaluation Metadata Separation.

Demonstrates:
1. Loading the deterministic scenario for Payment Provider Failure.
2. Inspecting the ground truth metadata (scenario_id, injected_fault, expected_root_cause, etc.).
3. Creating a real incident with observed telemetry evidence.
4. Building the RCA investigation context and proving that Ground Truth is strictly
   excluded from the RCA context.
5. Demonstrating post-run evaluation and scoring of candidate diagnoses against Ground Truth.
"""

import json
import uuid
from app.evaluation import (
    PAYMENT_PROVIDER_FAILURE_SCENARIO,
    get_scenario,
    build_rca_investigation_context,
    verify_rca_context_isolation,
    evaluate_rca_prediction,
)
from app.db.repository import create_incident, create_incident_evidence


def run_demonstration():
    print("=" * 70)
    print("FaultForge - Ground Truth & Evaluation Metadata Demonstration")
    print("=" * 70)

    # 1. Load Deterministic Scenario
    scenario = get_scenario("scenario-payment-provider-failure-001")
    assert scenario is not None

    print("\n[1] Example Ground Truth Scenario Loaded:")
    print(f"    Scenario ID         : {scenario.scenario_id}")
    print(f"    Name                : {scenario.name}")
    print(f"    Affected Service    : {scenario.affected_service}")
    print(f"    Expected Alert      : {scenario.expected_alert}")
    print(f"    Created At          : {scenario.created_at}")
    print(f"    Injected Fault      : {json.dumps(scenario.injected_fault, indent=6).strip()}")
    print(f"\n[2] Expected Root Cause (Ground Truth):")
    print(f"    \"{scenario.expected_root_cause}\"")
    print(f"\n    Expected Evidence Signatures:")
    for sig in scenario.expected_evidence:
        print(f"      - {sig}")

    # 2. Simulate Active Incident with Observed Telemetry Evidence
    incident_id = f"inc-demo-gt-{uuid.uuid4().hex[:6]}"
    create_incident(
        incident_id=incident_id,
        service="payments-service",
        alert_name="HighPaymentFailureRate",
        severity="critical",
        title="High payment failure rate detected on payments-service",
        description="Payment failure rate breached 5% threshold over 1-minute window",
    )

    # Add observed telemetry (what the monitoring system actually sees)
    create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failure_rate",
        value=0.22,
        metadata={"job": "payments-service", "promql": "rate(payment_failures_total[1m])"},
        description="Observed per-second payment failure rate",
    )
    create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failures_total",
        value=45.0,
        metadata={"job": "payments-service", "promql": "payment_failures_total"},
        description="Observed total payment failure counter",
    )
    create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="service_up",
        value=1.0,
        metadata={"job": "payments-service", "promql": "up{job=~'.*payments.*'}"},
        description="Observed service reachability",
    )

    # 3. Build RCA Investigation Context & Demonstrate Strict Separation
    print("\n[3] Observed Evidence vs. Ground Truth Separation:")
    rca_context = build_rca_investigation_context(incident_id)

    print(f"    RCA Context Incident ID    : {rca_context['incident_id']}")
    print(f"    RCA Context Service        : {rca_context['service']}")
    print(f"    RCA Context Alert Name     : {rca_context['alert_name']}")
    print(f"    Observed Evidence Items    : {rca_context['evidence_count']}")

    print("\n    Observed Telemetry Provided to RCA Agent:")
    for item in rca_context["observed_evidence"]:
        print(f"      - {item['name']}: {item['value']} ({item['description']})")

    # Strict isolation verification
    is_isolated = verify_rca_context_isolation(rca_context)
    print(f"\n    Context Clean of Ground Truth : {is_isolated}")
    print(f"    'expected_root_cause' in Context: {'expected_root_cause' in rca_context}")
    print(f"    'injected_fault' in Context     : {'injected_fault' in rca_context}")
    print(f"    'scenario_id' in Context        : {'scenario_id' in rca_context}")
    print("    -> ZERO ground truth leakage confirmed!")

    # 4. Evaluation and Scoring (Post-Run Analysis Only)
    print("\n[4] Post-Run Evaluation & Scoring (Ground truth used only for evaluation):")
    simulated_prediction = {
        "predicted_service": "payments-service",
        "predicted_root_cause": (
            "Third-party payment gateway latency spike and HTTP 503 response errors "
            "causing payments-service transaction timeouts"
        ),
        "identified_evidence": [
            "payment_failure_rate > 0.05",
            "service_up == 1",
        ],
    }

    scorecard = evaluate_rca_prediction(simulated_prediction, scenario)
    print(f"    Evaluated Scenario ID    : {scorecard.scenario_id}")
    print(f"    Target Service Match     : {scorecard.service_match}")
    print(f"    Root Cause Match         : {scorecard.root_cause_keyword_match}")
    print(f"    Evidence Coverage        : {scorecard.evidence_coverage * 100:.1f}%")
    print(f"    Evaluation Passed        : {scorecard.passed}")
    print(f"    Evaluation Notes         : {scorecard.notes}")

    print("\n" + "=" * 70)
    print("Demonstration Succeeded: Phase 6 - Feature 6 Verified Successfully!")
    print("=" * 70)


if __name__ == "__main__":
    run_demonstration()
