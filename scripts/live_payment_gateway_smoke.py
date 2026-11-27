"""Exercise one local payment case against a running, isolated Incident Engine."""

import argparse
import json
from pathlib import Path
import sys
from time import monotonic, sleep

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "incident-engine"))

from app.db.database import get_connection
from app.db.repository import get_evidence_by_incident_id
from app.evaluation.evaluator import evaluate_rca_prediction
from app.evaluation.scenarios import PAYMENT_PROVIDER_FAILURE_SCENARIO


ORDERS = "http://127.0.0.1:8001"
PAYMENTS = "http://127.0.0.1:8002"
INCIDENTS = "http://127.0.0.1:8004"
PROMETHEUS = "http://127.0.0.1:9090"
GATEWAY = "http://127.0.0.1:18005"
ALERT = "HighPaymentFailureRate"
GATEWAY_EVIDENCE = "payment_gateway_503_responses_1m"


def request(client, method, url, **kwargs):
    return client.request(method, url, **kwargs).raise_for_status()


def payment_alert(client):
    alerts = request(client, "GET", f"{PROMETHEUS}/api/v1/alerts").json()["data"]["alerts"]
    return next((alert for alert in alerts if alert["labels"]["alertname"] == ALERT), None)


def incidents():
    with get_connection() as conn, conn.cursor() as cursor:
        cursor.execute("SELECT current_schema()")
        schema = cursor.fetchone()[0]
        if not schema or not schema.startswith("payment_gateway_smoke_"):
            raise RuntimeError("Run the client and Incident Engine against an isolated payment_gateway_smoke_ schema")
        cursor.execute("SELECT incident_id, status FROM incidents WHERE alert_name = %s", (ALERT,))
        return dict(cursor.fetchall())


def wait_for(check, seconds, description):
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        result = check()
        if result:
            return result
        sleep(2)
    raise RuntimeError(f"Timed out waiting for {description}")


def process_payment(client, order_id, simulate=False):
    payment = request(client, "POST", f"{PAYMENTS}/payments", json={"order_id": order_id, "amount": 10}).json()
    return request(
        client, "POST", f"{PAYMENTS}/payments/{payment['id']}/process", params={"simulate_failure": simulate}
    ).json()


def run(mode):
    provider_case = mode == "gateway-503"
    prior_incidents = incidents()
    with httpx.Client(timeout=8) as client:
        if payment_alert(client) or "OPEN" in prior_incidents.values():
            raise RuntimeError("Wait for the previous payment alert and incident to clear before starting")
        poller = request(client, "GET", f"{INCIDENTS}/api/v1/poller/status").json()
        if not poller["running"] or not poller["last_success_time"]:
            raise RuntimeError("Incident Engine poller must be running")
        order = request(client, "POST", f"{ORDERS}/orders", json={
            "customer_id": "gateway-smoke", "product_id": "test-payment", "quantity": 1, "total_amount": 10,
        }).json()
        failure_reason = (
            "Payment gateway returned HTTP 503" if provider_case else "Simulated payment processor failure"
        )
        request(client, "POST", f"{GATEWAY}/control/{'fail' if provider_case else 'recover'}")
        try:
            failed = []
            for _ in range(8):
                payment = process_payment(client, order["id"], simulate=not provider_case)
                if payment["status"] != "FAILED" or payment["failure_reason"] != failure_reason:
                    raise RuntimeError("The requested payment failure mode was not observed")
                failed.append(payment["id"])
                sleep(2)
        finally:
            request(client, "POST", f"{GATEWAY}/control/recover")
        print(f"{mode}: eight failures observed; the gateway fixture is healthy", flush=True)

        def new_open_incident():
            return next((key for key, status in incidents().items() if key not in prior_incidents and status == "OPEN"), None)

        incident_id = wait_for(new_open_incident, 50, "a fresh payment incident")
        alert = payment_alert(client)
        if not alert or alert["state"] != "firing":
            raise RuntimeError("Payment alert was not firing when the incident was inspected")
        snapshot = request(client, "POST", f"{INCIDENTS}/api/v1/incidents/{incident_id}/evidence/collect").json()
        if snapshot["status"] != "success":
            raise RuntimeError("Evidence collection failed")
        gateway_rows = [row for row in snapshot["evidence"] if row["name"] == GATEWAY_EVIDENCE]
        if not gateway_rows or any((row["value"] > 0) != provider_case for row in gateway_rows):
            raise RuntimeError("The captured gateway evidence did not match the requested failure mode")
        print(f"{mode}: {incident_id} captured gateway count {gateway_rows[0]['value']}", flush=True)

        recovery = process_payment(client, order["id"])
        if recovery["status"] != "SUCCESS":
            raise RuntimeError("Recovery payment failed")
        response = client.post(f"{INCIDENTS}/api/v1/incidents/{incident_id}/investigate", timeout=135)
        diagnosis = None
        if response.is_success:
            diagnosis = response.json()
        wait_for(lambda: not payment_alert(client) and incidents().get(incident_id) == "RESOLVED", 90, "alert clearance and incident resolution")
        report = {
            "case": mode,
            "incident_id": incident_id,
            "failed_payment_ids": failed,
            "recovery_payment_id": recovery["id"],
            "gateway_evidence": [{"evidence_id": row["evidence_id"], "value": row["value"]} for row in gateway_rows],
            "prometheus_alert_cleared": True,
            "incident_status": "RESOLVED",
            "investigation_http_status": response.status_code,
        }
        if diagnosis:
            score = evaluate_rca_prediction(
                diagnosis, PAYMENT_PROVIDER_FAILURE_SCENARIO, observed_evidence=get_evidence_by_incident_id(incident_id),
            )
            investigation = diagnosis["investigation"]
            report.update({
                "root_cause": investigation["suspected_root_cause"],
                "confidence": investigation["confidence"],
                "supporting_evidence_ids": investigation["supporting_evidence_ids"],
                "evaluator_correctness": score.correctness.value,
                "evaluator_passed": score.passed,
            })
        print(json.dumps(report, indent=2), flush=True)
        if not diagnosis:
            return False
        if provider_case:
            return score.passed and any(row["evidence_id"] in investigation["supporting_evidence_ids"] for row in gateway_rows)
        return (
            score.correctness.value == "INCONCLUSIVE"
            and investigation["suspected_root_cause"].strip().upper() == "INCONCLUSIVE"
            and investigation["confidence"] == "LOW"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=["generic", "gateway-503"])
    raise SystemExit(0 if run(parser.parse_args().case) else 1)
