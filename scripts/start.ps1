<#
Starts an installed PILOT and opens it when it is ready. It never builds or installs anything: run scripts\pilot_install.py once first.
  powershell -ExecutionPolicy Bypass -File scripts\start.ps1 [-Project pilot_p1] [-NoBrowser]
#>
param([string]$Project = 'pilot_p1', [switch]$NoBrowser)

$root = Split-Path -Parent $PSScriptRoot
$secrets = if ($Project -eq 'pilot_p1') { 'secrets' } else { "secrets-$Project" }
$settings = Join-Path $root "infra\compose\$secrets\deploy.env"
if (-not (Test-Path $settings)) { Write-Error "'$Project' is not installed. See the README: python scripts\pilot_install.py"; exit 1 }
# The ports, subnets and image name of this installation (no passwords are in this file).
Get-Content $settings | Where-Object { $_ -match '^\w+=' } | ForEach-Object { $name, $value = $_ -split '=', 2; Set-Item "env:$name" $value }

function Test-Docker { docker info --format '{{.ServerVersion}}' *> $null; return $LASTEXITCODE -eq 0 }
if (-not (Test-Docker)) {
    $desktop = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
    if (-not (Test-Path $desktop)) { Write-Error 'Docker is not running.'; exit 1 }
    Write-Host 'Starting Docker Desktop...'
    Start-Process $desktop
    $deadline = (Get-Date).AddMinutes(4)
    while (-not (Test-Docker)) {
        if ((Get-Date) -gt $deadline) { Write-Error 'Docker did not start within 4 minutes.'; exit 1 }
        Start-Sleep 5
    }
}

docker compose -p $Project -f (Join-Path $root 'infra\compose\docker-compose.yml') up -d --no-build
if ($LASTEXITCODE -ne 0) { Write-Error 'The services did not start. If an image is missing, run scripts\pilot_install.py.'; exit 1 }

$base = "http://127.0.0.1:$env:PILOT_PORT_API"
$deadline = (Get-Date).AddMinutes(3)
while ($true) {
    try { if ((Invoke-WebRequest "$base/ready" -UseBasicParsing -TimeoutSec 5).StatusCode -eq 200) { break } } catch { }
    if ((Get-Date) -gt $deadline) { Write-Error "PILOT did not become ready at $base within 3 minutes."; exit 1 }
    Start-Sleep 2
}
Write-Host "PILOT is ready: $base/app/"
if (-not $NoBrowser) { Start-Process "$base/app/" }
