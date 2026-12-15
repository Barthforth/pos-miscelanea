"""Menú de navegación: una sola lista para la barra, el menú ☰ de la caja y el del celular.

Que una opción no salga en el menú **no** es lo que la protege: cada ruta revisa el rol.
"""

from dataclasses import dataclass

from starlette.requests import Request


@dataclass(frozen=True)
class Opcion:
    ruta: str
    nombre: str
    solo_dueno: bool = False
    en_barra: bool = False  # también fija en la barra de arriba (pantallas anchas)


MENU: tuple[tuple[str, tuple[Opcion, ...]], ...] = (
    (
        "Vender",
        (
            Opcion("/caja", "Caja", en_barra=True),
            Opcion("/turno", "Turno", en_barra=True),
            Opcion("/ventas", "Ventas", en_barra=True),
            Opcion("/fiado", "Fiado", en_barra=True),
        ),
    ),
    (
        "Productos",
        (
            Opcion("/catalogo", "Catálogo", en_barra=True),
            Opcion("/inventario", "Inventario", en_barra=True),
            Opcion("/compras", "Compras", solo_dueno=True),
            Opcion("/catalogo/importar", "Importar CSV", solo_dueno=True),
        ),
    ),
    (
        "Cuentas",
        (
            Opcion("/reportes", "Reportes", solo_dueno=True),
            Opcion("/fiscal", "Fiscal", solo_dueno=True),
            Opcion("/fiscal/global", "Factura global", solo_dueno=True),
            Opcion("/asistente", "Asistente"),
        ),
    ),
    (
        "Sistema",
        (
            Opcion("/usuarios", "Usuarios", solo_dueno=True),
            Opcion("/bascula", "Báscula", solo_dueno=True),
            Opcion("/impresora", "Impresora", solo_dueno=True),
            Opcion("/bitacora", "Bitácora", solo_dueno=True),
            Opcion("/respaldos", "Respaldos", solo_dueno=True),
            Opcion("/piloto", "Piloto", solo_dueno=True),
            Opcion("/m", "Vista del celular", solo_dueno=True),
        ),
    ),
)


def ruta_activa(ruta: str) -> str | None:
    """La opción más específica que contiene a `ruta` (/catalogo/importar gana a /catalogo)."""
    rutas = [o.ruta for _, opciones in MENU for o in opciones]
    contienen = [r for r in rutas if ruta == r or ruta.startswith(r + "/")]
    return max(contienen, key=len, default=None)


def menu_de(request: Request) -> dict:
    """Grupos visibles para el usuario de la sesión, los fijos de la barra y cuál está activa."""
    usuario = getattr(request.state, "usuario", None)
    es_dueno = bool(usuario and usuario.es_dueno)
    grupos = [
        (titulo, visibles)
        for titulo, opciones in MENU
        if (visibles := [o for o in opciones if es_dueno or not o.solo_dueno])
    ]
    return {
        "grupos": grupos,
        "barra": [o for _, opciones in grupos for o in opciones if o.en_barra],
        "activa": ruta_activa(request.url.path),
    }
