# Starts Munshi at http://127.0.0.1:8790.  -Saved opens a finished real-model run to read, with no key and no model calls.  -Rehearse runs without a key, using a scripted stand-in.  -Search also starts the question encoder.
param([switch]$Rehearse, [switch]$Search, [switch]$Saved)
$venv = if ($env:MUNSHI_VENV) { $env:MUNSHI_VENV } else { Join-Path $HOME ".munshi-venv" }
$python = Join-Path $venv "Scripts\python.exe"
if (-not (Test-Path $python)) { throw "Run .\setup.ps1 first." }
$env:PYTHONUTF8 = "1"
Set-Location $PSScriptRoot
if ($Rehearse) { $env:MUNSHI_SCRIPTED = "1" } else { Remove-Item Env:MUNSHI_SCRIPTED -ErrorAction SilentlyContinue }
if ($Saved) {
    $run = Get-ChildItem results\*\raw\t4\STORY.*.t1.json | Where-Object { $_.Name -notlike "*partial*" -and $_.FullName -notlike "*dry-run*" -and (Test-Path ($_.FullName -replace "\.json$", ".sqlite")) } | Sort-Object { $_.Name -notlike "*adaptive*" } | Select-Object -First 1
    if (-not $run) { throw "There is no finished story from a real model in the results folder yet." }
    $env:MUNSHI_RUNTIME = Join-Path $PSScriptRoot "runtime\saved"
    New-Item -ItemType Directory -Force $env:MUNSHI_RUNTIME | Out-Null
    Remove-Item (Join-Path $env:MUNSHI_RUNTIME "case-file.sqlite*") -ErrorAction SilentlyContinue
    foreach ($end in "", "-wal", "-shm") { $from = $run.FullName -replace "\.json$", ".sqlite$end"; if (Test-Path $from) { Copy-Item $from (Join-Path $env:MUNSHI_RUNTIME "case-file.sqlite$end") } }
    $about = Get-Content $run.FullName -TotalCount 40 -Encoding UTF8 | Out-String
    $field = { param($name) if ($about -match "`"$name`":\s*`"([^`"]+)`"") { $Matches[1] } }
    $env:MUNSHI_SAVED_RUN = "the $(& $field 'approach') story, made with $((& $field 'model') -replace '^.*:', '') on $((& $field 'started').Substring(0, 10))"
} else { Remove-Item Env:MUNSHI_SAVED_RUN -ErrorAction SilentlyContinue }
$encoder = $null
if ($Search) { $encoder = Start-Process $python -ArgumentList "-m", "munshi.encoder" -PassThru -WindowStyle Hidden }
try {
    Write-Host "Munshi is at http://127.0.0.1:8790  (Ctrl+C to stop)"
    & $python -m munshi.server
} finally { if ($encoder) { Stop-Process -Id $encoder.Id -ErrorAction SilentlyContinue } }
