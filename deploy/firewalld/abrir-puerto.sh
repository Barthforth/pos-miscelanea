#!/usr/bin/env bash
# Abre el puerto del POS SOLO para la red local (el Wi-Fi de la tienda) y nada más.
# Uso:  sudo deploy/firewalld/abrir-puerto.sh [RED] [PUERTO]
#   RED     red local en notación CIDR (por omisión, la de la interfaz principal; p. ej. 192.168.1.0/24)
#   PUERTO  el de POS_PORT (8000)
# Ollama (11434) y todo lo demás quedan cerrados. Para deshacer: --quitar
set -euo pipefail

if [[ ${1:-} == "--quitar" ]]; then
  zona=$(firewall-cmd --get-default-zone)
  for regla in $(firewall-cmd --permanent --zone="$zona" --list-rich-rules | grep -o 'source address="[^"]*"' | cut -d'"' -f2); do
    firewall-cmd --permanent --zone="$zona" \
      --remove-rich-rule="rule family=\"ipv4\" source address=\"$regla\" service name=\"pos-miscelanea\" accept" || true
  done
  firewall-cmd --reload
  echo "Reglas del POS quitadas."
  exit 0
fi

[[ $EUID -eq 0 ]] || { echo "Ejecuta con sudo." >&2; exit 1; }
aqui=$(cd "$(dirname "$0")" && pwd)
puerto=${2:-8000}

if [[ -n ${1:-} ]]; then
  red=$1
else
  interfaz=$(ip -4 route show default | awk '{print $5; exit}')
  red=$(ip -4 -o addr show dev "$interfaz" | awk '{print $4; exit}')
  # 192.168.1.37/24 -> 192.168.1.0/24
  red=$(python3 -c "import ipaddress,sys; print(ipaddress.ip_interface(sys.argv[1]).network)" "$red")
fi
python3 - "$red" <<'PY' || { echo "La red $red no es privada (192.168.x, 10.x, 172.16-31.x): no se abre." >&2; exit 1; }
import ipaddress, sys
red = ipaddress.ip_network(sys.argv[1], strict=False)
sys.exit(0 if red.is_private and not red.is_loopback and red.prefixlen >= 16 else 1)
PY

sed "s/port=\"8000\"/port=\"$puerto\"/" "$aqui/pos-miscelanea.xml" > /etc/firewalld/services/pos-miscelanea.xml
firewall-cmd --reload
zona=$(firewall-cmd --get-default-zone)
# Por si alguien abrió el puerto para todos: se quita y se deja solo la red local.
firewall-cmd --permanent --zone="$zona" --remove-service=pos-miscelanea 2>/dev/null || true
firewall-cmd --permanent --zone="$zona" --remove-port="$puerto/tcp" 2>/dev/null || true
firewall-cmd --permanent --zone="$zona" \
  --add-rich-rule="rule family=\"ipv4\" source address=\"$red\" service name=\"pos-miscelanea\" accept"
firewall-cmd --reload
echo "Listo: el puerto $puerto/tcp solo acepta conexiones de $red (zona $zona)."
firewall-cmd --zone="$zona" --list-all
