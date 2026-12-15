"""Pantalla del asistente. Preguntar no cambia nada; agregar al ticket solo pasa cuando el
usuario confirma la propuesta (y con las mismas validaciones de la caja)."""

from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from pos.asistente import MAX_PREGUNTA, ErrorAsistente, preguntar
from pos.asistente_herramientas import Contexto
from pos.bitacora import anotar
from pos.deps import avisar, sesion_dep, usuario_actual
from pos.modelos import Producto, Usuario
from pos.plantillas import PLANTILLAS
from pos.ventas import ErrorVenta, agregar_producto, venta_abierta

router = APIRouter()

EJEMPLOS_DUENO = [
    "¿Cuánto vendí hoy?",
    "¿Qué productos se están acabando?",
    "¿Qué se vendió más esta semana?",
    "Explícame el IVA de este mes",
    "¿Tengo factura global pendiente?",
    "Agrega 2 refrescos y medio kilo de jitomate",
]
EJEMPLOS_CAJERO = [
    "¿Cuánto cuesta el jabón?",
    "¿Hay huevo?",
    "Agrega 2 refrescos y medio kilo de jitomate",
]


def _contexto(request: Request, sesion: Session, u: Usuario) -> Contexto:
    zona = request.app.state.ajustes.zona_horaria
    return Contexto(sesion, u, zona, datetime.now(ZoneInfo(zona)))


def _pantalla(request: Request, u: Usuario, status_code: int = 200, **extra):
    cliente = request.app.state.asistente
    if "estado" not in extra:
        extra["estado"] = cliente.estado() if hasattr(cliente, "estado") else (True, "Listo.")
    return PLANTILLAS.TemplateResponse(
        request,
        "asistente/asistente.html",
        {
            "ejemplos": EJEMPLOS_DUENO if u.es_dueno else EJEMPLOS_CAJERO,
            "max_pregunta": MAX_PREGUNTA,
            "pregunta": "",
            "respuesta": None,
            "error": None,
            **extra,
        },
        status_code,
    )


@router.get("/asistente", response_class=HTMLResponse)
def asistente(request: Request, u: Usuario = Depends(usuario_actual)):
    return _pantalla(request, u)


@router.post("/asistente", response_class=HTMLResponse)
def asistente_preguntar(
    request: Request,
    pregunta: str = Form(""),
    ejemplo: str = Form(""),
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    pregunta = ejemplo or pregunta
    anotar(request, (pregunta or "")[:MAX_PREGUNTA])
    try:
        r = preguntar(request.app.state.asistente, _contexto(request, sesion, u), pregunta)
    except ErrorAsistente as e:
        return _pantalla(request, u, 503, pregunta=pregunta, error=str(e), estado=(False, str(e)))
    finally:
        sesion.rollback()  # las preguntas nunca guardan nada
    return _pantalla(request, u, pregunta=pregunta, respuesta=r, estado=(True, ""))


@router.post("/asistente/agregar")
def asistente_agregar(
    request: Request,
    producto_id: list[str] = Form([]),
    cantidad: list[str] = Form([]),
    incluir: list[str] = Form([]),
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    """Confirmación del usuario: agrega al ticket abierto los renglones marcados."""
    marcados = {int(i) for i in incluir if i.isdigit()}
    venta = venta_abierta(sesion, u)
    agregados = 0
    try:
        for i, (pid, cant) in enumerate(zip(producto_id, cantidad, strict=False)):
            if i not in marcados or not pid.isdigit():
                continue
            p = sesion.get(Producto, int(pid))
            if p is None or not p.activo:
                raise ErrorVenta("Un producto de la propuesta ya no está disponible.")
            agregar_producto(sesion, venta, p, cant or None)
            agregados += 1
        if not agregados:
            raise ErrorVenta("No marcaste ningún renglón.")
        sesion.commit()
    except ErrorVenta as e:
        sesion.rollback()
        avisar(request, f"No se agregó nada: {e}", "error")
        return RedirectResponse("/caja", status_code=303)
    avisar(request, f"Se agregaron {agregados} renglón(es) al ticket. Revísalo antes de cobrar.")
    return RedirectResponse("/caja", status_code=303)
