# Run after creating the namespace. A fresh password cannot unlock an existing volume.
$ErrorActionPreference = 'Stop'
if ((kubectl config current-context) -ne 'k3d-faultforge') {
    throw 'Select the local k3d-faultforge context first.'
}
$existing = kubectl -n faultforge get secret postgres-credentials --ignore-not-found -o name
if ($LASTEXITCODE -ne 0) { throw 'Cannot check the lab credentials.' }
if ($existing) {
    Write-Host 'Reusing existing lab credentials.'
    return
}
$claim = kubectl -n faultforge get pvc data-postgres-0 --ignore-not-found -o name
if ($LASTEXITCODE -ne 0 -or $claim) {
    throw 'Cannot confirm empty storage. Check the PVC and restore the original secret.'
}

function New-LabPassword {
    $bytes = [byte[]]::new(24)
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return [BitConverter]::ToString($bytes).Replace('-', '')
}

# Send credentials on stdin so they stay out of files and command arguments.
@{
    apiVersion = 'v1'
    kind = 'Secret'
    metadata = @{name = 'postgres-credentials'; namespace = 'faultforge'}
    stringData = @{
        'admin-password' = New-LabPassword
        'orders-password' = New-LabPassword
    }
} | ConvertTo-Json | kubectl create -f -
if ($LASTEXITCODE -ne 0) { throw 'Failed to create lab credentials.' }
