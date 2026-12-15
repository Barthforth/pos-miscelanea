"""Sección móvil (`/m`): consulta desde el celular en la red local. **Solo lectura.**

Aquí no hay ningún POST que cambie datos; el middleware de `pos.red` además bloquea al
celular todo lo que no sea esta sección. Solo entran dueños (ventas y reportes son del dueño).
"""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from pos import __version__
from pos.bitacora import anotar
from pos.deps import NoAutenticado, PermisoDenegado, sesion_dep, usuario_actual
from pos.factura_global import config_global, pendientes
from pos.fiado import total_por_cobrar
from pos.inventario import contar_por_acabarse, listar
from pos.modelos import Usuario, Venta
from pos.plantillas import PLANTILLAS
from pos.red import es_remoto
from pos.reportes import (
    ErrorReporte,
    Periodo,
    periodo,
    periodos_rapidos,
    total_utilidad,
    utilidad_por_producto,
    ventas_por_dia,
)
from pos.turnos import calcular_corte, turno_abierto
from pos.usuarios import ErrorUsuario, autenticar_movil
from pos.ventas import FORMAS_PAGO, resumir, ventas_del_dia

router = APIRouter()

MAX_PRODUCTOS = 100
TOP_PRODUCTOS = 10


def dueno_movil(request: Request, u: Usuario = Depends(usuario_actual)) -> Usuario:
    # Desde el celular solo vale una sesión abierta con contraseña (no una cookie de la caja).
    if es_remoto(request) and not request.session.get("movil"):
        request.session.clear()
        raise NoAutenticado()
    if not u.es_dueno:
        raise PermisoDenegado("La consulta desde el celular es solo para el dueño.")
    return u


def _zona(request: Request) -> str:
    return request.app.state.ajustes.zona_horaria


def _ahora(request: Request) -> datetime:
    return datetime.now(ZoneInfo(_zona(request)))


def _render(request: Request, plantilla: str, seccion: str, status_code: int = 200, **ctx):
    return PLANTILLAS.TemplateResponse(
        request, f"movil/{plantilla}", {"seccion": seccion, **ctx}, status_code
    )


# --- Entrar ---------------------------------------------------------------------------------


def _siguiente_movil(siguiente: str | None) -> str:
    if siguiente and (siguiente == "/m" or siguiente.startswith("/m/")) and "//" not in siguiente:
        return siguiente
    return "/m"


@router.get("/m/entrar", response_class=HTMLResponse)
def entrar_form(request: Request, siguiente: str = ""):
    return _render(request, "entrar.html", "", siguiente=siguiente, error=None, nombre="")


@router.post("/m/entrar", response_class=HTMLResponse)
def entrar(
    request: Request,
    nombre: str = Form(""),
    contrasena: str = Form(""),
    siguiente: str = Form(""),
    sesion: Session = Depends(sesion_dep),
):
    try:
        u = autenticar_movil(sesion, nombre, contrasena, request.app.state.bloqueos)
    except ErrorUsuario as e:
        anotar(request, f"«{(nombre or '').strip()[:40]}»: {e}")
        return _render(
            request, "entrar.html", "", 401, siguiente=siguiente, error=str(e), nombre=nombre
        )
    request.session.clear()  # evita fijación de sesión
    request.session["uid"] = u.id
    request.session["movil"] = True
    anotar(request, u.nombre)
    return RedirectResponse(_siguiente_movil(siguiente), status_code=303)


# --- Hoy ------------------------------------------------------------------------------------


@router.get("/m", response_class=HTMLResponse)
def hoy(request: Request, u: Usuario = Depends(dueno_movil), sesion: Session = Depends(sesion_dep)):
    zona = _zona(request)
    ahora = _ahora(request)
    ventas = ventas_del_dia(sesion, ahora.date(), zona)
    turno = turno_abierto(sesion)
    globales = [p for p in pendientes(sesion, config_global(sesion), ahora, zona) if p.cerrado]
    return _render(
        request,
        "hoy.html",
        "hoy",
        ahora=ahora,
        r=resumir(ventas),
        ultimas=ventas[:10],
        turno=turno,
        corte=calcular_corte(sesion, turno) if turno else None,
        por_acabarse=contar_por_acabarse(sesion),
        globales=globales,
        formas=FORMAS_PAGO,
        fiado_por_cobrar=total_por_cobrar(sesion),
    )


# --- Ventas ---------------------------------------------------------------------------------


@router.get("/m/ventas", response_class=HTMLResponse)
def ventas(
    request: Request,
    dia: str = "",
    u: Usuario = Depends(dueno_movil),
    sesion: Session = Depends(sesion_dep),
):
    hoy_ = _ahora(request).date()
    try:
        fecha = min(date.fromisoformat(dia), hoy_) if dia else hoy_
    except ValueError:
        fecha = hoy_
    lista = ventas_del_dia(sesion, fecha, _zona(request))
    return _render(
        request,
        "ventas.html",
        "ventas",
        ventas=lista,
        r=resumir(lista),
        fecha=fecha,
        hoy=hoy_,
        anterior=fecha - timedelta(days=1),
        siguiente=fecha + timedelta(days=1) if fecha < hoy_ else None,
        formas=FORMAS_PAGO,
    )


@router.get("/m/ventas/{venta_id}", response_class=HTMLResponse)
def ticket(
    request: Request,
    venta_id: int,
    u: Usuario = Depends(dueno_movil),
    sesion: Session = Depends(sesion_dep),
):
    v = sesion.get(Venta, venta_id)
    if v is None or v.estado not in ("pagada", "cancelada"):
        raise HTTPException(404, "Venta no encontrada")
    return _render(request, "ticket.html", "ventas", v=v, formas=FORMAS_PAGO)


# --- Inventario -----------------------------------------------------------------------------


@router.get("/m/inventario", response_class=HTMLResponse)
def inventario(
    request: Request,
    q: str = "",
    u: Usuario = Depends(dueno_movil),
    sesion: Session = Depends(sesion_dep),
):
    q = q.strip()[:60]
    # Sin búsqueda se muestra lo que está por acabarse (lo más útil desde el celular).
    productos = listar(sesion, q) if q else listar(sesion, filtro="acabarse")
    return _render(
        request,
        "inventario.html",
        "inventario",
        q=q,
        productos=productos[:MAX_PRODUCTOS],
        mas=len(productos) > MAX_PRODUCTOS,
    )


# --- Reportes -------------------------------------------------------------------------------


@router.get("/m/reportes", response_class=HTMLResponse)
def reportes(
    request: Request,
    desde: str = "",
    hasta: str = "",
    u: Usuario = Depends(dueno_movil),
    sesion: Session = Depends(sesion_dep),
):
    hoy_ = _ahora(request).date()
    rapidos = periodos_rapidos(hoy_)
    p: Periodo = rapidos["Hoy"]
    error = None
    if desde or hasta:
        try:
            d = date.fromisoformat(desde) if desde else hoy_
            h = date.fromisoformat(hasta) if hasta else hoy_
            p = periodo(d, h)
        except ErrorReporte as e:
            error = str(e)
        except ValueError:
            error = "Fecha inválida."
    zona = _zona(request)
    dias, total = ventas_por_dia(sesion, p, zona)
    productos = utilidad_por_producto(sesion, p, zona, "venta")
    return _render(
        request,
        "reportes.html",
        "reportes",
        p=p,
        error=error,
        rapidos=rapidos,
        dias=list(reversed(dias)),
        total=total,
        top=productos[:TOP_PRODUCTOS],
        utilidad=total_utilidad(productos),
        hoy=hoy_,
    )


# --- PWA ------------------------------------------------------------------------------------


@router.get("/m/sin-conexion", response_class=HTMLResponse)
def sin_conexion(request: Request):
    """Página que el service worker guarda para mostrarla cuando no hay conexión con la caja.
    No lleva datos: no requiere sesión."""
    return _render(request, "sin_conexion.html", "")


@router.get("/manifest.webmanifest")
def manifest() -> Response:
    contenido = PLANTILLAS.get_template("movil/manifest.webmanifest").render()
    return Response(contenido, media_type="application/manifest+json")


@router.get("/sw.js")
def service_worker() -> Response:
    contenido = PLANTILLAS.get_template("movil/sw.js").render(version=__version__)
    return Response(
        contenido,
        media_type="text/javascript",
        headers={"Cache-Control": "no-cache"},
    )
