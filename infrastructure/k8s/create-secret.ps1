# Run after creating the namespace. A fresh password cannot unlock an existing volume.
param([switch]$Payments)

$ErrorActionPreference = 'Stop'
if ((kubectl config current-context) -ne 'k3d-faultforge') {
    throw 'Select the local k3d-faultforge context first.'
}
$name = if ($Payments) { 'payments-credentials' } else { 'postgres-credentials' }
$existing = kubectl -n faultforge get secret $name --ignore-not-found -o name
if ($LASTEXITCODE -ne 0) { throw 'Cannot check the lab credentials.' }
if ($existing) {
    Write-Host "Reusing $name."
    return
}
if ($Payments) {
    $inUse = kubectl -n faultforge exec postgres-0 -- psql -U postgres -Atc "SELECT 1 FROM pg_roles WHERE rolname='payments' UNION SELECT 1 FROM pg_database WHERE datname='faultforge_payments'"
    if ($LASTEXITCODE -ne 0 -or $inUse) {
        throw 'Cannot confirm a fresh Payments database. Check PostgreSQL and restore the original payments-credentials if needed.'
    }
} else {
    $claim = kubectl -n faultforge get pvc data-postgres-0 --ignore-not-found -o name
    if ($LASTEXITCODE -ne 0 -or $claim) {
        throw 'Cannot confirm empty storage. Check the PVC and restore the original secret.'
    }
}

function New-LabPassword {
    $bytes = [byte[]]::new(24)
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return [BitConverter]::ToString($bytes).Replace('-', '')
}

$passwords = if ($Payments) {
    @{ 'payments-password' = New-LabPassword }
} else {
    @{
        'admin-password' = New-LabPassword
        'orders-password' = New-LabPassword
    }
}
# Send credentials on stdin so they stay out of files and command arguments.
@{
    apiVersion = 'v1'
    kind = 'Secret'
    metadata = @{name = $name; namespace = 'faultforge'}
    stringData = $passwords
} | ConvertTo-Json | kubectl create -f -
if ($LASTEXITCODE -ne 0) { throw 'Failed to create lab credentials.' }
