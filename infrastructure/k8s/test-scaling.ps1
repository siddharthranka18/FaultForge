# Exercise only the local Orders Deployment. No image builds or database writes.
$ErrorActionPreference = 'Stop'
if ((kubectl config current-context) -ne 'k3d-faultforge') {
    throw 'Select the local k3d-faultforge context first.'
}
function Invoke-LabKubectl {
    kubectl --context k3d-faultforge -n faultforge @args
    if ($LASTEXITCODE -ne 0) { throw "kubectl failed ($args)" }
}

function Wait-OrdersEndpoints([int]$Count) {
    # A rollout can finish before Service routing has caught up.
    $until = (Get-Date).AddSeconds(90)
    do {
        $slices = Invoke-LabKubectl get endpointslices -l kubernetes.io/service-name=orders -o json |
            ConvertFrom-Json
        $ready = @($slices.items.endpoints | Where-Object { $_.conditions.ready } |
            ForEach-Object { $_.targetRef.name } | Sort-Object -Unique)
        if ($ready.Count -eq $Count) { return $ready }
        Start-Sleep -Seconds 2
    } while ((Get-Date) -lt $until)
    throw "Expected $Count ready Orders endpoints, found $($ready.Count)."
}

function Test-OrdersRouting([string[]]$Pods) {
    # A unique query marker distinguishes our requests from Kubernetes probes.
    $marker = [guid]::NewGuid().ToString('N')
    @'
import json, sys
from urllib.request import urlopen

for i in range(24):
    url = f"http://orders:8001/health/db?lab={sys.argv[1]}&i={i}"
    with urlopen(url, timeout=8) as response:
        if response.status != 200 or json.load(response).get("status") != "ok":
            raise RuntimeError("Unexpected Orders response")
'@ | kubectl --context k3d-faultforge -n faultforge exec -i "pod/$($Pods[0])" -- python - $marker
    if ($LASTEXITCODE -ne 0) { throw 'Orders Service request failed.' }
    $total = 0
    foreach ($pod in $Pods) {
        $logs = Invoke-LabKubectl logs "pod/$pod" --tail=200
        $hits = @($logs | Select-String -SimpleMatch "lab=$marker&").Count
        Write-Host "$pod served $hits of 24 requests."
        if (!$hits) { throw "No test traffic reached $pod." }
        $total += $hits
    }
    if ($total -ne 24) { throw "Expected 24 logged requests, found $total." }
}

$deployment = Invoke-LabKubectl get deployment orders -o json | ConvertFrom-Json
if ($deployment.spec.replicas -ne 1 -or $deployment.status.readyReplicas -ne 1) {
    throw 'Start with one ready Orders replica.'
}
$original = Wait-OrdersEndpoints 1
Invoke-LabKubectl scale deployment/orders --current-replicas=1 --replicas=2
try {
    Invoke-LabKubectl rollout status deployment/orders --timeout=120s
    $pair = Wait-OrdersEndpoints 2
    if ($original -notin $pair) { throw 'Original Pod changed during scale-up.' }
    Test-OrdersRouting $pair

    # Remove the extra Pod while the Deployment still requires two replicas.
    $extra = $pair | Where-Object { $_ -ne $original }
    Invoke-LabKubectl delete pod $extra --timeout=90s
    Invoke-LabKubectl rollout status deployment/orders --timeout=120s
    $recovered = Wait-OrdersEndpoints 2
    if ($extra -in $recovered -or $original -notin $recovered) {
        throw 'Expected a replacement Pod alongside the original.'
    }
    Test-OrdersRouting $recovered
    Write-Host "PASS Kubernetes replaced $extra and both replicas handled traffic."
} finally {
    Invoke-LabKubectl scale deployment/orders --current-replicas=2 --replicas=1
    Invoke-LabKubectl rollout status deployment/orders --timeout=120s
    $remaining = Wait-OrdersEndpoints 1
    Write-Host "One ready Orders endpoint remains ($remaining)."
}
