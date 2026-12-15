#!/usr/bin/env bash
# HTTPS OPCIONAL para la red local: crea una autoridad (CA) propia de la tienda y un
# certificado para esta laptop, válido para su IP del Wi-Fi y para localhost.
#
# Uso:  sudo deploy/tls/generar-certificado.sh [IP]      (por omisión, la IP principal)
# Deja: /etc/pos-miscelanea/tls/pos.crt y pos.key (root:pos 640)
#       /etc/pos-miscelanea/tls/ca-tienda.crt  -> instalar en el celular del dueño
# Luego en /etc/pos-miscelanea/pos.env descomenta POS_COOKIE_SEGURA y POS_TLS_ARGS, y:
#       sudo systemctl restart pos-miscelanea
# y en el kiosco usa POS_URL=https://127.0.0.1:8000 (ver deploy/kiosco/).
# La llave de la CA (ca-tienda.key) queda solo para root: si se pierde, se genera otra.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Ejecuta con sudo." >&2; exit 1; }
dir=/etc/pos-miscelanea/tls
ip=${1:-$(ip -4 route get 192.0.2.1 | awk '{for(i=1;i<=NF;i++) if($i=="src") print $(i+1); exit}')}
install -d -m 750 -o root -g pos "$dir"
cd "$dir"
if [[ ! -f ca-tienda.key ]]; then
  openssl req -x509 -new -nodes -newkey rsa:3072 -sha256 -days 3650 \
    -keyout ca-tienda.key -out ca-tienda.crt -subj "/CN=CA local POS Miscelanea"
  chmod 600 ca-tienda.key
fi
openssl req -new -nodes -newkey rsa:2048 -keyout pos.key -out pos.csr -subj "/CN=pos-miscelanea"
cat > pos.ext <<EXT
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=IP:$ip,IP:127.0.0.1,DNS:localhost
EXT
openssl x509 -req -in pos.csr -CA ca-tienda.crt -CAkey ca-tienda.key -CAcreateserial \
  -out pos.crt -days 825 -sha256 -extfile pos.ext
rm -f pos.csr pos.ext
chown root:pos pos.key pos.crt
chmod 640 pos.key pos.crt
# La propia laptop confía en la CA (Firefox de Fedora usa el almacén del sistema), para que
# el kiosco abra https://127.0.0.1:8000 sin advertencias.
trust anchor --store ca-tienda.crt 2>/dev/null || true
echo "Certificado para $ip listo. Instala $dir/ca-tienda.crt en el celular y activa HTTPS en pos.env."
