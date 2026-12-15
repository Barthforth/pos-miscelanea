#!/usr/bin/env bash
# Abre la caja en Firefox a pantalla completa (modo kiosco) cuando el POS ya responde.
# Lo arranca pos-kiosco.desktop al iniciar la sesión del usuario de la caja.
# Salir del kiosco: Alt+F4.
set -u
url=${POS_URL:-http://127.0.0.1:8000}
for _ in $(seq 1 60); do
  curl -fsS "$url/salud" >/dev/null 2>&1 && break
  sleep 2
done
exec firefox --kiosk --private-window "$url/caja"
