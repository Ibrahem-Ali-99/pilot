<#
Starts the showcase installation and opens it when it is ready. It is separate from the everyday installation: own database and ports.
  powershell -ExecutionPolicy Bypass -File scripts\start-showcase.ps1 [-NoBrowser]
Stop it with: scripts\stop.ps1 -Project pilot_show
#>
param([switch]$NoBrowser)

& (Join-Path $PSScriptRoot 'start.ps1') -Project pilot_show -NoBrowser:$NoBrowser
