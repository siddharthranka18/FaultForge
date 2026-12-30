# Run only against the local lab. This creates one order and briefly restarts each workload.
$ErrorActionPreference = 'Stop'
if ((kubectl config current-context) -ne 'k3d-faultforge') {
    throw 'Select the local k3d-faultforge context first.'
}
function Invoke-LabKubectl {
    kubectl -n faultforge @args
    if ($LASTEXITCODE -ne 0) { throw "kubectl failed ($args)" }
}

# Send HTTP through cluster DNS. A port-forward would end with the old Pod.
function Invoke-OrdersApi([string]$Path, [string]$Customer = '') {
    $response = @'
import json, sys
from urllib.request import Request, urlopen
body = None
if len(sys.argv) > 2 and sys.argv[2]:
    body = json.dumps(dict(customer_id=sys.argv[2], product_id="keyboard",
                           quantity=1, total_amount=49.50)).encode()
request = Request("http://orders:8001" + sys.argv[1], data=body,
                  headers={"Content-Type": "application/json"})
with urlopen(request, timeout=10) as response:
    print(response.read().decode())
'@ | kubectl -n faultforge exec -i deployment/orders -- python - $Path $Customer
    if ($LASTEXITCODE -ne 0) { throw "Orders request failed for $Path" }
    return $response | ConvertFrom-Json
}
$customer = "lab-$([guid]::NewGuid())"
$order = Invoke-OrdersApi '/orders' $customer
if (!$order.id -or $order.customer_id -ne $customer) {
    throw 'Could not create the test order.'
}
Write-Host "Created order $($order.id)"
$volume = Invoke-LabKubectl get pvc data-postgres-0 -o jsonpath='{.spec.volumeName}'
if (!$volume) { throw 'Missing database volume.' }

foreach ($workload in 'deployment/orders', 'statefulset/postgres') {
    $app = $workload.Split('/')[1]
    $oldPod = Invoke-LabKubectl get pods -l "app=$app" -o name
    if (@($oldPod).Count -ne 1) { throw "Expected one $app Pod. Wait for any rollout to finish." }
    $before = Invoke-LabKubectl get $oldPod -o jsonpath='{.metadata.uid}'
    Invoke-LabKubectl rollout restart $workload
    Invoke-LabKubectl rollout status $workload --timeout=180s
    # A Deployment can finish rolling out while its old Pod is still terminating.
    # The StatefulSet reuses the name postgres-0, so compare its UID directly.
    if ($app -eq 'orders') {
        Invoke-LabKubectl wait --for=delete $oldPod --timeout=90s
    }
    Invoke-LabKubectl wait --for=condition=Ready pod -l app=orders --timeout=90s
    $after = Invoke-LabKubectl get pods -l "app=$app" -o jsonpath='{.items[0].metadata.uid}'
    if (!$after -or $before -eq $after) { throw "$app Pod was not replaced." }
    if ((Invoke-LabKubectl get pvc data-postgres-0 -o jsonpath='{.spec.volumeName}') -ne $volume) {
        throw 'The database volume changed.'
    }
    $saved = Invoke-OrdersApi "/orders/$($order.id)"
    if ($saved.customer_id -ne $customer -or $saved.id -ne $order.id) {
        throw "Unexpected order after $app restart."
    }
    Write-Host "PASS $app Pod changed from $before to $after. Order $($order.id) survived."
}
