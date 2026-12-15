"""Pantallas de reportes (solo el dueño)."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from pos.deps import requiere_dueno, sesion_dep
from pos.modelos import CAUSAS_MERMA, Usuario
from pos.plantillas import PLANTILLAS
from pos.reportes import (
    ORDENES,
    ErrorReporte,
    Periodo,
    mermas,
    periodo,
    periodos_rapidos,
    por_categoria,
    sin_movimiento,
    total_utilidad,
    utilidad_csv,
    utilidad_por_producto,
    valor_merma,
    ventas_por_dia,
)
from pos.ventas import FORMAS_PAGO

router = APIRouter(prefix="/reportes")


def _hoy(request: Request) -> date:
    return datetime.now(ZoneInfo(request.app.state.ajustes.zona_horaria)).date()


def _periodo(request: Request, desde: str, hasta: str) -> tuple[Periodo, str | None]:
    """Periodo pedido; si es inválido, el mes en curso y el mensaje de error."""
    hoy = _hoy(request)
    por_omision = periodos_rapidos(hoy)["Este mes"]
    if not desde and not hasta:
        return por_omision, None
    try:
        d = date.fromisoformat(desde) if desde else por_omision.desde
        h = date.fromisoformat(hasta) if hasta else hoy
        return periodo(d, h), None
    except ValueError as e:  # ErrorReporte también es ValueError
        msg = str(e) if isinstance(e, ErrorReporte) else "Fecha inválida."
        return por_omision, msg


def _contexto(request: Request, p: Periodo, error: str | None, **extra) -> dict:
    return {
        "p": p,
        "error": error,
        "rapidos": periodos_rapidos(_hoy(request)),
        "hoy": _hoy(request),
        **extra,
    }


@router.get("")
def reportes_inicio(u: Usuario = Depends(requiere_dueno)):
    return RedirectResponse("/reportes/ventas", status_code=303)


@router.get("/ventas", response_class=HTMLResponse)
def rep_ventas(
    request: Request,
    desde: str = "",
    hasta: str = "",
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    p, error = _periodo(request, desde, hasta)
    dias, total = ventas_por_dia(sesion, p, request.app.state.ajustes.zona_horaria)
    return PLANTILLAS.TemplateResponse(
        request,
        "reportes/ventas.html",
        _contexto(request, p, error, dias=dias, total=total, formas=FORMAS_PAGO),
    )


@router.get("/productos", response_class=HTMLResponse)
def rep_productos(
    request: Request,
    desde: str = "",
    hasta: str = "",
    orden: str = "venta",
    vista: str = "producto",
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    p, error = _periodo(request, desde, hasta)
    filas = utilidad_por_producto(sesion, p, request.app.state.ajustes.zona_horaria, orden)
    return PLANTILLAS.TemplateResponse(
        request,
        "reportes/productos.html",
        _contexto(
            request,
            p,
            error,
            filas=por_categoria(filas) if vista == "categoria" else filas,
            total=total_utilidad(filas),
            orden=orden if orden in ORDENES else "venta",
            ordenes=ORDENES,
            vista=vista,
        ),
    )


@router.get("/productos.csv")
def rep_productos_csv(
    request: Request,
    desde: str = "",
    hasta: str = "",
    orden: str = "venta",
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    p, _ = _periodo(request, desde, hasta)
    filas = utilidad_por_producto(sesion, p, request.app.state.ajustes.zona_horaria, orden)
    nombre = f"utilidad_{p.desde.isoformat()}_{p.hasta.isoformat()}.csv"
    return Response(
        utilidad_csv(filas),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{nombre}"'},
    )


@router.get("/sin-movimiento", response_class=HTMLResponse)
def rep_sin_movimiento(
    request: Request,
    dias: int = 30,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    error = None
    try:
        filas = sin_movimiento(sesion, dias)
    except ErrorReporte as e:
        error, dias = str(e), 30
        filas = sin_movimiento(sesion, dias)
    return PLANTILLAS.TemplateResponse(
        request,
        "reportes/sin_movimiento.html",
        {
            "filas": filas,
            "dias": dias,
            "error": error,
            "valor_total": sum(f.valor for f in filas),
        },
    )


@router.get("/mermas", response_class=HTMLResponse)
def rep_mermas(
    request: Request,
    desde: str = "",
    hasta: str = "",
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    p, error = _periodo(request, desde, hasta)
    r = mermas(sesion, p, request.app.state.ajustes.zona_horaria)
    return PLANTILLAS.TemplateResponse(
        request,
        "reportes/mermas.html",
        _contexto(request, p, error, r=r, causas=CAUSAS_MERMA, valor=valor_merma),
    )
