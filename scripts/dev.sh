#!/usr/bin/env bash
# Arranque de desarrollo en Fedora: aplica migraciones y levanta el servidor con recarga.
# Por omisión solo escucha en esta laptop. Para entrar desde el celular (Wi-Fi):
#   ./scripts/dev.sh --red
set -euo pipefail
cd "$(dirname "$0")/.."
equipo=127.0.0.1
if [[ "${1:-}" == "--red" ]]; then equipo=0.0.0.0; fi
uv run alembic upgrade head
exec uv run uvicorn pos.main:crear_app --factory --reload --host "$equipo" --port 8000 --no-proxy-headers
