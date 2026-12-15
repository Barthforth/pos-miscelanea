# Arranque de desarrollo en Windows: aplica migraciones y levanta el servidor con recarga.
# Por omisión solo escucha en esta laptop. Para entrar desde el celular (Wi-Fi):
#   .\scripts\dev.ps1 -Red
param([switch]$Red)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
$equipo = if ($Red) { "0.0.0.0" } else { "127.0.0.1" }
uv run alembic upgrade head
uv run uvicorn pos.main:crear_app --factory --reload --host $equipo --port 8000 --no-proxy-headers
