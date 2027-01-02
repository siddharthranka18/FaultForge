# Orders and PostgreSQL on local Kubernetes

Once Orders and PostgreSQL are ready, continue to [Phase 3 · Payments and the local gateway](payments.md) to test service discovery, failure propagation and recovery.

This lab uses a single K3s node in Docker Desktop, managed by k3d. Docker Desktop's built-in Kubernetes switch can stay off. Look for `k3d-faultforge-server-0` in **Containers**. Use kubectl to see the Pods inside it.

```text
Windows browser → 127.0.0.1:18001 → kubectl port-forward → Orders Pod :8001
Other Pods      → orders:8001 (Service)                 → Orders Pod :8001
                                                           ↓
                                              postgres:5432 (DNS)
                                                           ↓
                                              postgres-0 → data-postgres-0
```

## Return to an existing lab

In PowerShell, start at the repository root. Set the connection file in each new terminal. It contains cluster admin credentials and belongs in the ignored `tmp` directory.

```powershell
Set-Location D:\FaultForge
$env:KUBECONFIG = "$PWD\tmp\k8s-lab\config"
$k3d = ".\tmp\k8s-lab\k3d.exe"
& $k3d cluster list
# If stopped, run the next line
# & $k3d cluster start faultforge
kubectl config current-context
kubectl -n faultforge get pods,svc,pvc,jobs
```

Expect `k3d-faultforge`, two ready Pods, a completed Job and a bound claim. A completed Job Pod showing `0/1` is normal. If a port-forward is already running, open [Swagger](http://127.0.0.1:18001/docs) or [orders](http://127.0.0.1:18001/orders). Otherwise, leave this command running in its own terminal.

```powershell
kubectl -n faultforge port-forward --address 127.0.0.1 service/orders 18001:8001
```

The forward selects one Pod. Restart the forward after replacing that Pod. Other Pods use the stable Service address `http://orders:8001`.

## Try a request

In a second terminal, create an order and retrieve it by ID.

```powershell
$url = 'http://127.0.0.1:18001'
$body = @{customer_id='demo'; product_id='mouse'; quantity=1; total_amount=20} | ConvertTo-Json
$order = Invoke-RestMethod "$url/orders" -Method Post -ContentType application/json -Body $body
Invoke-RestMethod "$url/orders/$($order.id)"
```

## Scale Orders and watch Kubernetes replace a Pod

Start with one ready Orders replica and the lab kubeconfig selected. Run this in PowerShell from the repository root.

```powershell
.\infrastructure\k8s\test-scaling.ps1
```

To watch the changes live, first open a second PowerShell terminal and run the following.

```powershell
Set-Location D:\FaultForge
$env:KUBECONFIG = "$PWD\tmp\k8s-lab\config"
kubectl -n faultforge get pods -l app=orders -o wide --watch
```

1. The script asks the Deployment for two replicas. The second Pod reuses the existing image. Its IP becomes a ready Service endpoint when the database readiness check passes.
2. A client inside the cluster opens 24 separate connections to `http://orders:8001/health/db`. A unique query parameter lets the script count requests in each Pod's logs. Both Pods should receive traffic. The split can vary.
3. The script deletes the extra Pod while the desired replica count is still two. The ReplicaSet creates a replacement with a new name. After both endpoints are ready, another 24 requests verify routing to both Pods. The test samples traffic before and after replacement and does not measure availability during the transition.
4. A `finally` block scales back to one replica, including on test errors. If the shell is forcibly closed, check `kubectl -n faultforge get deployment orders` and restore the baseline with `kubectl -n faultforge scale deployment/orders --replicas=1` if necessary.

Inspect the endpoint IPs, recent logs and scheduling events at any time.

```powershell
kubectl -n faultforge get endpointslices -l kubernetes.io/service-name=orders
kubectl -n faultforge logs -l app=orders --prefix --tail=30
kubectl -n faultforge describe deployment orders
```

The script uses the existing Orders image and reads the database without creating orders. Both replicas share a node. This exercise tests Pod recovery only. Restart the port-forward if its selected Pod disappeared.

## Measure requests during Pod replacement, scaling and rollout

See the [measured results and request timeline](../../evaluation/reports/k8s_20270102/report.md) and [individual requests](../../evaluation/reports/k8s_20270102/trace.csv) from the single-node lab.

Start with [Payments deployed](payments.md), one ready replica of each API and the lab kubeconfig selected. Use Python 3.12 from the repository root. No new images or Python packages are needed. Run one command at a time, waiting for the previous experiment to finish. The first and third replace Orders Pods. Expect brief interruptions and restart the Orders port-forward afterward.

```powershell
python -B infrastructure/k8s/experiments.py replacement
python -B infrastructure/k8s/experiments.py scale
python -B infrastructure/k8s/experiments.py rollout
python -B infrastructure/k8s/experiments.py report
```

1. **Replacement** sends traffic from Payments before deleting the only Orders Pod. The ReplicaSet creates a replacement. The test waits for a new Pod and ready Service endpoint.
2. **Scale** adds a Payments replica, waits for both endpoints and sends requests from Orders. It counts marked HTTP 200 responses in both API containers' logs, then restores one replica. Measurements cover the two-replica period.
3. **Rollout** keeps requests running while changing the Orders processing timeout to two seconds. It checks the setting inside the updated Pod, then rolls back to the starting revision and compares the full Pod template. The image stays unchanged.
4. **Report** reads the latest local JSON for each run and regenerates `report.md` and `trace.csv` in `evaluation/reports/generated/k8s/` without contacting Kubernetes. Check the start times before comparing runs.

The [runner](experiments.py) executes a [read-only HTTP client](probe.py) inside the other service's Pod. It uses Service DNS and a fresh connection for each request. Failed requests are recorded even if Kubernetes restores the desired state. Test completion alone does not imply uninterrupted service.

The runner attempts cleanup on errors. After an interrupted run, check `kubectl -n faultforge get deployments` and `kubectl -n faultforge rollout history deployment/orders`. If the lab is still scaled up, restore one Payments replica. If the temporary timeout is still set, restore the original revision using `kubectl -n faultforge rollout undo deployment/orders --to-revision=<starting-revision>` with the correct revision number.

### Trace the Orders handoff

See the [investigation and before/after results](../../evaluation/reports/k8s_20270102/rollout-recovery.md). Orders now keeps the previous Pod while the replacement stays ready for five seconds. The outgoing Pod also waits five seconds before stopping its HTTP listener. The lab uses the native Kubernetes sleep hook available on the tested K3s 1.34 node.

With the local kubeconfig selected, apply the manifest once if upgrading an existing lab. Wait for that rollout to finish so both sides of the experiment have the shutdown hook.

```powershell
kubectl --context k3d-faultforge apply -f infrastructure/k8s/orders.yaml
kubectl --context k3d-faultforge -n faultforge rollout status deployment/orders --timeout=180s
python -B infrastructure/k8s/rollout_trace.py fixed
python -B infrastructure/k8s/rollout_trace.py repeat
```

Each run replaces Orders Pods and restores its starting Pod template. Reconnect the Orders port-forward afterward. The trace runs the same HTTP experiment while watching the Orders EndpointSlice and the original Pod's shutdown log. A fixed run fails on client errors or missing readiness and shutdown evidence. The optional `control` label records failures without enforcing those checks. Labels select output folders, not deployment settings.

Inspect `rollout.json`, `endpoints.log` and `shutdown.log` under `evaluation/reports/generated/k8s/<label>/`. Each run replaces the previous files for that label. Endpoint entries use `pod=ready/terminating`. The watcher records client observation times, which can lag actual routing changes.

## Test database persistence

From the repo root with the lab kubeconfig selected, run the following in PowerShell. This creates one order and restarts each workload in turn. Expect brief downtime during the database restart.

```powershell
.\infrastructure\k8s\test-persistence.ps1
```

The test calls Orders through cluster DNS, checks that each Pod UID changes, verifies the volume identity, then retrieves the same customer and order ID after each rollout. The StatefulSet reuses the name `postgres-0` even when its UID changes.

To free memory, stop the port-forward with Ctrl+C in its terminal and stop the cluster. A background forward also ends when its target Pod goes away.

```powershell
& $k3d cluster stop faultforge
```

The local volume survives Pod replacement and cluster stop/start. Deleting this cluster, namespace or claim can destroy the lab data. This single-node setup provides no redundancy or backup. Docker stores images and node data in its existing disk image, separately from the Compose database.

## First-time setup on a new machine

Use Windows x64, Docker Desktop running Linux containers, kubectl and PowerShell. Run these blocks from the repository root in order. Stop and inspect any errors before continuing.

### 1. Create a node

The node runs the control plane and workloads together. CoreDNS provides service discovery. The default local-path provisioner supplies storage. The Kubernetes API listens on loopback.

```powershell
New-Item -ItemType Directory -Force tmp/k8s-lab | Out-Null
$k3d = ".\tmp\k8s-lab\k3d.exe"
$env:KUBECONFIG = "$PWD\tmp\k8s-lab\config"
Invoke-WebRequest https://github.com/k3d-io/k3d/releases/download/v5.9.0/k3d-windows-amd64.exe -OutFile $k3d
if ((Get-FileHash $k3d).Hash -ne '49d0b9c796f5b8ba6f58a1dd5469e8b7b34bf9b6ce9078633eedb2789680a034') { throw 'Unexpected k3d binary' }
& $k3d cluster create faultforge --image rancher/k3s:v1.34.13-k3s1 --api-port 127.0.0.1:6550 --no-lb --k3s-arg '--disable=traefik,servicelb,metrics-server@server:0' --kubeconfig-update-default=false --kubeconfig-switch-context=false --timeout 240s
& $k3d kubeconfig get faultforge | Set-Content -Encoding ascii $env:KUBECONFIG
kubectl get nodes
kubectl get storageclass
```

### 2. Build and import Orders

The node has its own container runtime. Import the image so the Job and Deployment can use it without a registry. Kubernetes pulls PostgreSQL 16 directly.

```powershell
docker build -t faultforge-orders:lab ./services/orders-service
& $k3d image import -c faultforge --mode direct faultforge-orders:lab
```

After a code change, repeat both commands and run `kubectl -n faultforge rollout restart deployment/orders`. The fixed local tag uses `imagePullPolicy: Never`.

### 3. Start PostgreSQL

The namespace groups lab resources. The Secret script generates separate admin and application passwords and reuses the existing Secret on subsequent runs. PostgreSQL runs the bootstrap SQL only on an empty volume. Orders uses the non-superuser role and receives only its own password.

```powershell
kubectl apply -f infrastructure/k8s/namespace.yaml
.\infrastructure\k8s\create-secret.ps1
kubectl apply -f infrastructure/k8s/postgres.yaml
kubectl -n faultforge rollout status statefulset/postgres --timeout=300s
kubectl -n faultforge get pvc
```

### 4. Create the table and deploy Orders

The ConfigMap points the application at `postgres:5432`. The Job runs `python -m app.db.init_db` once. Wait for it to complete before deploying the API. The Deployment maintains one replica. Its liveness probe checks `/health`. The readiness probe checks `/health/db` so the Service can exclude a Pod that cannot query the table.

```powershell
kubectl apply -f infrastructure/k8s/orders-init.yaml
kubectl -n faultforge wait --for=condition=complete job/orders-init --timeout=180s
kubectl -n faultforge logs job/orders-init
kubectl apply -f infrastructure/k8s/orders.yaml
kubectl -n faultforge rollout status deployment/orders --timeout=180s
```

Start the port-forward at the top of this guide. If a Pod stays pending or unready, inspect the events and logs.

```powershell
kubectl -n faultforge get events --sort-by=.lastTimestamp
kubectl -n faultforge describe pod postgres-0
kubectl -n faultforge logs deployment/orders --tail=30
```
