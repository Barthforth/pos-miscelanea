"""Impresión de tickets (fase 15): venta, corte, estado de cuenta y página de la impresora.

Imprimir nunca deshace ni detiene nada: si la impresora falla, la venta, el corte o el abono
ya quedaron guardados y solo se avisa.
"""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from pos.bitacora import anotar
from pos.deps import PermisoDenegado, avisar, requiere_dueno, sesion_dep, usuario_actual
from pos.dinero import a_texto
from pos.impresora import ErrorImpresora, Impresora
from pos.modelos import Cliente, Turno, Usuario, Venta
from pos.plantillas import PLANTILLAS
from pos.tickets import (
    guardar_textos,
    textos,
    ticket_corte,
    ticket_estado_cuenta,
    ticket_prueba,
    ticket_venta,
)

router = APIRouter()


def _redir(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _impresora(request: Request) -> Impresora:
    return request.app.state.impresora


def _zona(request: Request) -> str:
    return request.app.state.ajustes.zona_horaria


def imprimir_venta(
    request: Request, sesion: Session, v: Venta, abrir_cajon: bool = False
) -> str | None:
    """Imprime el ticket y cuenta la impresión. Devuelve el error, o None si salió."""
    imp = _impresora(request)
    if not imp.configurada:
        return imp.descripcion
    v.impresiones += 1  # antes de armar el ticket: de la segunda en adelante dice REIMPRESIÓN
    doc = ticket_venta(imp.documento(), sesion, v, _zona(request))
    doc.abrir_cajon = abrir_cajon
    try:
        imp.imprimir(doc)
    except ErrorImpresora as e:
        sesion.rollback()
        return str(e)
    sesion.commit()
    return None


def despues_de_cobrar(request: Request, sesion: Session, v: Venta) -> None:
    """Se llama con la venta ya cobrada y guardada. Imprime si así está configurado y abre el
    cajón si se pagó con efectivo; cualquier falla es solo un aviso."""
    imp = _impresora(request)
    nota = f"Ticket {v.id} por {a_texto(v.total_centavos)}"
    if not imp.configurada:
        anotar(request, nota)
        return
    cajon = imp.cajon and any(p.forma == "efectivo" for p in v.pagos)
    error = None
    if imp.automatica:
        error = imprimir_venta(request, sesion, v, abrir_cajon=cajon)
        nota += "; ticket impreso" if error is None else "; no se imprimió el ticket"
    elif cajon:
        try:
            imp.abrir_cajon()
        except ErrorImpresora as e:
            error = str(e)
    if error:
        avisar(request, f"La venta quedó cobrada, pero la impresora falló: {error}", "alerta")
    anotar(request, nota)


@router.post("/ventas/{venta_id}/imprimir")
def venta_imprimir(
    request: Request,
    venta_id: int,
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    v = sesion.get(Venta, venta_id)
    if v is None or v.estado not in ("pagada", "cancelada"):
        raise HTTPException(404, "Venta no encontrada")
    reimpresion = v.impresiones > 0
    error = imprimir_venta(request, sesion, v)
    if error:
        avisar(request, f"No se imprimió el ticket {venta_id}: {error}", "error")
    else:
        que = "Reimpresión" if reimpresion else "Impresión"
        avisar(request, f"{que} del ticket {venta_id} enviada a la impresora.")
    return _redir(f"/ventas/{venta_id}")


@router.post("/turnos/{turno_id}/imprimir")
def turno_imprimir(
    request: Request,
    turno_id: int,
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    t = sesion.get(Turno, turno_id)
    if t is None:
        raise HTTPException(404, "Turno no encontrado")
    # Mismo permiso que ver el corte: el cajero solo el que él cerró.
    if not u.es_dueno and not (t.estado == "cerrado" and t.cerrado_por_id == u.id):
        raise PermisoDenegado("Solo el dueño imprime los cortes de otros turnos.")
    imp = _impresora(request)
    try:
        if not imp.configurada:
            raise ErrorImpresora(imp.descripcion)
        imp.imprimir(ticket_corte(imp.documento(), sesion, t, _zona(request)))
        avisar(request, f"Corte del turno {t.id} enviado a la impresora.")
    except ErrorImpresora as e:
        avisar(request, f"No se imprimió el corte: {e}", "error")
    return _redir(f"/turnos/{turno_id}")


@router.post("/fiado/{cliente_id}/imprimir")
def fiado_imprimir(
    request: Request,
    cliente_id: int,
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    c = sesion.get(Cliente, cliente_id)
    if c is None:
        raise HTTPException(404, "Cliente no encontrado")
    imp = _impresora(request)
    ahora = datetime.now(UTC).replace(tzinfo=None)
    try:
        if not imp.configurada:
            raise ErrorImpresora(imp.descripcion)
        imp.imprimir(ticket_estado_cuenta(imp.documento(), sesion, c, _zona(request), ahora))
        avisar(request, f"Estado de cuenta de {c.nombre} enviado a la impresora.")
    except ErrorImpresora as e:
        avisar(request, f"No se imprimió el estado de cuenta: {e}", "error")
    return _redir(f"/fiado/{cliente_id}")


# --- Página de la impresora (solo dueño) -------------------------------------------------------


@router.get("/impresora", response_class=HTMLResponse)
def impresora(
    request: Request,
    _u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    encabezado, pie = textos(sesion)
    return PLANTILLAS.TemplateResponse(
        request,
        "impresora/impresora.html",
        {
            "imp": _impresora(request),
            "ajustes": request.app.state.ajustes,
            "encabezado": encabezado,
            "pie": pie,
        },
    )


@router.post("/impresora/prueba")
def impresora_prueba(
    request: Request,
    _u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    imp = _impresora(request)
    try:
        if not imp.configurada:
            raise ErrorImpresora(imp.descripcion)
        imp.imprimir(ticket_prueba(imp.documento(), sesion, imp.descripcion))
        avisar(request, "Prueba enviada. Revisa acentos, ñ, ancho y corte del papel.")
    except ErrorImpresora as e:
        avisar(request, f"La prueba no salió: {e}", "error")
    return _redir("/impresora")


@router.post("/impresora/cajon")
def impresora_cajon(request: Request, _u: Usuario = Depends(requiere_dueno)):
    imp = _impresora(request)
    try:
        if not imp.configurada:
            raise ErrorImpresora(imp.descripcion)
        imp.abrir_cajon()
        avisar(request, "Se mandó la señal para abrir el cajón.")
    except ErrorImpresora as e:
        avisar(request, f"No se abrió el cajón: {e}", "error")
    return _redir("/impresora")


@router.post("/impresora/textos")
def impresora_textos(
    request: Request,
    encabezado: str = Form(""),
    pie: str = Form(""),
    _u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    guardar_textos(sesion, encabezado, pie)
    sesion.commit()
    avisar(request, "Encabezado y pie del ticket guardados.")
    return _redir("/impresora")
