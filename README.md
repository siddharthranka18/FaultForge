<div align="center">

# FaultForge

**Controlled Fault Injection, Telemetry Capture & Evidence-Grounded AI Root-Cause Analysis**

[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Microservices-009688?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-4169E1?style=for-the-badge&logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![Redis 7](https://img.shields.io/badge/Redis-7-DC382D?style=for-the-badge&logo=redis&logoColor=white)](https://redis.io/)
[![Prometheus](https://img.shields.io/badge/Prometheus-Observability-E6522C?style=for-the-badge&logo=prometheus&logoColor=white)](https://prometheus.io/)
[![LangGraph](https://img.shields.io/badge/LangGraph-Agent_Workflow-1C3C3C?style=for-the-badge)](https://langchain-ai.github.io/langgraph/)
[![Google Gemini](https://img.shields.io/badge/Gemini-google--genai-4285F4?style=for-the-badge&logo=google&logoColor=white)](https://ai.google.dev/)

*Inject real failures across orders, payments, and async Redis notification workers. Capture Prometheus metrics, investigate with a bounded read-only AI agent, validate every citation against stored evidence, and review timelines in a postmortem dashboard.*

[Architecture](#architecture) • [Key Capabilities](#key-capabilities) • [Fault Scenarios](#7-fault-scenarios--benchmark-coverage) • [Quick Start](#quick-start) • [Dashboard & API](#dashboard--api-reference) • [Tests](#running-tests)

</div>

---

## Why FaultForge?

Most AI-for-SRE demos feed static logs into a single prompt and accept whatever root cause the model invents. **FaultForge** treats autonomous Root-Cause Analysis (RCA) like an engineering system that must be **bounded, verifiable, and benchmarked**:

1. **Real failure propagation:** Controlled outages (HTTP `503` payment gateways, PostgreSQL connection exhaustion, API deadline timeouts, HTTP `429` rate limits, worker crashes, and Redis backlogs) run against live FastAPI services, PostgreSQL, Redis, and Prometheus.
2. **Iterative, read-only diagnostics:** A LangGraph `StateGraph` agent inspects initial metrics, runs allowlisted Prometheus/health probes (`query_prometheus_metric`, `check_service_health`, `check_service_alerts`), and updates competing hypotheses across up to 4 turns—with **zero shell or mutation authority**.
3. **Deterministic anti-hallucination validation:** Every diagnosis is programmatically verified to reject fabricated `evidence_id`s, mismatched metric values, uncorroborated `HIGH`-confidence claims, and false execution statements before saving to the postmortem.
4. **Ground-truth isolation & grading:** Known fault definitions stay in an isolated `evaluation_scenarios` table and are structurally blocked from entering the agent's prompt context.

---

## Architecture

```mermaid
flowchart LR
    Runner[Smoke Suite / Traffic] -->|Injects controlled fault| Services[Orders · Payments · Notifications]
    Services -->|Persists state| PG[(PostgreSQL 16)]
    Services -->|Queues & claims jobs| Redis[(Redis 7)]
    Services -->|Exposes /metrics| Prom[Prometheus]
    Prom -->|Polls /api/v1/alerts & PromQL| Engine[Incident Engine]
    Engine -->|Incidents, alerts & evidence| PG
    Engine <-->|Bounded LangGraph loop + tools| Gemini[Gemini Agent]
    Engine -->|Timeline, diagnosis & checks| UI[Read-Only Dashboard]
    Runner -->|Grades RCA vs ground truth| Reports[Benchmark Reports]
    Reports --> UI
```

### How an Incident Flows End-to-End

1. **Fault & Metrics:** A fault is triggered in `orders-service`, `payments-service`, or `notification-worker`. Services expose Prometheus counters and gauges (including multiprocess metrics for the split notification API + worker).
2. **Detection & Correlation:** `PrometheusAlertPoller` polls Prometheus every `10s` (alongside push webhooks at `POST /api/v1/alerts`), deduplicates ongoing episodes across restarts, and atomically opens or correlates incidents in PostgreSQL (`pg_advisory_xact_lock`).
3. **Evidence Snapshot:** `EvidenceCollector` queries service-specific PromQL expressions and persists immutable `incident_evidence` records in PostgreSQL.
4. **Bounded Investigation:** `DiagnosticAgent` runs a LangGraph loop backed by `GeminiProvider` (with `tenacity` backoff and diagnosis caching) and `DiagnosticToolRegistry`, calling read-only checks (e.g., `/health/db` to distinguish DB outages from healthy scrapes) and validating citations via `validate_investigation_result()`.
5. **Recovery & Postmortem:** After the fault clears, the smoke runner verifies a healthy request succeeds and Prometheus resolves the alert; `GET /api/v1/incidents/{id}/postmortem` assembles the chronological timeline, peak impact metrics, checks, diagnosis, and recovery proof.

---

## Key Capabilities

- **Autonomous Iterative RCA (`incident-engine`):** LangGraph `StateGraph` (`investigate -> execute_tool -> finalize / force_finalize`) with structured JSON outputs (`google-genai`), `tenacity` retries on transient `429`/timeout/`5xx` errors, token usage capture, SHA-256 `evidence_fingerprint` diagnosis caching, and strict security guardrails (`SecurityViolationError` on shell/remediation keywords, PromQL token filtering, and endpoint allowlists).
- **Crash-Safe Notification Pipeline (`notification-worker`):** Uses Redis AOF (`appendonly yes`), a DB-first outbox (`POST /notifications` persists `PENDING` in PostgreSQL before Redis enqueue + periodic outbox sweeper), Redis `BLMOVE` into `:inflight`, exponential retry backoff via a `:delayed` ZSET + atomic Lua scripts, a `:dlq` for invalid/poison-pill jobs, a PostgreSQL session advisory lock (`pg_try_advisory_lock`), and `SHA-256(event_id)` `Idempotency-Key` headers—tested by killing the worker mid-flight before and after provider acceptance.
- **Restart-Resilient Incident Lifecycle & Pooling:** Persisted Prometheus `episode_id` tracking (with indexed `incident_alerts` queries and bounded LRU cache) prevents duplicate alert storms across restarts, `pg_advisory_xact_lock` prevents concurrent alert creation races, and `psycopg_pool.ConnectionPool` pools database connections across all services.
- **Built-in Benchmark & Smoke Harness:** Runs all 7 failure scenarios end-to-end in isolated PostgreSQL schemas (`ff_suite_*`) and a dedicated Redis queue/Prometheus container so your dev data stays untouched.

---

## Services & Infrastructure

| Component | Default Port | Role |
| :--- | :--- | :--- |
| **`orders-service`** | `8001` | Order creation API; simulates DB connection slot exhaustion (`503`) and processing deadline timeouts (`504`). |
| **`payments-service`** | `8002` | Payment lifecycle API calling `orders-service` and a payment gateway; exposes `/health/db` and `payment_database_up`. |
| **`notification-worker`** | `8003` (API) + Worker | Split FastAPI producer (`PENDING` outbox -> Redis, `202 Accepted`) and standalone background consumer with Redis heartbeat, backoff/DLQ & multiprocess `/metrics`. |
| **`incident-engine`** | `8004` | Alert poller/webhook receiver, evidence collector, LangGraph + Gemini RCA engine, postmortem API, and dashboard. |
| **PostgreSQL 16** | `15433` | Stores service tables (`orders`, `payments`, `notifications`) and incident/evidence/investigation/evaluation tables. |
| **Redis 7 (AOF)** | `6379` | Backs `notification_jobs`, `:inflight` crash-recovery list, `:delayed` backoff ZSET, `:dlq`, and worker heartbeats. |
| **Prometheus** | `9090` | Scrapes all services every `5s` and evaluates 9 alert rules in `observability/prometheus/alerts.yml`. |

---

## 7 Fault Scenarios & Benchmark Coverage

Tracked live smoke results in [evaluation/reports/service_smoke_suite_20261130.json](evaluation/reports/service_smoke_suite_20261130.json) record **7/7 correct diagnoses** and **7/7 verified recoveries**:

| Case (`--case`) | Service | Injected Fault | Prometheus Alert | Key Causal Signal |
| :--- | :--- | :--- | :--- | :--- |
| `gateway-503` | Payments | Payment gateway fixture returns HTTP `503` | `HighPaymentFailureRate` | `payment_gateway_503_responses_1m > 0` |
| `database-unreachable` | Payments | Broken DB connection while API stays up | `PaymentDatabaseUnreachable` | `payment_database_up == 0` & `/health/db` `503` |
| `database-connection-exhaustion` | Orders | Temporary DB role capped at `CONNECTION LIMIT 2` | `OrdersDatabaseConnectionsExhausted` | `orders_db_connection_rejections_1m > 0` |
| `processing-timeout` | Orders | `ORDER_PROCESSING_DELAY_SECONDS` > `1s` deadline | `OrderProcessingTimeouts` | `orders_processing_timeouts_1m > 0` |
| `provider-429` | Notifications | Provider fixture throttles with HTTP `429` | `ExcessiveNotificationRetries` | `notification_provider_429_responses_1m > 0` |
| `worker-unavailable` | Notifications | Consumer stopped while jobs stay queued | `NotificationWorkerUnavailable` | `notification_worker_heartbeat_up == 0` |
| `redis-backlog` | Notifications | `PROCESSING_DELAY_SECONDS` causes queue growth | `NotificationQueueBacklog` | `notification_processing_delay_seconds_1m > 0` |

---

## Quick Start

For the single-node Kubernetes lab, start with [Orders and PostgreSQL on k3d](infrastructure/k8s/README.md), then add [Payments and the local gateway](infrastructure/k8s/payments.md). The steps below run the full project with Compose infrastructure.

### Prerequisites

- **Git**, **Python 3.12**, and **Docker Desktop** (Linux containers)
- A **Google Gemini API key** for live AI RCA (optional — pass `--telemetry-only` to run without Gemini)

### 1. Clone & Start Infrastructure

Compose uses external Docker volumes. Create them once, start PostgreSQL, Redis, and Prometheus, and initialize the service databases:

```powershell
git clone https://github.com/siddharthranka18/FaultForge.git
Set-Location FaultForge

docker volume create faultforge-postgres-data
docker volume create faultforge-redis-data
docker compose up -d postgres redis prometheus
docker compose exec -T postgres pg_isready -U faultforge -d faultforge

foreach ($db in 'faultforge_payments', 'faultforge_notifications', 'faultforge_incidents') {
    $exists = docker compose exec -T postgres psql -U faultforge -d postgres -Atc "SELECT 1 FROM pg_database WHERE datname = '$db'"
    if ($LASTEXITCODE -ne 0) { throw "Could not check database $db" }
    if ($exists -ne '1') {
        docker compose exec -T postgres createdb -U faultforge $db
        if ($LASTEXITCODE -ne 0) { throw "Could not create database $db" }
    }
}
```

### 2. Set Up Service Virtual Environments & `.env`

```powershell
$python312 = 'py'
$python312Args = @('-3.12')
foreach ($service in 'services/orders-service', 'services/payments-service', 'services/notification-worker', 'incident-engine') {
    if (-not (Test-Path "$service/.venv/Scripts/python.exe")) {
        & $python312 @python312Args -m venv "$service/.venv"
        if ($LASTEXITCODE -ne 0) { throw "Could not create the environment for $service" }
    }
    & "$service/.venv/Scripts/python.exe" -m pip install -r "$service/requirements.txt"
    if ($LASTEXITCODE -ne 0) { throw "Dependency install failed for $service" }
    if (-not (Test-Path "$service/.env")) { Copy-Item "$service/.env.example" "$service/.env" }
}
```

> **Enable Live AI RCA:** Add `GEMINI_API_KEY=<your-key>` to `incident-engine/.env` (or export it in your shell).

### 3. Run the Isolated 7-Scenario Smoke Suite

The suite launches an isolated stack (ports `18001`–`18006`, `19090`, plus unused `15434` for DB-unreachable testing), creates a temporary PostgreSQL schema and Redis queue, injects each fault, grades RCA, and verifies recovery:

```powershell
New-Item -ItemType Directory -Path evaluation/reports/generated -Force | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
.\incident-engine\.venv\Scripts\python.exe scripts/run_service_smoke_suite.py `
  --report "evaluation/reports/generated/service_smoke_suite_$stamp.json"
```

Useful flags:
- `--list` — print all 7 scenario case names
- `--case gateway-503` — run one or more specific cases (repeatable)
- `--telemetry-only` — verify detection, evidence collection, and recovery without calling Gemini
- `--worker-crash-regression` — kill the notification worker mid-flight (before delivery and after provider acceptance) to verify zero lost/duplicated deliveries

---

## Dashboard & API Reference

### Launch the Read-Only Dashboard

```powershell
Set-Location incident-engine
.\.venv\Scripts\python.exe -m app.db.init_db
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8004
```

- **Incident Explorer:** [`http://localhost:8004/dashboard`](http://localhost:8004/dashboard) — Filter **All / Open / Resolved**, inspect peak **Impact** metrics, click evidence citations, review **Investigation checks**, and trace the chronological **Timeline**.
- **Benchmark Viewer:** [`http://localhost:8004/dashboard/benchmarks`](http://localhost:8004/dashboard/benchmarks) — Compare mock benchmarks, seeded live-model runs, and live service smoke runs from `evaluation/reports`.

<details>
<summary><strong>Inspecting an isolated smoke-suite run in the dashboard</strong></summary>

Because the smoke suite writes to an isolated PostgreSQL schema (`ff_suite_*`), point a read-only Incident Engine instance at that schema:

```powershell
$run = Get-Content tmp/gateway-demo.json -Raw | ConvertFrom-Json
$incidentId = $run.results[0].incident_id
$env:PGOPTIONS = "-c search_path=$($run.schema) -c default_transaction_read_only=on"
$env:ENABLE_PROMETHEUS_POLLING = 'false'
Set-Location incident-engine
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8005
# Open http://127.0.0.1:8005/dashboard?incident=$incidentId
```

</details>

### Key `incident-engine` Endpoints

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/health` | Verifies Incident Engine and PostgreSQL connectivity. |
| `POST` | `/api/v1/alerts` | Ingests Alertmanager-style payloads (`201` if new incident opened, `200` if correlated). |
| `GET` | `/api/v1/poller/status` | Reports background Prometheus poller state and cycle counters. |
| `GET` | `/api/v1/incidents` | Lists incidents (`state=OPEN\|RESOLVED`, `limit`, `offset`). |
| `GET` | `/api/v1/incidents/{id}` | Returns full incident timeline, evidence, impact, checks, and diagnosis. |
| `POST` | `/api/v1/incidents/{id}/evidence/collect` | Snapshots live Prometheus metrics into `incident_evidence`. |
| `POST` | `/api/v1/incidents/{id}/investigate` | Runs LangGraph + Gemini RCA (cached by evidence fingerprint; `strict`, `iterative`, `max_turns`, `force_refresh` query params). |
| `POST` | `/api/v1/incidents/{id}/resolve` | Marks an `OPEN` incident `RESOLVED`. |
| `GET` | `/api/v1/incidents/{id}/postmortem` | Returns resolved postmortem report (`404` unknown, `409` if still `OPEN`). |
| `GET` | `/api/v1/benchmarks` & `/{run_id}` | Lists and loads benchmark/smoke JSON reports. |

---

## Running Tests

**1. Notification Worker unit tests** (no Docker required; mocks Redis & PostgreSQL):

```powershell
.\services\notification-worker\.venv\Scripts\python.exe -m pytest services/notification-worker/tests -q
```

**2. Incident Engine full integration & unit suite** — with PostgreSQL and Prometheus running (`docker compose up -d postgres redis prometheus`), run against an ephemeral schema:

```powershell
Set-Location incident-engine
$testSchema = 'ff_test_' + [guid]::NewGuid().ToString('N').Substring(0, 10)
docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U faultforge -d faultforge_incidents -c "CREATE SCHEMA $testSchema"
if ($LASTEXITCODE -ne 0) { throw 'Could not create the test schema' }
$previousPgOptions = $env:PGOPTIONS
try {
    $env:PGOPTIONS = "-c search_path=$testSchema"
    .\.venv\Scripts\python.exe -m app.db.init_db
    if ($LASTEXITCODE -ne 0) { throw 'Could not initialize the test schema' }
    .\.venv\Scripts\python.exe -m pytest tests -q -rs
    if ($LASTEXITCODE -ne 0) { throw 'Incident Engine tests failed' }
} finally {
    $env:PGOPTIONS = $previousPgOptions
    docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U faultforge -d faultforge_incidents -c "DROP SCHEMA $testSchema CASCADE"
}
```

---

## Project Structure

```text
FaultForge/
├── compose.yaml                        # PostgreSQL 16, Redis 7, and Prometheus services
├── incident-engine/                    # Poller, EvidenceCollector, LangGraph RCA agent, Dashboard & Tests
│   └── app/
│       ├── detection/                  # PrometheusAlertPoller & alert normalization
│       ├── evidence/                   # PromQL snapshot collector
│       ├── incident/                   # Lifecycle manager, impact metrics & postmortem builder
│       ├── investigation/              # DiagnosticAgent (LangGraph), GeminiProvider, tools & validator
│       ├── evaluation/                 # Ground-truth scenarios, context isolation & RCA scorer
│       └── dashboard/                  # Read-only HTML/CSS/JS incident & benchmark UI
├── services/
│   ├── orders-service/                 # FastAPI orders API (:8001) + DB/timeout fault hooks
│   ├── payments-service/               # FastAPI payments API (:8002) + /health/db probe
│   └── notification-worker/            # Producer API (:8003) + Redis BLMOVE consumer & Lua retry loop
├── observability/prometheus/           # Scrape configs (prometheus.yml, smoke.yml) & 9 alert rules
├── scripts/                            # Isolated 7-scenario smoke runner & provider HTTP fixtures
├── evaluation/reports/                 # Tracked mock, live-model, and live-service benchmark reports
├── docs/                               # Architecture notes & walkthrough demo guide
└── INTERVIEW_DECISION_DOC.md           # Deep-dive engineering decisions, bottlenecks & trade-offs
```

---

## Further Reading

- **[Architecture & Data Flow](docs/architecture.md)** — Component breakdown and incident flow walkthrough.
- **[Interactive Demo Guide](docs/demo.md)** — Step-by-step walkthrough for a single `gateway-503` incident and the 7-scenario benchmark.
- **[Engineering Decision Doc](INTERVIEW_DECISION_DOC.md)** — Detailed trade-offs, crash-recovery internals, scale bottlenecks, and production improvements.
