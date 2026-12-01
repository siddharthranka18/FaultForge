"""Run the seven FaultForge scenarios in an isolated local stack."""

import argparse
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
from time import monotonic, sleep
from uuid import uuid4

import httpx
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "incident-engine"))

from app.db.repository import create_incident_evidence
from app.evaluation.evaluator import evaluate_rca_prediction
from app.evaluation.scenarios import get_scenario

PORTS = {"orders": 18001, "payments": 18002, "notifications": 18003, "incidents": 18004}
FOLDERS = {
    "orders": "services/orders-service", "payments": "services/payments-service",
    "notifications": "services/notification-worker", "incidents": "incident-engine",
}
DATABASES = {
    "orders": "faultforge", "payments": "faultforge_payments",
    "notifications": "faultforge_notifications", "incidents": "faultforge_incidents",
}
CASES = (
    ("payments", "gateway-503", "scenario-payment-provider-failure-001", "payment_gateway_503_responses_1m"),
    ("payments", "database-unreachable", "scenario-payments-db-unreachable-004", "payment_database_up"),
    ("orders", "database-connection-exhaustion", "scenario-orders-db-pool-exhaustion-002", "orders_db_connection_rejections_1m"),
    ("orders", "processing-timeout", "scenario-orders-service-latency-005", "orders_processing_timeouts_1m"),
    ("notifications", "provider-429", "scenario-notification-rate-limit-003", "notification_provider_429_responses_1m"),
    ("notifications", "worker-unavailable", "scenario-notification-worker-crash-006", "notification_worker_heartbeat_up"),
    ("notifications", "redis-backlog", "scenario-redis-queue-backlog-007", "notification_processing_delay_seconds_1m"),
)
PROM = "http://127.0.0.1:19090"
FIXTURES = {"payments": 18005, "notifications": 18006}


def wait_for(check, description, timeout=75):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        try:
            result = check()
        except httpx.RequestError:
            result = None
        if result:
            return result
        sleep(1)
    raise RuntimeError(f"Timed out waiting for {description}")


class SmokeStack:
    def __init__(self):
        self.tag = f"ff_suite_{uuid4().hex[:10]}"
        (ROOT / "tmp").mkdir(exist_ok=True)
        self.logs = Path(tempfile.mkdtemp(prefix=f"{self.tag}_", dir=ROOT / "tmp"))
        self.metrics = self.logs / "notification_metrics"
        self.metrics.mkdir()
        self.http = httpx.Client(timeout=10, trust_env=False)
        self.processes = {}
        self.container = f"faultforge-smoke-{self.tag[-10:]}"
        self.container_started = False
        self.dsn = {}
        self.python = {}
        for service, folder in FOLDERS.items():
            root = ROOT / folder
            self.python[service] = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            if not self.python[service].is_file():
                raise RuntimeError(f"Missing .venv Python for {service}")
            database = dotenv_values(root / ".env").get("DATABASE_URL")
            if not database:
                raise RuntimeError(f"Missing local DATABASE_URL for {service}")
            options = conninfo_to_dict(database)
            if (options.get("host"), options.get("port"), options.get("dbname")) != ("127.0.0.1", "15433", DATABASES[service]):
                raise RuntimeError(f"Expected FaultForge's local Docker database configuration for {service}")
            self.dsn[service] = database
        self.order_role_created = False

    def url(self, service, path=""):
        return f"http://127.0.0.1:{PORTS[service]}{path}"

    def connect(self, service, **kwargs):
        return psycopg.connect(
            self.dsn[service], options=f"-c search_path={self.tag}", connect_timeout=5, **kwargs,
        )

    def database_ready(self, service):
        try:
            with self.connect(service) as conn:
                return conn.execute("SELECT 1").fetchone() == (1,)
        except psycopg.OperationalError:
            return False

    def child_env(self, service):
        env = os.environ.copy()
        env.update(DATABASE_URL=self.dsn[service], PGOPTIONS=f"-c search_path={self.tag}", PYTHONDONTWRITEBYTECODE="1")
        return env

    def runtime_env(self, service):
        env = self.child_env(service)
        if service == "orders":
            env.update(DATABASE_URL=self.limited_order_dsn, ORDER_PROCESSING_DELAY_SECONDS="0")
        if service == "payments":
            env.update(ORDERS_SERVICE_URL=self.url("orders"), PAYMENT_GATEWAY_URL=f"http://127.0.0.1:{FIXTURES[service]}/payments")
        if service == "notifications":
            env.update(
                REDIS_HOST="127.0.0.1", REDIS_PORT="6379", REDIS_QUEUE=self.tag,
                PROMETHEUS_MULTIPROC_DIR=str(self.metrics), POLL_TIMEOUT="1", MAX_RETRIES="3",
                PROCESSING_DELAY_SECONDS="0", NOTIFICATION_PROVIDER_URL=f"http://127.0.0.1:{FIXTURES[service]}/notifications",
            )
        if service == "incidents":
            env.update(
                PROMETHEUS_URL=PROM, ENABLE_PROMETHEUS_POLLING="true", PROMETHEUS_POLL_INTERVAL_SECONDS="2",
                ORDERS_SERVICE_URL=self.url("orders"), PAYMENTS_SERVICE_URL=self.url("payments"),
                NOTIFICATION_SERVICE_URL=self.url("notifications"), INCIDENT_ENGINE_URL=self.url("incidents"),
            )
        return env

    def launch(self, name, service, argv, env=None):
        self.stop(name)
        log = self.logs / f"{name}.log"
        with log.open("ab") as output:
            self.processes[name] = subprocess.Popen(
                [str(self.python[service]), *argv], cwd=ROOT / FOLDERS[service],
                env=env or self.runtime_env(service), stdout=output, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )

    def stop(self, name):
        process = self.processes.pop(name, None)
        if process is None or process.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, timeout=12)
        else:
            process.terminate()
        try:
            process.wait(timeout=6)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=6)

    def api(self, service, **overrides):
        env = self.runtime_env(service)
        env.update(overrides)
        self.launch(service, service, ["-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", str(PORTS[service])], env)

        def healthy():
            exit_code = self.processes[service].poll()
            if exit_code is not None:
                raise RuntimeError(f"{service} API exited with code {exit_code}; see {self.logs / f'{service}.log'}")
            return self.http.get(self.url(service, "/health"), timeout=3).is_success

        wait_for(healthy, f"{service} API ({self.logs})", timeout=90)

    def worker(self, delay=0, provider_timeout=5):
        env = self.runtime_env("notifications")
        env["PROCESSING_DELAY_SECONDS"] = str(delay)
        env["NOTIFICATION_PROVIDER_TIMEOUT_SECONDS"] = str(provider_timeout)
        self.launch("notification-worker", "notifications", ["-m", "app.worker"], env)

    def prepare(self):
        if os.name != "nt":
            raise RuntimeError("The isolated suite currently expects Docker Desktop on Windows")
        for port in (*PORTS.values(), *FIXTURES.values(), 19090, 15434):
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    raise RuntimeError(f"The suite needs local port {port} to be unused")
        for service in FOLDERS:
            wait_for(lambda: self.database_ready(service), f"{service} PostgreSQL database to accept connections", timeout=45)
        for service in FOLDERS:
            with self.connect(service) as conn:
                conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.tag)))
            folder = ROOT / FOLDERS[service]
            with (self.logs / f"init-{service}.log").open("wb") as output:
                subprocess.run([str(self.python[service]), "-m", "app.db.init_db"], cwd=folder,
                               env=self.child_env(service), stdout=output, stderr=subprocess.STDOUT, check=True, timeout=90)
        password = secrets.token_urlsafe(24)
        ident = sql.Identifier(self.tag)
        with self.connect("orders") as conn:
            conn.execute(sql.SQL("CREATE ROLE {} LOGIN CONNECTION LIMIT 2 PASSWORD {}").format(ident, sql.Literal(password)))
            conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(ident, ident))
            conn.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA {} TO {}").format(ident, ident))
            conn.execute(sql.SQL("GRANT USAGE ON ALL SEQUENCES IN SCHEMA {} TO {}").format(ident, ident))
        self.order_role_created = True
        self.limited_order_dsn = make_conninfo(self.dsn["orders"], user=self.tag, password=password)
        config = ROOT / "observability" / "prometheus"
        command = ["docker", "run", "--detach", "--rm", "--name", self.container, "-p", "127.0.0.1:19090:9090"]
        for source, target in (("smoke.yml", "prometheus.yml"), ("alerts.yml", "alerts.yml")):
            command += ["--mount", f"type=bind,src={config / source},dst=/etc/prometheus/{target},readonly"]
        subprocess.run([*command, "prom/prometheus:latest"], stdout=subprocess.DEVNULL, check=True, timeout=45)
        self.container_started = True
        for service, route, status in (("payments", "/payments", 503), ("notifications", "/notifications", 429)):
            self.launch(f"provider-{service}", "incidents", [str(ROOT / "scripts/run_payment_gateway_fixture.py"),
                        "--port", str(FIXTURES[service]), "--endpoint", route, "--failure-status", str(status)])
            wait_for(lambda: self.control(service, "recover").is_success, f"{service} fixture")
        for service in FOLDERS:
            self.api(service)
        self.worker()
        wait_for(lambda: self.metric('sum(up == 1)') == 3, "all isolated Prometheus scrape targets")
        wait_for(lambda: self.metric('notification_worker_heartbeat_up') == 1, "notification worker heartbeat")

    def cleanup(self):
        for name in reversed(tuple(self.processes)):
            self.stop(name)
        if self.container_started:
            subprocess.run(["docker", "stop", self.container], capture_output=True, timeout=20, check=True)
        if self.order_role_created:
            with self.connect("orders") as conn:
                role = sql.Identifier(self.tag)
                conn.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(role))
                conn.execute(sql.SQL("REVOKE ALL ON SCHEMA {} FROM {}").format(role, role))
                conn.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA {} FROM {}").format(role, role))
                conn.execute(sql.SQL("REVOKE ALL ON ALL SEQUENCES IN SCHEMA {} FROM {}").format(role, role))
                conn.execute(sql.SQL("DROP ROLE {}").format(role))
        self.http.close()

    def metric(self, query):
        response = self.http.get(f"{PROM}/api/v1/query", params={"query": query})
        if not response.is_success:
            return None
        rows = response.json()["data"]["result"]
        return float(rows[0]["value"][1]) if rows else None

    def control(self, service, action):
        return self.http.post(f"http://127.0.0.1:{FIXTURES[service]}/control/{action}")

    def order(self):
        return self.http.post(self.url("orders", "/orders"), json={
            "customer_id": self.tag, "product_id": "smoke", "quantity": 1, "total_amount": 10,
        })

    def payment(self, order_id):
        payment = self.http.post(self.url("payments", "/payments"), json={"order_id": order_id, "amount": 10}).raise_for_status().json()
        return self.http.post(self.url("payments", f"/payments/{payment['id']}/process")).raise_for_status().json()

    def queue(self, count):
        jobs = [f"{self.tag}-{uuid4().hex[:10]}" for _ in range(count)]
        for event_id in jobs:
            response = self.http.post(self.url("notifications", "/notifications"), json={
                "event_id": event_id, "order_id": 1, "recipient": "suite@example.invalid",
                "notification_type": "ORDER_CONFIRMED", "message": "Isolated FaultForge smoke test",
            })
            if response.status_code != 202:
                raise RuntimeError(f"Queue accepted no job for {event_id} (HTTP {response.status_code})")
        return jobs

    def jobs(self, ids, expected, timeout=125):
        def complete():
            with self.connect("notifications") as conn:
                rows = conn.execute("SELECT status,retry_count,failure_reason FROM notifications WHERE event_id=ANY(%s)", (ids,)).fetchall()
            return rows if len(rows) == len(ids) and all(row[0] == expected for row in rows) else None
        return wait_for(complete, f"{len(ids)} notifications to reach {expected}", timeout)

    def provider_delivery(self, event_id):
        return self.http.get(
            f"http://127.0.0.1:{FIXTURES['notifications']}/control/delivery", params={"event_id": event_id},
        ).raise_for_status().json()

    def worker_crash_regression(self):
        """Kill the real consumer before delivery and after provider acceptance."""
        print("notifications/inflight-crash: checking both crash boundaries", flush=True)
        results = []
        for after_acceptance in (False, True):
            self.worker(delay=0 if after_acceptance else 60, provider_timeout=45)
            if after_acceptance:
                self.control("notifications", "hold-next-delivery").raise_for_status()
            try:
                event_id = self.queue(1)[0]
                self.jobs([event_id], "PROCESSING", timeout=90)
                wait_for(lambda: self.metric("notification_inflight_depth") == 1, "the notification to be retained in flight")
                if after_acceptance:
                    wait_for(lambda: self.provider_delivery(event_id)["deliveries"] == 1, "provider acceptance before the crash")
                self.stop("notification-worker")
                before = self.provider_delivery(event_id)
                expected_before = int(after_acceptance)
                if before != {"requests": expected_before, "deliveries": expected_before}:
                    raise RuntimeError(f"Worker did not stop at the intended delivery boundary: {before}")
                self.jobs([event_id], "PROCESSING", timeout=5)
            finally:
                self.control("notifications", "release-delivery").raise_for_status()
                self.worker()
            sent = self.jobs([event_id], "SENT")
            wait_for(lambda: self.metric("notification_inflight_depth") == 0, "the recovered claim to be acknowledged")
            after = self.provider_delivery(event_id)
            if after != {"requests": expected_before + 1, "deliveries": 1} or sent[0][1] != 0:
                raise RuntimeError(f"Recovery did not preserve one delivery without a failure retry: {after}")
            boundary = "after-provider-acceptance" if after_acceptance else "after-dequeue"
            print(f"notifications/inflight-crash/{boundary}: PASS ({after['requests']} requests, 1 delivery)", flush=True)
            results.append({"boundary": boundary, "event_id": event_id, **after, "retry_count": sent[0][1], "passed": True})
        return results

    def alerts(self, service):
        body = self.http.get(f"{PROM}/api/v1/alerts").raise_for_status().json()
        return [alert for alert in body["data"]["alerts"] if alert["labels"].get("service") == service]

    def incidents(self, service):
        with self.connect("incidents") as conn:
            return conn.execute("SELECT incident_id,alert_name,status FROM incidents WHERE service=%s", (service,)).fetchall()

    @contextmanager
    def fault(self, case):
        with ExitStack() as resources:
            jobs = []
            if case == "gateway-503":
                self.control("payments", "fail").raise_for_status()
                resources.callback(lambda: self.control("payments", "recover").raise_for_status())
                order_id = self.order().raise_for_status().json()["id"]
                for _ in range(8):
                    payment = self.payment(order_id)
                    if payment["status"] != "FAILED" or payment["failure_reason"] != "Payment gateway returned HTTP 503":
                        raise RuntimeError("Payment did not observe the gateway's 503")
            elif case == "database-unreachable":
                resources.callback(self.api, "payments")
                self.api("payments", DATABASE_URL=make_conninfo(self.dsn["payments"], port=15434))
                health = self.http.get(self.url("payments", "/health/db"))
                if health.status_code != 503 or health.json()["detail"]["database"] != "unreachable":
                    raise RuntimeError("Payment API did not report an unreachable database")
            elif case == "database-connection-exhaustion":
                for _ in range(2):
                    resources.enter_context(psycopg.connect(self.limited_order_dsn, connect_timeout=4))
                self.expect_order_failures(503)
            elif case == "processing-timeout":
                resources.callback(self.api, "orders")
                self.api("orders", ORDER_PROCESSING_DELAY_SECONDS="2", ORDER_PROCESSING_TIMEOUT_SECONDS="1")
                wait_for(lambda: self.metric('orders_processing_timeouts_total{job="orders-service"}') == 0, "clean order timeout sample")
                self.expect_order_failures(504)
            elif case == "provider-429":
                self.control("notifications", "fail").raise_for_status()
                resources.callback(lambda: self.control("notifications", "recover").raise_for_status())
                jobs = self.queue(8)
            elif case == "worker-unavailable":
                wait_for(lambda: self.metric("notification_queue_depth") == 0, "the worker to be idle before stopping it")
                self.stop("notification-worker")
                resources.callback(self.worker)
                wait_for(lambda: self.metric("notification_worker_heartbeat_up") == 0, "the stopped worker heartbeat to expire")
                jobs = self.queue(3)
                wait_for(lambda: self.metric("notification_queue_depth") == len(jobs), "all outage jobs to be waiting in Redis")
            elif case == "redis-backlog":
                self.worker(delay=3)
                jobs = self.queue(20)
            yield jobs
            if case == "provider-429":
                states = self.jobs(jobs, "FAILED")
                if any(state[1:] != (3, "Notification provider returned HTTP 429") for state in states):
                    raise RuntimeError("An exhausted job had the wrong retry count or cause")

    def expect_order_failures(self, status):
        for _ in range(8):
            response = self.order()
            if response.status_code != status:
                raise RuntimeError(f"Expected Orders HTTP {status}, got {response.status_code}")
            sleep(0.4)

    def recover_case(self, service, case, jobs):
        if service == "orders":
            order = self.order().raise_for_status().json()
            return f"A fresh order ({order['id']}) was created successfully."
        if service == "payments":
            order_id = self.order().raise_for_status().json()["id"]
            payment = self.payment(order_id)
            if payment["status"] != "SUCCESS":
                raise RuntimeError("Recovery payment did not succeed")
            return f"A fresh payment ({payment['id']}) was recorded as SUCCESS."
        if case in ("worker-unavailable", "redis-backlog"):
            self.jobs(jobs, "SENT")
        if case == "redis-backlog":
            self.worker()
        fresh_jobs = self.queue(1)
        self.jobs(fresh_jobs, "SENT")
        if case == "provider-429":
            self.jobs(jobs, "FAILED", timeout=5)
        wait_for(lambda: self.metric('notification_queue_depth') == 0, "the isolated Redis queue to drain")
        return f"A fresh notification ({fresh_jobs[0]}) reached SENT and the ready queue drained."

    def run_case(self, service, case, scenario_id, metric, diagnose):
        scenario = get_scenario(scenario_id)
        prior = {row[0] for row in self.incidents(scenario.affected_service)}
        def case_idle():
            return not self.alerts(scenario.affected_service) and all(
                status == "RESOLVED" for _, _, status in self.incidents(scenario.affected_service)
            )
        wait_for(case_idle, f"{scenario.affected_service} to have no active incidents")
        stage = "fault"
        report = {"service": service, "case": case, "scenario_id": scenario_id, "scenario_name": scenario.name}
        print(f"{service}/{case}: injecting fault", flush=True)
        try:
            with self.fault(case) as jobs:
                stage = "detection"
                def detected():
                    active = self.alerts(scenario.affected_service)
                    if not any(a["labels"]["alertname"] == scenario.expected_alert and a["state"] == "firing" for a in active):
                        return None
                    return next((key for key, alert, status in self.incidents(scenario.affected_service)
                                 if key not in prior and alert == scenario.expected_alert and status == "OPEN"), None)
                key = wait_for(detected, f"{scenario.expected_alert} and a fresh incident", timeout=65)
                report.update(incident_id=key, alert=scenario.expected_alert)
                url = self.url("incidents", f"/api/v1/incidents/{key}")
                stage = "evidence"
                snapshot = self.http.post(f"{url}/evidence/collect", timeout=30).raise_for_status().json()
                matching = [row for row in snapshot["evidence"] if row["name"] == metric]
                expected_zero = case in ("database-unreachable", "worker-unavailable")
                if not any((row["value"] == 0 if expected_zero else row["value"] > 0) for row in matching):
                    raise RuntimeError(f"Snapshot lacks expected evidence for {metric}")
                values = {row["name"]: row["value"] for row in snapshot["evidence"]}
                if case == "redis-backlog" and (
                    values.get("notification_queue_depth", 0) < 5
                    or values.get("notification_worker_heartbeat_up") != 1
                    or values.get("notification_retry_rate") != 0
                ):
                    raise RuntimeError("Backlog evidence must show waiting jobs, an active worker and a flat retry rate")
                report["observed_metric"] = {"name": metric, "value": matching[0]["value"], "evidence_id": matching[0]["evidence_id"]}
                if diagnose and case == "database-unreachable":
                    stage = "investigation"
                    self.diagnose(url, scenario, report)
            stage = "recovery"
            service_check = self.recover_case(service, case, jobs)
            wait_for(case_idle, f"{scenario.expected_alert} to clear and incidents to resolve", timeout=95)
            with self.connect("incidents") as conn:
                recovery = create_incident_evidence(
                    incident_id=key, evidence_type="timeline", source="smoke_suite", name="service_recovery",
                    value={"alert_name": scenario.expected_alert, "alert_cleared": True, "service_check": service_check},
                    connection=conn,
                )
            report["recovery_verified"] = True
            if diagnose and "diagnosis" not in report:
                stage = "investigation"
                self.diagnose(url, scenario, report)
            stage = "postmortem"
            postmortem = self.http.get(f"{url}/postmortem", timeout=20).raise_for_status().json()
            if postmortem["recovery"]["evidence_id"] != recovery["evidence_id"]:
                raise RuntimeError("Postmortem did not cite the verified recovery check")
            if diagnose and report["evaluation"] == "CORRECT" and postmortem["diagnosis"]["status"] != "reported":
                raise RuntimeError("Postmortem did not include a citable investigation summary")
            report["postmortem"] = {
                "diagnosis_status": postmortem["diagnosis"]["status"], "recovery_evidence_id": recovery["evidence_id"],
            }
            report["passed"] = not diagnose or report["evaluation"] == "CORRECT"
            if not report["passed"]:
                report["failed_stage"] = "investigation"
        except (RuntimeError, httpx.HTTPError) as exc:
            report.update(passed=False, failed_stage=stage, error=str(exc))
        print(f"{service}/{case}: {'PASS' if report['passed'] else 'FAIL'} {report.get('evaluation', report.get('error', 'lifecycle'))}", flush=True)
        return report

    def diagnose(self, url, scenario, report):
        url_options = {"max_turns": 3}
        response = self.http.post(f"{url}/investigate", params=url_options, timeout=155)
        if response.status_code in (500, 502, 504):
            print(f"{report['case']}: investigation returned HTTP {response.status_code}; retrying once", flush=True)
            response = self.http.post(f"{url}/investigate", params=url_options, timeout=155)
        if not response.is_success:
            report.update(diagnosis=None, evaluation=f"HTTP {response.status_code}")
            return
        result = response.json()
        evidence = self.http.get(f"{url}/evidence", timeout=20).raise_for_status().json()["evidence"]
        score = evaluate_rca_prediction({"predicted_service": scenario.affected_service, **result}, scenario, observed_evidence=evidence)
        diagnosis = result["investigation"]
        report.update(
            diagnosis=diagnosis["suspected_root_cause"], confidence=diagnosis["confidence"],
            evidence_ids=diagnosis["supporting_evidence_ids"], evaluation=score.correctness.value,
            validation_passed=result["validation"]["is_valid"],
            tool_calls_count=score.diagnostic_efficiency.tool_calls_count if score.diagnostic_efficiency else None,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="List the cases without starting the stack")
    parser.add_argument("--case", action="append", choices=[case[1] for case in CASES], help="Run only the selected case(s)")
    parser.add_argument("--telemetry-only", action="store_true", help="Verify the lifecycle without calling Gemini")
    parser.add_argument("--worker-crash-regression", action="store_true", help="Also run both notification in-flight crash checks")
    parser.add_argument("--report", type=Path, help="Write a JSON results file")
    args = parser.parse_args()
    if args.list:
        for service, case, _, _ in CASES:
            print(f"{service}/{case}")
        return 0

    stack = SmokeStack()
    print(f"Isolated schema and Redis queue: {stack.tag}. Logs: {stack.logs}", flush=True)
    results = []
    crash_results = None
    try:
        stack.prepare()
        if args.worker_crash_regression:
            try:
                crash_results = stack.worker_crash_regression()
            except (RuntimeError, httpx.HTTPError) as exc:
                crash_results = [{"passed": False, "error": str(exc)}]
                print(f"notifications/inflight-crash: FAIL {exc}", flush=True)
        for case in CASES:
            if args.case and case[1] not in args.case:
                continue
            try:
                results.append(stack.run_case(*case, diagnose=not args.telemetry_only))
            except RuntimeError as exc:
                results.append({"service": case[0], "case": case[1], "passed": False, "error": str(exc)})
    finally:
        stack.cleanup()
    report = {
        "schema": stack.tag, "mode": "telemetry-only" if args.telemetry_only else "live",
        "timestamp": datetime.now(timezone.utc).isoformat(), "results": results,
    }
    if crash_results is not None:
        report["worker_crash_regression"] = crash_results
    if args.report:
        args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2), flush=True)
    return 0 if results and all(case["passed"] for case in results + (crash_results or [])) else 1


if __name__ == "__main__":
    raise SystemExit(main())
