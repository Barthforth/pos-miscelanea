"""Aplicación FastAPI.

Arranque en desarrollo:
    uv run uvicorn pos.main:crear_app --factory --reload
"""

from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from pos import __version__
from pos.asistente import ClienteOllama, ErrorAsistente
from pos.bascula import ErrorBascula, SinBascula, crear_bascula
from pos.bitacora import anotar, middleware_bitacora
from pos.config import Ajustes
from pos.db import crear_engine, crear_fabrica_sesiones, estado_db
from pos.deps import NoAutenticado, PermisoDenegado, usuario_actual
from pos.factura_global import config_global, pendientes
from pos.facturador import crear_facturador
from pos.impresora import crear_impresora
from pos.inventario import contar_por_acabarse
from pos.modelos import Usuario
from pos.plantillas import PLANTILLAS
from pos.red import es_remoto, solo_lectura_remota
from pos.rutas_asistente import router as router_asistente
from pos.rutas_bascula import router as router_bascula
from pos.rutas_caja import router as router_caja
from pos.rutas_catalogo import router as router_catalogo
from pos.rutas_factura_global import router as router_factura_global
from pos.rutas_fiado import router as router_fiado
from pos.rutas_fiscal import router as router_fiscal
from pos.rutas_impresora import router as router_impresora
from pos.rutas_inventario import router as router_inventario
from pos.rutas_movil import router as router_movil
from pos.rutas_piloto import router as router_piloto
from pos.rutas_reportes import router as router_reportes
from pos.rutas_seguridad import estado_respaldos
from pos.rutas_seguridad import router as router_seguridad
from pos.rutas_turnos import router as router_turnos
from pos.rutas_usuarios import router as router_usuarios
from pos.seguridad import cabeceras_seguridad
from pos.turnos import turno_abierto
from pos.usuarios import Bloqueos


class SinAsistente:
    """Se usa si la configuración de Ollama no es válida (p. ej. una dirección externa)."""

    def __init__(self, motivo: str):
        self.motivo = motivo

    def estado(self) -> tuple[bool, str]:
        return False, self.motivo

    def chat(self, mensajes: list[dict], herramientas: list[dict]) -> dict:
        raise ErrorAsistente(self.motivo)


def _es_api(request: Request) -> bool:
    return request.url.path.startswith("/api/")


def crear_app(ajustes: Ajustes | None = None) -> FastAPI:
    ajustes = ajustes or Ajustes()
    ajustes.data_dir.mkdir(parents=True, exist_ok=True)

    engine = crear_engine(ajustes.url_db)
    PLANTILLAS.env.globals["zona_horaria"] = ajustes.zona_horaria

    # La documentación automática de la API solo en desarrollo: en la tienda no hace falta
    # y describe todas las rutas a quien la pida.
    docs = ajustes.entorno == "dev"
    app = FastAPI(
        title="POS Miscelánea",
        version=__version__,
        docs_url="/docs" if docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.ajustes = ajustes
    app.state.engine = engine
    app.state.sesiones = crear_fabrica_sesiones(engine)
    app.state.bloqueos = Bloqueos()
    # Timbrado de la factura global (fase 16). Sin configurar = sin conexión.
    app.state.facturador = crear_facturador(ajustes)
    # Asistente con Ollama local (fase 10). Si no está, el POS sigue funcionando igual.
    try:
        app.state.asistente = ClienteOllama(
            ajustes.ollama_url, ajustes.ollama_modelo, ajustes.ollama_segundos
        )
    except ErrorAsistente as e:
        app.state.asistente = SinAsistente(str(e))
    # Báscula (fase 11). Si la configuración está mal, se avisa y se pesa a mano.
    try:
        app.state.bascula = crear_bascula(
            ajustes.bascula_puerto,
            ajustes.bascula_baudios,
            ajustes.bascula_formato,
            ajustes.bascula_comando,
            ajustes.bascula_unidad,
            ajustes.bascula_segundos,
        )
    except ErrorBascula as e:
        app.state.bascula = SinBascula()
        app.state.bascula.descripcion = f"La configuración de la báscula no es válida: {e}"
    # Impresora de tickets (fase 15). Si la configuración está mal, se avisa y no se imprime.
    app.state.impresora = crear_impresora(ajustes)

    # Orden de los middleware (el último que se agrega es el más externo):
    # cabeceras de seguridad > solo lectura del celular > sesión > bitácora > rutas.
    # La bitácora va dentro de la sesión para saber quién era y quién quedó.
    app.middleware("http")(middleware_bitacora)
    app.add_middleware(
        SessionMiddleware,
        secret_key=ajustes.secreto_sesion(),
        session_cookie="pos_sesion",
        max_age=ajustes.minutos_sesion * 60,
        same_site="strict",
        # Sin TLS la cookie viaja en claro por el Wi-Fi; con HTTPS (deploy/tls/) se marca segura.
        https_only=ajustes.cookie_segura,
    )
    # El celular (cualquier IP que no sea la laptop) solo ve la sección móvil, sin cambios.
    app.middleware("http")(solo_lectura_remota)
    app.middleware("http")(cabeceras_seguridad)
    app.mount(
        "/static",
        StaticFiles(directory=Path(__file__).parent / "web" / "static"),
        name="static",
    )

    @app.exception_handler(NoAutenticado)
    async def _no_autenticado(request: Request, _exc: NoAutenticado):
        anotar(request, "Sin sesión iniciada", "rechazado")
        if _es_api(request):
            return JSONResponse({"errores": ["Inicia sesión."]}, status_code=401)
        siguiente = quote(request.url.path, safe="/")
        movil = es_remoto(request) or request.url.path.startswith("/m")
        destino = "/m/entrar" if movil else "/entrar"
        return RedirectResponse(f"{destino}?siguiente={siguiente}", status_code=303)

    @app.exception_handler(PermisoDenegado)
    async def _permiso(request: Request, exc: PermisoDenegado):
        if _es_api(request):
            return JSONResponse({"errores": [exc.mensaje]}, status_code=403)
        return PLANTILLAS.TemplateResponse(
            request, "prohibido.html", {"mensaje": exc.mensaje}, status_code=403
        )

    @app.get("/salud")
    def salud() -> dict:
        return {
            "estado": "ok",
            "version": __version__,
            "entorno": ajustes.entorno,
            **estado_db(engine),
        }

    @app.get("/", response_class=HTMLResponse)
    def inicio(request: Request, u: Usuario = Depends(usuario_actual)):
        with app.state.sesiones() as s:
            por_acabarse = contar_por_acabarse(s)
            hay_turno = turno_abierto(s) is not None
            globales = []
            if u.es_dueno:
                ahora = datetime.now(ZoneInfo(ajustes.zona_horaria))
                globales = [
                    p
                    for p in pendientes(s, config_global(s), ahora, ajustes.zona_horaria)
                    if p.cerrado
                ]
        return PLANTILLAS.TemplateResponse(
            request,
            "inicio.html",
            {
                "version": __version__,
                "db": estado_db(engine),
                "por_acabarse": por_acabarse,
                "hay_turno": hay_turno,
                "globales": globales,
                "respaldo": estado_respaldos(request) if u.es_dueno else None,
            },
        )

    app.include_router(router_usuarios)
    app.include_router(router_movil)
    app.include_router(router_caja)
    app.include_router(router_fiado)
    app.include_router(router_asistente)
    app.include_router(router_bascula)
    app.include_router(router_impresora)
    app.include_router(router_catalogo)
    app.include_router(router_factura_global)
    app.include_router(router_fiscal)  # antes de inventario: /compras/notas vs /compras/{id}
    app.include_router(router_inventario)
    app.include_router(router_turnos)
    app.include_router(router_reportes)
    app.include_router(router_seguridad)
    app.include_router(router_piloto)
    return app
