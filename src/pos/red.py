"""Quién se conecta: la laptop de la caja o un celular por el Wi-Fi.

- **Local** = la propia laptop (127.0.0.1 / ::1). Ahí funciona todo, con PIN.
- **Remoto** = cualquier otra IP (el celular en la red local). Solo puede ver la sección
  móvil (`/m`), que es de **solo lectura**, y entra con usuario y contraseña, nunca con PIN.

La regla se aplica en un middleware, antes de cualquier ruta: una pantalla nueva queda
cerrada al celular aunque se olvide revisarlo en la ruta.
"""

import ipaddress
import socket

from fastapi import Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response

# Lo único que un celular puede pedir.
_GET_REMOTO = ("/manifest.webmanifest", "/sw.js")
_POST_REMOTO = ("/m/entrar", "/salir")


def es_local(host: str | None) -> bool:
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    mapeada = getattr(ip, "ipv4_mapped", None)
    return (mapeada or ip).is_loopback


def es_remoto(request: Request) -> bool:
    return not es_local(request.client.host if request.client else None)


def _seccion_movil(ruta: str) -> bool:
    return ruta == "/m" or ruta.startswith("/m/") or ruta.startswith("/static/")


def permitido_remoto(metodo: str, ruta: str) -> bool:
    if metodo in ("GET", "HEAD"):
        return _seccion_movil(ruta) or ruta in _GET_REMOTO
    if metodo == "POST":
        return ruta in _POST_REMOTO
    return False


async def solo_lectura_remota(request: Request, call_next) -> Response:
    if es_remoto(request) and not permitido_remoto(request.method, request.url.path):
        if request.method in ("GET", "HEAD"):
            return RedirectResponse("/m", status_code=303)
        return PlainTextResponse(
            "Desde el celular solo se puede consultar. Usa la caja para hacer cambios.",
            status_code=403,
        )
    return await call_next(request)


def _ip_principal() -> str | None:
    """IP con la que esta máquina sale por su ruta principal (normalmente el Wi-Fi).

    `connect` en UDP no envía ningún paquete: solo le pide al sistema que elija la interfaz.
    192.0.2.1 es una dirección reservada para documentación (nunca se usa de verdad)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
    except OSError:
        return None


def escucha_en_red(ip: str, puerto: int, segundos: float = 0.5) -> bool:
    """¿El POS acepta conexiones por esa IP de la red? Se prueba desde la misma laptop (el
    firewall no interviene): si falla, el servidor se arrancó solo para 127.0.0.1."""
    try:
        with socket.create_connection((ip, puerto), timeout=segundos):
            return True
    except OSError:
        return False


def ips_de_la_red() -> list[str]:
    """IPv4 privadas de esta máquina (para decir qué dirección abrir en el celular), con la de
    la ruta principal primero. No sale a internet: solo pregunta al sistema."""
    ips: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    principal = _ip_principal()
    if principal:
        ips.add(principal)

    def util(texto: str) -> bool:
        ip = ipaddress.ip_address(texto)
        return ip.is_private and not ip.is_loopback and not ip.is_link_local

    return sorted(filter(util, ips), key=lambda ip: (ip != principal, ip))
