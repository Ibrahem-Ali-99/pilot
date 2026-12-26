<#
Creates three fresh requests that wait for approval in the showcase installation, for example before recording.
  powershell -ExecutionPolicy Bypass -File scripts\showcase-approvals.ps1
Start the installation first: scripts\start-showcase.ps1
#>
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$python = Join-Path $root '.venv-p1\Scripts\python.exe'
if (-not (Test-Path $python)) { $python = 'python' }
$env:PYTHONIOENCODING = 'utf-8'
& $python (Join-Path $PSScriptRoot 'showcase.py') approvals
exit $LASTEXITCODE
