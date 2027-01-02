# Apply after Orders and PostgreSQL are ready and the Payments image is imported.
$ErrorActionPreference = 'Stop'
if ((kubectl config current-context) -ne 'k3d-faultforge') {
    throw 'Select the local k3d-faultforge context first.'
}

function Invoke-LabKubectl {
    kubectl --context k3d-faultforge -n faultforge @args
    if ($LASTEXITCODE -ne 0) { throw "kubectl failed ($args)" }
}

Invoke-LabKubectl rollout status statefulset/postgres --timeout=120s
Invoke-LabKubectl rollout status deployment/orders --timeout=120s
& "$PSScriptRoot/create-secret.ps1" -Payments

# Mount the original loopback simulator without duplicating its source or exposing a port.
$fixture = Resolve-Path "$PSScriptRoot/../../scripts/run_payment_gateway_fixture.py"
$config = Invoke-LabKubectl create configmap payment-gateway-fixture "--from-file=$fixture" --dry-run=client -o json
$config | kubectl --context k3d-faultforge -n faultforge apply -f -
if ($LASTEXITCODE -ne 0) { throw 'Could not configure the payment gateway fixture.' }

Invoke-LabKubectl apply -f "$PSScriptRoot/payments-init.yaml"
Invoke-LabKubectl wait --for=condition=complete job/payments-init --timeout=250s
Invoke-LabKubectl logs job/payments-init -c schema
Invoke-LabKubectl apply -f "$PSScriptRoot/payments.yaml"
Invoke-LabKubectl rollout status deployment/payments --timeout=180s
Invoke-LabKubectl get deployment/payments service/payments
