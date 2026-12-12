# FaultForge architecture

FaultForge runs controlled service failures in a local environment. A smoke run checks the full path from a failed request to a stored postmortem and grades the diagnosis against the known injected fault.

```mermaid
flowchart LR
    Runner[Smoke suite] -->|Injects a controlled fault| Services[Payments, orders, and notifications]
    Services -->|Exposes metrics| Prometheus
    Prometheus -->|Alerts and metric samples| Engine[Incident Engine]
    Engine -->|Stores incidents and evidence| DB[(PostgreSQL)]
    Engine -->|Evidence and read-only diagnostic tools| Gemini
    Gemini -->|Diagnosis with citations| Engine
    Runner -->|Verifies a healthy request and alert clearance| Engine
    Runner -->|Grades the diagnosis| Reports[Saved run reports]
    DB -->|Timeline, diagnosis, and recovery evidence| Dashboard[Read-only dashboard]
    Reports -->|Results by scenario| Dashboard
```

## How one incident flows through the system

1. The smoke suite injects a controlled failure through a local fixture. In the gateway case, the fixture returns HTTP `503` to the payments service.
2. Prometheus scrapes the service metrics and raises an alert. The Incident Engine polls Prometheus and opens the incident. The smoke suite requests an evidence snapshot while the fault is active and the engine saves the observations in PostgreSQL.
3. The runner restores the fixture, submits a healthy request, waits for the alert to clear and the incident to resolve, then saves the recovery evidence.
4. The investigation uses the saved evidence. Gemini can request allowlisted Prometheus queries, service health checks, and alert checks. FaultForge validates the citations and saves the diagnosis and check outcomes. The payments database outage is investigated before recovery so the health probe can observe the failing database connection.
5. The evaluator compares the diagnosis with the known fault and checks for causal evidence. The expected cause stays out of the investigation context. The resulting report feeds the **Benchmarks** page.

## Runtime components

| Component | Role |
| --- | --- |
| Orders API | Creates orders and exposes failure, timeout, and database rejection metrics. |
| Payments API | Calls a payment provider fixture, stores payment results, and exposes processing and gateway metrics. |
| Notifications API and worker | Stores notification jobs in PostgreSQL, queues work in Redis, and exposes retries, queue depth, and worker heartbeat. |
| Incident Engine | Correlates alerts, collects evidence, runs investigations, and serves the dashboard. |
| Prometheus | Scrapes the services and evaluates alert rules. The smoke suite starts a dedicated instance for its own services. |
| Smoke suite | Runs one fault at a time and keeps its records in isolated PostgreSQL schemas and its own Redis queue. |

The evaluator measures performance on the controlled scenarios. Diagnosis and recovery are independent checks. The agent can suggest follow-up actions, while fault injection and recovery in the demo are handled by the test runner. Incident duration measures detection to resolution. Saved samples show observed effects, and incident-wide impact is marked **Not measured** where a total is unavailable.
