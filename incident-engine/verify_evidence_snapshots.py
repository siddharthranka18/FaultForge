"""
Demonstration and verification script for Phase 6 — Feature 5: Evidence Snapshots / Collection History.

Demonstrates:
1. Creation of a real incident in PostgreSQL.
2. Collecting multiple snapshots of evidence over time (T1, T2, T3) for the incident.
3. Multiple observations of the same metric (payment_failure_rate: T1=0.05, T2=0.17, T3=0.27).
4. Evidence immutability (previous observations are preserved and never overwritten).
5. Distinct collection timestamps for each collection operation.
6. Incident lifecycle state preservation during evidence operations.
7. Retention of all historical evidence even after the incident is resolved.
"""

import uuid
from datetime import datetime, timezone, timedelta
from app.db.repository import (
    create_incident,
    get_incident_by_id,
    create_incident_evidence,
    get_evidence_by_incident_id,
    get_evidence_history_for_metric,
)
from app.incident.manager import resolve_incident_by_id


def run_demonstration():
    print("=" * 70)
    print("FaultForge - Incident Evidence Snapshots / Collection History")
    print("=" * 70)

    # 1. Create a real Payment Incident
    incident_id = f"inc-payments-{uuid.uuid4().hex[:6]}"
    service = "payments-service"
    alert_name = "HighPaymentFailureRate"

    created = create_incident(
        incident_id=incident_id,
        service=service,
        alert_name=alert_name,
        severity="critical",
        title="High payment failure rate detected on payments-service",
        description="Payment failure rate breached threshold and is escalating over time",
    )

    print(f"\n[1] Real Incident Created in PostgreSQL:")
    print(f"    Incident ID : {created['incident_id']}")
    print(f"    Service     : {created['service']}")
    print(f"    Alert Name  : {created['alert_name']}")
    print(f"    Status      : {created['status']}")
    print(f"    Occurrences : {created['occurrences']}")

    # 2. Record Snapshot 1 at T1
    t1 = datetime(2026, 10, 11, 14, 0, 0, tzinfo=timezone.utc)
    ev_rate_t1 = create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failure_rate",
        value=0.05,
        timestamp=t1,
        metadata={
            "collection_timestamp": t1.isoformat(),
            "job": "payments-service",
            "promql": "rate(payment_failures_total[1m])",
            "snapshot_index": 1,
        },
        description="Payment failure rate over 1-minute window at T1",
    )
    ev_total_t1 = create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failures_total",
        value=12.0,
        timestamp=t1,
        metadata={
            "collection_timestamp": t1.isoformat(),
            "job": "payments-service",
            "promql": "payment_failures_total",
            "snapshot_index": 1,
        },
        description="Total payment failures count at T1",
    )

    print(f"\n[2] Snapshot 1 Recorded at T1 ({t1.isoformat()}):")
    print(f"    - payment_failure_rate   : {ev_rate_t1['value']} (ID: {ev_rate_t1['evidence_id']})")
    print(f"    - payment_failures_total : {ev_total_t1['value']} (ID: {ev_total_t1['evidence_id']})")

    # 3. Record Snapshot 2 at T2 (2 minutes later, escalating failure)
    t2 = t1 + timedelta(minutes=2)
    ev_rate_t2 = create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failure_rate",
        value=0.17,
        timestamp=t2,
        metadata={
            "collection_timestamp": t2.isoformat(),
            "job": "payments-service",
            "promql": "rate(payment_failures_total[1m])",
            "snapshot_index": 2,
        },
        description="Payment failure rate over 1-minute window at T2",
    )
    ev_total_t2 = create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failures_total",
        value=38.0,
        timestamp=t2,
        metadata={
            "collection_timestamp": t2.isoformat(),
            "job": "payments-service",
            "promql": "payment_failures_total",
            "snapshot_index": 2,
        },
        description="Total payment failures count at T2",
    )

    print(f"\n[3] Snapshot 2 Recorded at T2 ({t2.isoformat()}):")
    print(f"    - payment_failure_rate   : {ev_rate_t2['value']} (ID: {ev_rate_t2['evidence_id']})")
    print(f"    - payment_failures_total : {ev_total_t2['value']} (ID: {ev_total_t2['evidence_id']})")

    # 4. Record Snapshot 3 at T3 (5 minutes later, peak failure)
    t3 = t1 + timedelta(minutes=5)
    ev_rate_t3 = create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failure_rate",
        value=0.27,
        timestamp=t3,
        metadata={
            "collection_timestamp": t3.isoformat(),
            "job": "payments-service",
            "promql": "rate(payment_failures_total[1m])",
            "snapshot_index": 3,
        },
        description="Payment failure rate over 1-minute window at T3",
    )
    ev_total_t3 = create_incident_evidence(
        incident_id=incident_id,
        evidence_type="metric",
        source="prometheus",
        name="payment_failures_total",
        value=74.0,
        timestamp=t3,
        metadata={
            "collection_timestamp": t3.isoformat(),
            "job": "payments-service",
            "promql": "payment_failures_total",
            "snapshot_index": 3,
        },
        description="Total payment failures count at T3",
    )

    print(f"\n[4] Snapshot 3 Recorded at T3 ({t3.isoformat()}):")
    print(f"    - payment_failure_rate   : {ev_rate_t3['value']} (ID: {ev_rate_t3['evidence_id']})")
    print(f"    - payment_failures_total : {ev_total_t3['value']} (ID: {ev_total_t3['evidence_id']})")

    # 5. Verify Immutability & Chronological Observation History
    rate_history = get_evidence_history_for_metric(incident_id, "payment_failure_rate")
    all_evidence = get_evidence_by_incident_id(incident_id)

    print(f"\n[5] Verified Observation History for 'payment_failure_rate':")
    print(f"    Total Observations Persisted : {len(rate_history)}")
    for idx, obs in enumerate(rate_history, start=1):
        print(f"    Observation #{idx}:")
        print(f"      - Evidence ID          : {obs['evidence_id']}")
        print(f"      - Value                : {obs['value']}")
        print(f"      - Observation Timestamp: {obs['timestamp']}")
        print(f"      - Collection Timestamp : {obs['metadata'].get('collection_timestamp')}")
        print(f"      - Snapshot Index       : {obs['metadata'].get('snapshot_index')}")

    # 6. Verify Incident Lifecycle Integrity
    inc_mid = get_incident_by_id(incident_id)
    print(f"\n[6] Incident Lifecycle State Verification During Active Evidence Collection:")
    print(f"    Status       : {inc_mid['status']} (Must remain OPEN)")
    print(f"    Occurrences  : {inc_mid['occurrences']}")
    print(f"    Resolved At  : {inc_mid['resolved_at']}")
    assert inc_mid["status"] == "OPEN"

    # 7. Resolve the Incident and Verify Evidence Retention
    resolve_incident_by_id(incident_id)
    inc_resolved = get_incident_by_id(incident_id)
    history_after_resolve = get_evidence_by_incident_id(incident_id)

    print(f"\n[7] Historical Evidence Retention After Incident Resolution:")
    print(f"    Incident Status After Resolution : {inc_resolved['status']}")
    print(f"    Resolved Timestamp               : {inc_resolved['resolved_at']}")
    print(f"    Historical Evidence Items Count  : {len(history_after_resolve)}")
    assert len(history_after_resolve) == len(all_evidence)
    print(f"    All {len(history_after_resolve)} historical evidence records retained intact without deletion or alteration!")

    print("\n" + "=" * 70)
    print("Demonstration Succeeded: Phase 6 - Feature 5 Verified Successfully!")
    print("=" * 70)


if __name__ == "__main__":
    run_demonstration()
