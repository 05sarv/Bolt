# Bolt one-time setup - works on any Windows PC with Python 3.10+
# Usage:  Right-click -> Run with PowerShell
#    or:  powershell -ExecutionPolicy Bypass -File .\setup.ps1
#
# Creates .venv, installs Bolt + Windows extras, runs doctor.

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
Set-Location $Root

Write-Host ""
Write-Host "=== Bolt setup (portable) ===" -ForegroundColor Cyan
Write-Host "Folder: $Root"
Write-Host ""

function Find-Python {
    # Prefer py launcher with 3.10+
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        foreach ($ver in @("-3.13", "-3.12", "-3.11", "-3.10", "-3")) {
            try {
                $out = & py $ver -c "import sys; assert sys.version_info >= (3,10); print(sys.executable)" 2>$null
                if ($LASTEXITCODE -eq 0 -and $out) {
                    return $out.Trim()
                }
            } catch { }
        }
    }
    foreach ($name in @("python", "python3")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) {
            try {
                $out = & $cmd.Source -c "import sys; assert sys.version_info >= (3,10); print(sys.executable)" 2>$null
                if ($LASTEXITCODE -eq 0 -and $out) {
                    return $out.Trim()
                }
            } catch { }
        }
    }
    return $null
}

$Python = Find-Python
if (-not $Python) {
    Write-Host "ERROR: Python 3.10+ not found." -ForegroundColor Red
    Write-Host "Install from https://www.python.org/downloads/  (check 'Add python.exe to PATH')"
    Write-Host "Then re-run:  .\setup.ps1"
    exit 1
}

Write-Host "[1/4] Python: $Python"

$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Host "[2/4] Creating virtual environment .venv ..."
    & $Python -m venv (Join-Path $Root ".venv")
    if (-not (Test-Path $VenvPython)) {
        Write-Host "ERROR: venv creation failed." -ForegroundColor Red
        exit 1
    }
} else {
    Write-Host "[2/4] Virtual environment already exists."
}

Write-Host "[3/4] Installing Bolt (windows extras) ..."
& $VenvPython -m pip install --upgrade pip -q
& $VenvPython -m pip install -e ".[windows]" -q
if ($LASTEXITCODE -ne 0) {
    Write-Host "Retrying without quiet flag..."
    & $VenvPython -m pip install -e ".[windows]"
    if ($LASTEXITCODE -ne 0) {
        Write-Host "ERROR: pip install failed." -ForegroundColor Red
        exit 1
    }
}

# Voice: Windows built-in speech recognizer — included with [windows] extras.
# Nothing extra to install; engine + language packs ship with Windows 10/11.
Write-Host "[3b] Voice: Windows built-in speech (installed with windows extras)."

# Optional: example app overrides for unusual install paths
$Example = Join-Path $Root "bolt-apps.example.json"
$LocalBolt = Join-Path $env:LOCALAPPDATA "Bolt"
$UserApps = Join-Path $LocalBolt "apps.json"
if ((Test-Path $Example) -and -not (Test-Path $UserApps)) {
    New-Item -ItemType Directory -Force -Path $LocalBolt | Out-Null
    # Do not copy example automatically (paths may be wrong); just mention it
}

Write-Host "[4/4] Running doctor ..."
Write-Host ""
& $VenvPython -m bolt doctor
$docExit = $LASTEXITCODE

Write-Host ""
Write-Host "=== Setup complete ===" -ForegroundColor Green
Write-Host "Start chat:  double-click Bolt.cmd   or   .\Bolt.cmd"
Write-Host "Self-check:  .\.venv\Scripts\python.exe -m bolt doctor"
Write-Host ""
Write-Host "Custom app paths (any PC): create  %LOCALAPPDATA%\Bolt\apps.json"
Write-Host '  Example:  { "opera": "D:\\MyApps\\Opera\\opera.exe" }'
Write-Host "See bolt-apps.example.json in this folder."
Write-Host ""
Write-Host "Optional natural language: install Ollama, then:  ollama pull phi4-mini"
Write-Host "Voice: Windows built-in speech recognition (offline, no downloads)."
Write-Host "  Toggle mic with F2. Text-only: bolt --text"
Write-Host ""

exit $docExit
