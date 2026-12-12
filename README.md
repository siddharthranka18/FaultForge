# FaultForge

FaultForge runs controlled service failures and checks whether the Incident Engine can detect, explain, and verify recovery from each one.

## Run the service smoke suite

### Set up a fresh checkout

Start Docker Desktop and wait until `docker info` can reach the server. Use Python 3.12 and run the following from the repository root. Compose uses external volumes, so create them before starting the containers for the first time.

```powershell
docker volume create faultforge-postgres-data
docker volume create faultforge-redis-data
docker compose up -d postgres redis prometheus
docker compose exec -T postgres pg_isready -U faultforge -d faultforge
```

Once PostgreSQL is accepting connections, create the service databases if they are missing. The runner creates its own tables in isolated schemas inside these databases.

```powershell
foreach ($db in 'faultforge_payments', 'faultforge_notifications', 'faultforge_incidents') {
    $exists = docker compose exec -T postgres psql -U faultforge -d postgres -Atc "SELECT 1 FROM pg_database WHERE datname = '$db'"
    if ($LASTEXITCODE -ne 0) { throw "Could not check database $db" }
    if ($exists -ne '1') {
        docker compose exec -T postgres createdb -U faultforge $db
        if ($LASTEXITCODE -ne 0) { throw "Could not create database $db" }
    }
}
```

Create the four environments and local configurations. From an existing checkout, the loop preserves any `.env` file already present.

```powershell
foreach ($service in 'services/orders-service', 'services/payments-service', 'services/notification-worker', 'incident-engine') {
    if (-not (Test-Path "$service/.venv/Scripts/python.exe")) {
        py -3.12 -m venv "$service/.venv"
        if ($LASTEXITCODE -ne 0) { throw "Could not create the environment for $service" }
    }
    & "$service/.venv/Scripts/python.exe" -m pip install -r "$service/requirements.txt"
    if ($LASTEXITCODE -ne 0) { throw "Dependency install failed for $service" }
    if (-not (Test-Path "$service/.env")) { Copy-Item "$service/.env.example" "$service/.env" }
}
```

For live RCA, set `GEMINI_API_KEY` in the ignored `incident-engine/.env` or in your shell environment. With no credential, run with `--telemetry-only`.

### Run and read the results

From the repository root:

```powershell
.\incident-engine\.venv\Scripts\python.exe scripts/run_service_smoke_suite.py --report tmp/service-smoke-latest.json
```

The runner creates an isolated stack, uses its own Redis queue and PostgreSQL schemas, and runs one fault at a time. It evaluates RCA against the observed evidence and checks that the next healthy request succeeds, Prometheus clears the alert, and the poller resolves all incidents for that service. The runner stops its processes and Prometheus container, revokes the temporary orders login, and retains the test records in isolated schemas.

| Service | Live smoke cases |
| --- | --- |
| Payments | Gateway HTTP 503, database unreachable |
| Orders | PostgreSQL connection slots exhausted, orders API processing deadline exceeded |
| Notifications | Provider HTTP 429, worker unavailable, Redis queue backlog |

Use `--list` to show the case names, repeat `--case <name>` to select a subset, or use `--telemetry-only` to verify the lifecycle without Gemini. The suite needs ports `18001`–`18006` and `19090` free, plus an unused port `15434` for the isolated database-unreachable test. The default APIs on ports `8001`–`8004` can keep running.

In the JSON report, `observed_metric` links the fault to a stored evidence record, `recovery_verified` confirms that the healthy request and alert resolution passed, and `evaluation` shows the RCA outcome in live mode. A nonzero exit means at least one requested case failed. Use `failed_stage` and the printed log directory to locate the failure.

The worker-unavailable case verifies jobs that stay queued while the worker is offline. Add `--worker-crash-regression` to also kill the worker with an in-flight job, once before delivery and once after the local provider accepts it. The provider-acceptance case expects two HTTP requests with the same idempotency key and one delivery.

## Read an incident postmortem

For an existing Incident Engine database, run the additive schema update from `incident-engine` with `.\.venv\Scripts\python.exe -m app.db.init_db`. Once an incident is resolved, request its postmortem from the running Incident Engine:

```powershell
Invoke-RestMethod 'http://localhost:8004/api/v1/incidents/<incident-id>/postmortem'
```

The response includes a chronological timeline, stored evidence, the latest validated investigation with its confidence and citations, and any recorded recovery checks. Older incidents can return `not_recorded` for diagnosis or recovery. Recovery is `verified` when the smoke suite has recorded a successful service check and confirmed the corresponding Prometheus alert cleared. The endpoint reads existing data without calling Gemini. It returns `404` for an unknown incident and `409` for an unresolved incident.

To check the full payment gateway HTTP 503 flow from the repository root:

```powershell
.\incident-engine\.venv\Scripts\python.exe scripts/run_service_smoke_suite.py --case gateway-503 --report tmp/gateway-postmortem-smoke.json
```

## Browse incidents in the dashboard

From `incident-engine`, initialize the database as above and start the Incident Engine:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8004
```

Open `http://localhost:8004/dashboard`. Select **All**, **Open**, or **Resolved**, then choose an incident. Diagnosis and recovery citations jump to the corresponding stored evidence. **Refresh** reloads the latest saved data. The dashboard uses the database configured for the running Incident Engine. Smoke-suite incidents live in separate schemas, so use the schema named in the smoke report to browse one of those runs.

**Investigation checks** shows the tool observations attached to the latest validated investigation. Each check shows its outcome, including failed probes and queries with no matching samples. Evidence links open the saved observations. Earlier investigations can have a saved diagnosis with no check history. Run a new live smoke case to record checks for a fresh incident.

**Impact** shows the time from incident detection to resolution and the highest saved samples for relevant payment, order, and notification metrics. Each value links to the original evidence. One-minute rates and estimates describe the minute before the sample. The dashboard shows **Not measured** for missing metrics and for the incident-wide total of affected requests or jobs.

## Browse benchmark results

Open **Benchmarks** in the dashboard or go to `http://localhost:8004/dashboard/benchmarks`. Pick a saved run to see its diagnosis scores, run failures, and per-scenario confidence, evidence validation, and tool calls. The page reads `benchmark_report_*.json` and live `service_smoke_suite_*.json` reports from `evaluation/reports` and its `generated` subdirectory. Mock benchmarks, live-model benchmarks using seeded telemetry, and live service runs are labeled by source.

From the repository root, save a fresh live service run for the page:

```powershell
New-Item -ItemType Directory -Path evaluation/reports/generated -Force | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
.\incident-engine\.venv\Scripts\python.exe scripts/run_service_smoke_suite.py --report "evaluation/reports/generated/service_smoke_suite_$stamp.json"
```

Use **Refresh** after the run finishes. Older smoke reports can show diagnosis grades with evidence validation or tool counts marked **Not recorded**.
