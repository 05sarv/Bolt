# Start Bolt chat. First run: .\setup.ps1  (or double-click Bolt.cmd which auto-setups)
# Usage: .\start.ps1
Set-Location $PSScriptRoot
$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    Write-Host "No .venv yet - running setup..."
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "setup.ps1")
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
& $py -m bolt @args
