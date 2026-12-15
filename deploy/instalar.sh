#!/usr/bin/env bash
# Instala (o actualiza) el POS en Fedora como servicio del sistema.
#
# Uso, desde la carpeta del repo:   sudo deploy/instalar.sh
#
# Qué hace:
#   1. Crea el usuario de sistema «pos» (sin shell; grupos dialout y lp: báscula e impresora USB).
#   2. Copia el código a /opt/pos-miscelanea y crea su entorno con uv (Python incluido,
#      dentro de /opt para que el usuario pos lo pueda leer).
#   3. Crea /etc/pos-miscelanea/pos.env a partir de deploy/pos.env.example (si no existe).
#   4. Si ya había una base, hace un respaldo ANTES de actualizar.
#   5. Instala y arranca pos-miscelanea.service y el respaldo diario (pos-respaldo.timer).
# No abre el firewall: eso es deploy/firewalld/abrir-puerto.sh (solo si se usa el celular).
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "Ejecuta con sudo." >&2; exit 1; }
command -v uv >/dev/null || { echo "Falta uv: https://docs.astral.sh/uv/ (o: sudo dnf install uv)" >&2; exit 1; }
command -v rsync >/dev/null || dnf install -y rsync

repo=$(cd "$(dirname "$0")/.." && pwd)
destino=/opt/pos-miscelanea
datos=/var/lib/pos-miscelanea
config=/etc/pos-miscelanea

echo "== Usuario pos"
if ! id pos >/dev/null 2>&1; then
  useradd --system --home-dir "$datos" --no-create-home --shell /usr/sbin/nologin pos
fi
usermod -aG dialout,lp pos

echo "== Respaldo previo (si hay base)"
if [[ -f $datos/pos.db ]] && systemctl cat pos-respaldo.service >/dev/null 2>&1; then
  systemctl stop pos-miscelanea 2>/dev/null || true
  systemctl start pos-respaldo.service || {
    echo "El respaldo previo falló (journalctl -u pos-respaldo): no se actualiza." >&2; exit 1; }
elif [[ -f $datos/pos.db ]]; then
  echo "   Hay una base pero aún no el servicio de respaldo: copia $datos a mano antes de seguir." >&2
  read -r -p "   ¿Ya la copiaste? (s/N) " ok
  [[ $ok == s ]] || exit 1
fi

echo "== Código en $destino"
install -d -m 755 "$destino"
rsync -a --delete \
  --exclude /.git --exclude /.venv --exclude /var --exclude /.env --exclude /python \
  --exclude __pycache__ --exclude /.pytest_cache --exclude /.ruff_cache \
  "$repo/" "$destino/"
chown -R root:root "$destino"

echo "== Entorno de Python"
export UV_PYTHON_INSTALL_DIR=$destino/python UV_CACHE_DIR=/var/cache/pos-uv
cd "$destino"
uv sync --frozen --no-dev --python-preference only-managed
chmod -R a+rX "$destino"

echo "== Configuración en $config"
install -d -m 750 -o root -g pos "$config"
if [[ ! -f $config/pos.env ]]; then
  install -m 640 -o root -g pos "$repo/deploy/pos.env.example" "$config/pos.env"
  echo "   Creado $config/pos.env: revísalo (báscula, impresora, modelo del asistente, USB de respaldo)."
fi
install -d -m 700 -o pos -g pos "$datos"

echo "== Servicios"
install -m 644 "$repo/deploy/systemd/pos-miscelanea.service" /etc/systemd/system/
install -m 644 "$repo/deploy/systemd/pos-respaldo.service" /etc/systemd/system/
install -m 644 "$repo/deploy/systemd/pos-respaldo.timer" /etc/systemd/system/
if systemctl list-unit-files ollama.service >/dev/null 2>&1; then
  install -d /etc/systemd/system/ollama.service.d
  install -m 644 "$repo/deploy/systemd/ollama.service.d/solo-local.conf" /etc/systemd/system/ollama.service.d/
fi
# SELinux: contextos por omisión para lo que se acaba de copiar.
command -v restorecon >/dev/null && restorecon -R "$destino" "$datos" "$config" || true
systemctl daemon-reload
systemctl enable --now pos-miscelanea.service pos-respaldo.timer
systemctl restart pos-miscelanea.service

echo "== Revisión"
sleep 3
puerto=$(grep -E '^POS_PORT=' "$config/pos.env" | cut -d= -f2)
curl -fsS "http://127.0.0.1:${puerto:-8000}/salud" && echo || \
  echo "   /salud no respondió por http (¿HTTPS activado?). Revisa: journalctl -u pos-miscelanea"
systemctl --no-pager --lines=0 status pos-miscelanea pos-respaldo.timer
echo "Listo. Abre http://127.0.0.1:${puerto:-8000} en la laptop."
