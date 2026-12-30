# Creates a Python environment outside this folder (long Windows paths break some packages) and installs what Munshi needs.
param([switch]$WithSearch)
$ErrorActionPreference = "Stop"
$venv = if ($env:MUNSHI_VENV) { $env:MUNSHI_VENV } else { Join-Path $HOME ".munshi-venv" }
if (-not (Test-Path "$venv\Scripts\python.exe")) {
    $python = if (Get-Command py -ErrorAction SilentlyContinue) { "py" } else { "python" }
    & $python -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)"
    if ($LASTEXITCODE) { throw "Python 3.12 or newer is needed. Install it from python.org, then run this again." }
    & $python -m venv $venv
}
& "$venv\Scripts\python.exe" -m pip install --quiet -r "$PSScriptRoot\requirements.txt"
if ($LASTEXITCODE) { throw "Installing the packages failed." }
if ($WithSearch) { & "$venv\Scripts\python.exe" -m pip install --quiet -r "$PSScriptRoot\requirements-search.txt"; if ($LASTEXITCODE) { throw "Installing the search packages failed." } }
if (-not (Test-Path "$PSScriptRoot\.env")) { Copy-Item "$PSScriptRoot\.env.example" "$PSScriptRoot\.env" }
Write-Host "Ready. Put one key in .env, then run .\start.ps1"
