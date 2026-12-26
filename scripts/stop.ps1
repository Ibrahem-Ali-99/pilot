<#
Stops PILOT. Nothing is removed: the database, the history and the settings stay, and start.ps1 brings it back.
  powershell -ExecutionPolicy Bypass -File scripts\stop.ps1 [-Project pilot_p1]
#>
param([string]$Project = 'pilot_p1')

$root = Split-Path -Parent $PSScriptRoot
$secrets = if ($Project -eq 'pilot_p1') { 'secrets' } else { "secrets-$Project" }
$settings = Join-Path $root "infra\compose\$secrets\deploy.env"
if (-not (Test-Path $settings)) { Write-Error "'$Project' is not installed."; exit 1 }
Get-Content $settings | Where-Object { $_ -match '^\w+=' } | ForEach-Object { $name, $value = $_ -split '=', 2; Set-Item "env:$name" $value }

docker compose -p $Project -f (Join-Path $root 'infra\compose\docker-compose.yml') stop
if ($LASTEXITCODE -ne 0) { Write-Error 'Some services did not stop.'; exit 1 }
Write-Host 'PILOT is stopped.'
