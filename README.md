# FaultForge

FaultForge runs controlled service failures and checks whether the Incident Engine can detect, explain, and verify recovery from each one.

## Run the service smoke suite

On Windows with Docker Desktop, start the existing PostgreSQL and Redis containers. Each service and the Incident Engine must have its local `.venv` and `.env` set up with the development database on `127.0.0.1:15433`. The live run also uses the Incident Engine's configured Gemini credential.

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
