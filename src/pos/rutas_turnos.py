"""Pantallas del turno de caja: abrir, entradas y retiros, corte e historial.

Corte «a ciegas»: el cajero cuenta y captura sin ver cuánto debería haber; la diferencia se
muestra después de cerrar. El dueño sí ve el esperado en todo momento.
"""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from pos.deps import PermisoDenegado, avisar, requiere_dueno, sesion_dep, usuario_actual
from pos.dinero import de_texto
from pos.modelos import TIPOS_MOVIMIENTO_CAJA, Turno, Usuario
from pos.plantillas import PLANTILLAS
from pos.turnos import (
    ErrorTurno,
    abrir_turno,
    calcular_corte,
    cerrar_turno,
    listar_turnos,
    registrar_movimiento_caja,
    turno_abierto,
    ventas_del_turno,
)
from pos.ventas import FORMAS_PAGO, en_espera

router = APIRouter()


def _redir(url: str = "/turno") -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _monto(texto: str, obligatorio: bool = True) -> int | None:
    texto = (texto or "").strip()
    if not texto:
        if obligatorio:
            raise ErrorTurno("Captura el monto.")
        return None
    try:
        return de_texto(texto)
    except ValueError as e:
        raise ErrorTurno(str(e)) from e


@router.get("/turno", response_class=HTMLResponse)
def turno_actual(
    request: Request, u: Usuario = Depends(usuario_actual), sesion: Session = Depends(sesion_dep)
):
    t = turno_abierto(sesion)
    return PLANTILLAS.TemplateResponse(
        request,
        "turnos/actual.html",
        {
            "t": t,
            "c": calcular_corte(sesion, t) if t else None,
            "espera": en_espera(sesion) if t else [],
            "tipos": TIPOS_MOVIMIENTO_CAJA,
            "formas": FORMAS_PAGO,
        },
    )


@router.post("/turno/abrir")
def turno_abrir(
    request: Request,
    fondo: str = Form(""),
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    try:
        abrir_turno(sesion, u, _monto(fondo, obligatorio=False) or 0)
        sesion.commit()
        avisar(request, "Turno abierto.")
        return _redir("/caja")
    except ErrorTurno as e:
        sesion.rollback()
        avisar(request, str(e), "error")
        return _redir()


@router.post("/turno/movimiento")
def turno_movimiento(
    request: Request,
    tipo: str = Form(""),
    monto: str = Form(""),
    motivo: str = Form(""),
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    try:
        m = registrar_movimiento_caja(sesion, u, tipo, _monto(monto), motivo)
        sesion.commit()
        avisar(request, f"{TIPOS_MOVIMIENTO_CAJA[m.tipo]} registrado.")
    except ErrorTurno as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir()


@router.post("/turno/cerrar")
def turno_cerrar(
    request: Request,
    efectivo: str = Form(""),
    terminal: str = Form(""),
    notas: str = Form(""),
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    try:
        t = cerrar_turno(sesion, u, _monto(efectivo), _monto(terminal, obligatorio=False), notas)
        sesion.commit()
    except ErrorTurno as e:
        sesion.rollback()
        avisar(request, str(e), "error")
        return _redir()
    avisar(request, "Turno cerrado.")
    return _redir(f"/turnos/{t.id}")


@router.get("/turnos", response_class=HTMLResponse)
def turnos_historial(
    request: Request, u: Usuario = Depends(requiere_dueno), sesion: Session = Depends(sesion_dep)
):
    return PLANTILLAS.TemplateResponse(
        request, "turnos/lista.html", {"turnos": listar_turnos(sesion)}
    )


@router.get("/turnos/{turno_id}", response_class=HTMLResponse)
def turno_detalle(
    request: Request,
    turno_id: int,
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    t = sesion.get(Turno, turno_id)
    if t is None:
        raise HTTPException(404, "Turno no encontrado")
    # El cajero solo ve el corte que él mismo cerró; el dueño ve todos.
    if not u.es_dueno and not (t.estado == "cerrado" and t.cerrado_por_id == u.id):
        raise PermisoDenegado("Solo el dueño consulta los cortes de otros turnos.")
    if t.estado == "abierto":
        return _redir()
    return PLANTILLAS.TemplateResponse(
        request,
        "turnos/detalle.html",
        {
            "t": t,
            "c": calcular_corte(sesion, t),
            "ventas": ventas_del_turno(sesion, t) if u.es_dueno else [],
            "tipos": TIPOS_MOVIMIENTO_CAJA,
            "formas": FORMAS_PAGO,
        },
    )
