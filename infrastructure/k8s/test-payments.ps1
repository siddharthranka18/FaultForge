# This local experiment creates test records and briefly scales Orders to zero.
$ErrorActionPreference = 'Stop'
if ((kubectl config current-context) -ne 'k3d-faultforge') {
    throw 'Select the local k3d-faultforge context first.'
}
function Invoke-LabKubectl {
    kubectl --context k3d-faultforge -n faultforge @args
    if ($LASTEXITCODE -ne 0) { throw "kubectl failed ($args)" }
}

# Use the cluster's Service DNS names, not a port-forward to a particular Pod.
function Invoke-PaymentCheck([string]$Phase, [int]$OrderId = 0) {
    @'
import os, sys, uuid
import httpx

phase, order_id = sys.argv[1], int(sys.argv[2])
gateway = "http://127.0.0.1:18005"
orders = "http://orders:8001"
payments = "http://payments:8002"
assert os.environ["ORDERS_SERVICE_URL"] == orders
assert os.environ["PAYMENT_GATEWAY_URL"] == gateway + "/payments"

def request(url, body=None, expected=200):
    response = httpx.request("GET" if body is None else "POST", url,
                             json=body, timeout=15, trust_env=False)
    assert response.status_code == expected, (url, response.status_code, expected)
    return response.json() if response.content else None

def new_order():
    return request(orders + "/orders", {
        "customer_id": "lab-" + uuid.uuid4().hex, "product_id": "mouse",
        "quantity": 1, "total_amount": 20
    })["id"]

def create(oid, amount=20, expected=200):
    return request(payments + "/payments", {"order_id": oid, "amount": amount}, expected)

def process(oid):
    pending = create(oid)
    assert pending["status"] == "PENDING" and pending["order_id"] == oid
    result = request(payments + "/payments/%s/process" % pending["id"], {})
    saved = request(payments + "/payments/order/%s" % oid)
    assert saved == result and saved["amount"] == 20
    return result

assert request(payments + "/health/db")["database"] == "connected"
if phase == "prepare":
    oid = new_order()
    create(oid, amount=19, expected=400)
    request(payments + "/payments/order/%s" % oid, expected=404)
    try:
        request(gateway + "/control/fail", {}, 204)
        failed = process(oid)
        assert failed["status"] == "FAILED" and "HTTP 503" in failed["failure_reason"]
    finally:
        request(gateway + "/control/recover", {}, 204)
    print(new_order())
elif phase == "outage":
    error = create(order_id, expected=503)
    assert "Orders Service" in error["detail"]
    request(payments + "/payments/order/%s" % order_id, expected=404)
else:
    assert phase == "recovered"
    paid = process(order_id)
    assert paid["status"] == "SUCCESS" and paid["transaction_reference"]
    print("PASS order %s, payment %s persisted SUCCESS" % (order_id, paid["id"]))
'@ | kubectl --context k3d-faultforge -n faultforge exec -i deployment/payments -c payments -- python - $Phase $OrderId
    if ($LASTEXITCODE -ne 0) { throw "Payments check failed during $Phase." }
}

foreach ($service in 'orders', 'payments') {
    $deployment = Invoke-LabKubectl get deployment $service -o json | ConvertFrom-Json
    if ($deployment.spec.replicas -ne 1 -or $deployment.status.readyReplicas -ne 1) {
        throw "Start with one ready $service replica."
    }
}
$before = Invoke-LabKubectl get pods -l app=payments -o jsonpath='{.items[0].metadata.uid}'
$order = [int](Invoke-PaymentCheck prepare)
if ($order -le 0) { throw 'Expected a fresh order ID.' }
Write-Host 'PASS mismatched amount rejected and simulated gateway HTTP 503 persisted as FAILED.'
Invoke-LabKubectl scale deployment/orders --current-replicas=1 --replicas=0
try {
    Invoke-LabKubectl wait --for=delete pod -l app=orders --timeout=120s
    Invoke-PaymentCheck outage $order
    Write-Host 'PASS Payments remained healthy, returned HTTP 503 and created no payment during Orders outage.'
} finally {
    Invoke-LabKubectl scale deployment/orders --current-replicas=0 --replicas=1
    Invoke-LabKubectl rollout status deployment/orders --timeout=180s
}
Invoke-PaymentCheck recovered $order
$after = Invoke-LabKubectl get pods -l app=payments -o jsonpath='{.items[0].metadata.uid}'
if (!$before -or $before -ne $after) { throw 'Payments Pod changed during the test.' }
Write-Host 'PASS same Payments Pod reconnected to Orders.'
