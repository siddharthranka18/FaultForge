# Notification Worker

Asynchronous background worker for FaultForge. Consumes notification jobs from a Redis queue, persists state in PostgreSQL, and exposes a lightweight FastAPI health/API server.

## Architecture

```
Orders / Payments
      │
      │ async events (JSON → Redis list)
      ▼
 ┌───────────┐
 │   Redis   │  notification_jobs queue
 └─────┬─────┘
       │ BLMOVE → Redis in-flight list
       ▼
┌──────────────────────┐
│ Notification Worker  │  :8003
│   worker.py          │
│   ├─ health server   │──► GET /health
│   ├─ /health/db      │──► PostgreSQL check
│   ├─ /health/redis   │──► Redis check
│   └─ POST /notifications (enqueue only)
└──────────┬───────────┘
           │ INSERT / UPDATE
           ▼
  faultforge_notifications
  PostgreSQL DB
```

## Prerequisites

- Python 3.11+
- Docker (for PostgreSQL and Redis containers)
- `faultforge-postgres` container running (see root `compose.yaml`)
- Redis running (Docker recommended):
  ```powershell
  docker run -d --name faultforge-redis -p 6379:6379 redis:7-alpine
  ```

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | `postgresql://faultforge:faultforge_dev@127.0.0.1:15433/faultforge_notifications` | PostgreSQL connection string |
| `REDIS_HOST` | `127.0.0.1` | Redis host |
| `REDIS_PORT` | `6379` | Redis port |
| `REDIS_QUEUE` | `notification_jobs` | Redis list name |
| `WORKER_ID` | `notification-worker-1` | Identifier logged with each job |
| `POLL_TIMEOUT` | `5` | Blocking Redis claim timeout in seconds |
| `MAX_RETRIES` | `3` | Max provider attempts before FAILED |
| `SIMULATE_PROVIDER_FAILURE` | `false` | Set `true` to exercise retry logic |
| `PROCESSING_DELAY_SECONDS` | `0` | Add artificial delay per job (backlog testing) |

## Setup

### 1. Create virtual environment and install dependencies

```powershell
cd D:\FaultForge\services\notification-worker
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

### 2. Create the PostgreSQL database

```powershell
docker exec faultforge-postgres psql -U faultforge -c "CREATE DATABASE faultforge_notifications;"
```

### 3. Create the notifications table

```powershell
.venv\Scripts\python -m app.db.init_db
```

### 4. Start the API server (Terminal 1)

```powershell
uvicorn app.main:app --reload --port 8003
```

### 5. Start the worker (Terminal 2)

```powershell
.venv\Scripts\python -m app.worker
```

The worker will:
- Connect to Redis and atomically move incoming jobs into an in-flight list
- Process each job and update PostgreSQL
- Reconnect automatically if Redis is temporarily unavailable

The API server and worker are **independent processes**. Crashing the worker does not take down the health endpoints, and you can restart either without affecting the other.

## API Endpoints

### Health

```powershell
Invoke-RestMethod http://127.0.0.1:8003/health
# {"status":"ok","service":"notification-worker"}

Invoke-RestMethod http://127.0.0.1:8003/health/db
# {"status":"ok","service":"notification-worker","database":"connected"}

Invoke-RestMethod http://127.0.0.1:8003/health/redis
# {"status":"ok","service":"notification-worker","redis":"connected"}
```

Returns `503` if the dependency cannot be reached.

### Queue a notification job

```powershell
$body = @{
    event_id          = "evt-test-001"
    order_id          = 1
    recipient         = "customer@example.com"
    notification_type = "PAYMENT_SUCCESS"
    message           = "Payment successful for order #1"
} | ConvertTo-Json

Invoke-RestMethod `
  -Uri "http://127.0.0.1:8003/notifications" `
  -Method POST `
  -ContentType "application/json" `
  -Body $body
# {"status":"queued","event_id":"evt-test-001"}  (HTTP 202)
```

Valid `notification_type` values: `ORDER_CONFIRMED`, `PAYMENT_SUCCESS`, `PAYMENT_FAILED`

## Verify Processing

```powershell
docker exec faultforge-postgres psql -U faultforge -d faultforge_notifications `
  -c "SELECT id,event_id,order_id,status,retry_count FROM notifications;"
```

Expected after successful processing:
```
 id │  event_id   │ order_id │ status │ retry_count
────┼─────────────┼──────────┼────────┼─────────────
  1 │ evt-test-001 │        1 │ SENT   │           0
```

## Idempotency / Duplicate Handling

Submit `evt-test-001` twice. The worker will detect the `SENT` status on second delivery and silently ignore it. The database will contain exactly one row for that `event_id`.

The `event_id` column has a `UNIQUE` constraint — the DB is the primary guard.

## Failure Simulation

### Simulate provider failure

```powershell
# In .env, set:
SIMULATE_PROVIDER_FAILURE=true
MAX_RETRIES=3

# Restart worker, then queue a new event:
$body = @{
    event_id="evt-test-failure-001"; order_id=1
    recipient="customer@example.com"
    notification_type="PAYMENT_FAILED"
    message="Failure test"
} | ConvertTo-Json

Invoke-RestMethod -Uri http://127.0.0.1:8003/notifications -Method POST `
  -ContentType "application/json" -Body $body
```

Expected DB result:
```
 status │ retry_count
────────┼─────────────
 FAILED │           3
```

Restore: set `SIMULATE_PROVIDER_FAILURE=false` and restart.

### Simulate backlog (queue depth test)

```powershell
# In .env:
PROCESSING_DELAY_SECONDS=2

# Queue many events rapidly, then watch queue depth grow:
docker exec faultforge-redis redis-cli LLEN notification_jobs
```

## Running Tests

```powershell
cd D:\FaultForge\services\notification-worker
.venv\Scripts\pytest tests/ -v
```

Tests use mocks and do not require live Redis or PostgreSQL.

## Service Port Map

| Service | Port |
|---|---|
| Orders Service | 8001 |
| Payments Service | 8002 |
| Notification Worker | 8003 |

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `GET /health/redis` → 503 | Redis not running | Start Redis container |
| `GET /health/db` → 503 | DB not created / Postgres down | Run `CREATE DATABASE` + check container |
| Worker logs `Redis unavailable` | Redis unreachable | Check `REDIS_HOST`/`REDIS_PORT` |
| Job stuck in `PROCESSING` | Worker stopped before acknowledging the Redis claim | Restart the worker for that queue |
| `FAILED retry_count=3` | Provider failure exhausted retries | Check `SIMULATE_PROVIDER_FAILURE` |

### Local provider rate-limit test

From the repository root, start the loopback fixture with `python scripts/run_payment_gateway_fixture.py --port 18006 --endpoint /notifications --failure-status 429`. Set `NOTIFICATION_PROVIDER_URL=http://127.0.0.1:18006/notifications` for the worker. Use a dedicated `REDIS_QUEUE` and share a fresh `PROMETHEUS_MULTIPROC_DIR` between the worker and API. Leave notification failure simulation disabled so the worker actually calls the fixture.

POST to the fixture's `/control/fail` endpoint to start returning HTTP `429`. The worker sends retryable jobs back to Redis and marks exhausted jobs `FAILED` in PostgreSQL. Prometheus records the real responses in `notification_provider_responses_total{status_code="429"}`. POST to `/control/recover` and submit a fresh job to verify delivery. Previously exhausted jobs retain their `FAILED` status.

### Crash recovery and provider idempotency

The worker moves each job from `REDIS_QUEUE` to `REDIS_QUEUE:inflight` before delivery. A PostgreSQL advisory lock allows one active worker per queue. The next worker resumes the unfinished claim before taking a new one. It removes the claim after committing a terminal outcome, or atomically replaces it with a ready retry. Prometheus exposes `notification_inflight_depth` alongside the ready queue depth.

Stop workers from the old `BRPOP` version before starting the new worker. Existing ready jobs stay in the same Redis list.

Configured HTTP providers receive an `Idempotency-Key` derived from `event_id`. Use a unique event ID per delivery. A replay after provider acceptance can make another HTTP request, and duplicate prevention depends on the provider honoring the key. The local smoke fixture honors it.

Run the crash regression from the repository root with the Incident Engine environment:

```powershell
.\incident-engine\.venv\Scripts\python.exe scripts/run_service_smoke_suite.py --worker-crash-regression --report tmp/notification-inflight-smoke.json
```
