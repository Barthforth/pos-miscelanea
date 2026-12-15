"""Cabeceras de seguridad para todas las respuestas (fase 13).

- La página no se puede meter en un marco de otro sitio (clickjacking).
- El navegador no adivina tipos de archivo.
- Solo se cargan scripts, estilos e imágenes de la propia app (CSP). Las plantillas usan
  `<script>` y `style=` en línea, por eso se permite 'unsafe-inline'; no hay nada externo.
- Las páginas con datos no se guardan en caché del navegador (ventas, fiscal, fiado).
"""

from fastapi import Request
from starlette.responses import Response

CSP = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self' 'unsafe-inline'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "connect-src 'self'",
        "manifest-src 'self'",
        "worker-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ]
)

# Lo que el celular guarda para funcionar sin conexión (no lleva datos).
SIN_NO_STORE = ("/manifest.webmanifest", "/sw.js", "/m/sin-conexion")

CABECERAS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


async def cabeceras_seguridad(request: Request, call_next) -> Response:
    respuesta = await call_next(request)
    for k, v in CABECERAS.items():
        respuesta.headers.setdefault(k, v)
    ruta = request.url.path
    if not (ruta.startswith("/static/") or ruta in SIN_NO_STORE):
        respuesta.headers.setdefault("Cache-Control", "no-store")
    return respuesta
