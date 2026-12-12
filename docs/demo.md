# FaultForge demo

## Walk through one incident

Start with the [fresh-checkout setup](../README.md#set-up-a-fresh-checkout). A live investigation requires a Gemini API key configured as described there. From the repository root, run:

```powershell
.\incident-engine\.venv\Scripts\python.exe scripts/run_service_smoke_suite.py --case gateway-503 --report tmp/gateway-demo.json
```

The runner makes the local payment provider return HTTP `503`, waits for the payment alert and incident, and saves the metric samples. It then restores the provider and confirms that a fresh payment succeeds and the alert clears. The final report gives the diagnosis grade, recovery result, and the identifiers needed to open the incident.

Open the saved incident using a separate Incident Engine process. Run the following from the repository root in a new PowerShell terminal:

```powershell
$run = Get-Content tmp/gateway-demo.json -Raw | ConvertFrom-Json
$incidentId = $run.results[0].incident_id
if ($run.schema -notmatch '^ff_suite_[0-9a-f]{10}$' -or -not $incidentId) { throw 'No gateway incident was saved' }
$env:PGOPTIONS = "-c search_path=$($run.schema) -c default_transaction_read_only=on"
$env:ENABLE_PROMETHEUS_POLLING = 'false'
Set-Location incident-engine
Write-Host "Open http://127.0.0.1:8005/dashboard?incident=$incidentId"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8005
```

On the incident page, walk through:

1. **Impact** shows the incident duration and the saved one-minute gateway `503` estimate. Open its evidence link to see the sample.
2. **Diagnosis** shows Gemini’s conclusion and citations. **Investigation checks** lists any additional checks the agent ran. When the original metric samples were enough, it shows that the agent used existing evidence.
3. **Recovery** links to the successful payment and alert-clearance check. The **Timeline** shows when each observation was recorded.

Without a Gemini key, add `--telemetry-only` to the demo command. That still checks detection, impact evidence, and recovery. The incident page will show **Not recorded** for diagnosis.

## Show the full benchmark

Open [Benchmarks](http://127.0.0.1:8005/dashboard/benchmarks) from the same process and choose the saved **Live service run** dated **Nov 30, 2026**. The tracked [report](../evaluation/reports/service_smoke_suite_20261130.json) records **7 of 7 correct diagnoses** and **7 of 7 verified recoveries** across payments, orders, and notifications. Choose **Mock benchmark** to see the deterministic fixture run. The **Live model benchmark** uses seeded telemetry and is labeled separately.

To generate your own seven-scenario report, follow [Browse benchmark results](../README.md#browse-benchmark-results). The results describe those controlled scenarios in the local stack. Each row shows the diagnosis grade and any available evidence validation and tool-call counts.
