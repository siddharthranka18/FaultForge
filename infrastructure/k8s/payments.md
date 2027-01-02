# Phase 3 · Payments on Kubernetes

Orders and Payments run as separate Deployments. They share one PostgreSQL server but use different databases and login roles. Payments checks an order over HTTP and never reads the Orders table directly.

```text
Browser → 127.0.0.1:18002 → port-forward → Payments Pod
                                           ├── GET http://orders:8001/orders/{id}
                                           │       └── Orders Pod → faultforge
                                           ├── postgres:5432 → faultforge_payments
                                           └── POST 127.0.0.1:18005/payments
                                                   └── local gateway simulator
```

The gateway is a second container in the Payments Pod. Containers in a Pod share a network address, so the existing [simulator](../../scripts/run_payment_gateway_fixture.py) can stay on loopback. Only port 8002 is published by the Payments Service. No real charges are made. The gateway controls affect the local lab, so run the experiment when no other payments are being processed.

## 1. Connect to the lab

Start from the [Orders lab](README.md). Run the following in each PowerShell terminal. Expect context `k3d-faultforge`, one ready Orders replica, a ready `postgres-0` and a bound claim.

```powershell
Set-Location D:\FaultForge
$env:KUBECONFIG = "$PWD\tmp\k8s-lab\config"
$k3d = ".\tmp\k8s-lab\k3d.exe"
kubectl config current-context
kubectl -n faultforge get pods,pvc
```

## 2. Build and import the image

Skip this step when the lab is already deployed and the code is unchanged. Docker and the K3s node have separate image stores. The import makes the local image available to the node without publishing it.

```powershell
docker build -t faultforge-payments:lab ./services/payments-service
& $k3d image import -c faultforge --mode direct faultforge-payments:lab
```

If streaming the image from Docker fails, first check that the node is Ready. On the Windows x64 lab you can split export and import into separate steps using an ignored temporary archive on D. Run this only as an alternative to the direct image import.

```powershell
kubectl get nodes
docker image save --platform linux/amd64 --output .\tmp\k8s-lab\faultforge-payments-amd64.tar faultforge-payments:lab
& $k3d image import -c faultforge --mode direct .\tmp\k8s-lab\faultforge-payments-amd64.tar
```

## 3. Deploy Payments

```powershell
.\infrastructure\k8s\deploy-payments.ps1
kubectl -n faultforge get pods,svc,jobs
kubectl -n faultforge logs job/payments-init -c schema
```

- [The deploy script](deploy-payments.ps1) checks the local context and orders the resources. It creates a separate random password once, reuses it on later runs and packages the gateway script as a ConfigMap.
- [The initialization Job](payments-init.yaml) uses a PostgreSQL init container to create the `payments` login and `faultforge_payments` database on the existing server. The schema container uses only the application login to run `python -m app.db.init_db`. The Orders database and existing volume stay in place.
- [The Deployment](payments.yaml) runs one Payments API and one gateway container. Look for `2/2 Running` and a completed Job. The API checks `/health` for liveness and `/health/db` for database readiness. An Orders outage can block new payments while existing payments remain readable.

After changing the API image or gateway script, repeat the relevant steps and run `kubectl -n faultforge rollout restart deployment/payments`. Reapplying a completed Job does not rerun it. If initialization fails, inspect `kubectl -n faultforge logs job/payments-init -c database` and the schema logs before retrying. Keep the original Secret with the database.

## 4. Try it in a browser

Run each missing port-forward in a separate terminal with the lab kubeconfig set.

```powershell
kubectl -n faultforge port-forward --address 127.0.0.1 service/orders 18001:8001
```

```powershell
kubectl -n faultforge port-forward --address 127.0.0.1 service/payments 18002:8002
```

Open [Orders Swagger](http://127.0.0.1:18001/docs) and [Payments Swagger](http://127.0.0.1:18002/docs). Alternatively, run the following in a third terminal. It writes one order and payment to the lab.

```powershell
$orders = 'http://127.0.0.1:18001'
$payments = 'http://127.0.0.1:18002'
$body = @{customer_id='lab'; product_id='mouse'; quantity=1; total_amount=20} | ConvertTo-Json
$order = Invoke-RestMethod "$orders/orders" -Method Post -ContentType application/json -Body $body
$body = @{order_id=$order.id; amount=$order.total_amount} | ConvertTo-Json
$payment = Invoke-RestMethod "$payments/payments" -Method Post -ContentType application/json -Body $body
Invoke-RestMethod "$payments/payments/$($payment.id)/process" -Method Post
Invoke-RestMethod "$payments/payments/order/$($order.id)"
```

Creation checks the order and amount, then stores a `PENDING` payment. Processing calls the simulator and records `SUCCESS` or `FAILED`. The existing API leaves the order status unchanged.

## 5. Test a dependency outage

Start with one ready replica each. This test creates lab records, changes the simulator response temporarily and **briefly stops Orders**. A port-forward to the old Orders Pod ends when the Pod disappears. Restart that forward after the test.

```powershell
.\infrastructure\k8s\test-payments.ps1
```

| Experiment | Expected result |
|---|---|
| Send a payment with the wrong amount | HTTP 400 and no payment stored |
| Make the gateway return HTTP 503 | Processing returns a persisted `FAILED` payment with the gateway status in its reason |
| Scale Orders to zero and submit a fresh payment | Payments database health stays OK, creation returns HTTP 503 and no row is created |
| Restore Orders and retry the same order | The same Payments Pod reaches Orders by DNS and stores `SUCCESS` with a transaction reference |

The test restores the gateway and Orders in cleanup blocks. If the terminal is forcibly closed during the experiment, check the replica count. Restore Orders with `kubectl -n faultforge scale deployment/orders --replicas=1` and restart the Payments Deployment to reset the in-memory simulator if necessary.

```powershell
kubectl -n faultforge logs deployment/payments -c payments --tail=30
kubectl -n faultforge logs deployment/payments -c gateway --tail=10
kubectl -n faultforge get endpointslices
```
