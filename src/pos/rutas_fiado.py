"""Pantallas de fiado (fase 12): clientes, estado de cuenta y abonos."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from pos.deps import avisar, requiere_dueno, sesion_dep, usuario_actual
from pos.dinero import a_texto, de_texto
from pos.fiado import (
    FORMAS_ABONO,
    CuentaCliente,
    ErrorFiado,
    anular_abono,
    crear_cliente,
    cuentas,
    editar_cliente,
    estado_de_cuenta,
    pendiente_de,
    registrar_abono,
    saldo,
    tickets_pendientes,
    total_por_cobrar,
)
from pos.modelos import AbonoFiado, Cliente, Usuario
from pos.plantillas import PLANTILLAS
from pos.usuarios import ErrorUsuario, dueno_por_pin

router = APIRouter()


def _redir(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _monto(texto: str, que: str, obligatorio: bool = True) -> int | None:
    texto = (texto or "").strip()
    if not texto:
        if obligatorio:
            raise ErrorFiado(f"Escribe {que}.")
        return None
    try:
        return de_texto(texto)
    except ValueError as e:
        raise ErrorFiado(f"{que.capitalize()}: {e}") from e


def _cliente(sesion: Session, cliente_id: int) -> Cliente:
    c = sesion.get(Cliente, cliente_id)
    if c is None:
        raise HTTPException(404, "Cliente no encontrado")
    return c


@router.get("/fiado", response_class=HTMLResponse)
def lista(
    request: Request,
    q: str = "",
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    return PLANTILLAS.TemplateResponse(
        request,
        "fiado/lista.html",
        {
            "cuentas": cuentas(sesion, q, solo_activos=not u.es_dueno),
            "q": q,
            "total": total_por_cobrar(sesion),
        },
    )


@router.post("/fiado/clientes")
def nuevo(
    request: Request,
    nombre: str = Form(""),
    limite: str = Form(""),
    telefono: str = Form(""),
    notas: str = Form(""),
    _u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    try:
        c = crear_cliente(sesion, nombre, _monto(limite, "el límite de fiado"), telefono, notas)
        sesion.commit()
    except ErrorFiado as e:
        sesion.rollback()
        avisar(request, str(e), "error")
        return _redir("/fiado")
    avisar(request, f"Cliente «{c.nombre}» dado de alta con límite {a_texto(c.limite_centavos)}.")
    return _redir(f"/fiado/{c.id}")


@router.get("/fiado/{cliente_id}", response_class=HTMLResponse)
def cliente(
    request: Request,
    cliente_id: int,
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    c = _cliente(sesion, cliente_id)
    pendientes = tickets_pendientes(sesion, c)
    return PLANTILLAS.TemplateResponse(
        request,
        "fiado/cliente.html",
        {
            "cuenta": CuentaCliente(c, saldo(sesion, c)),
            "movimientos": estado_de_cuenta(sesion, c),
            "pendientes": [(v, pendiente_de(v)) for v in pendientes],
            "formas": FORMAS_ABONO,
        },
    )


@router.post("/fiado/{cliente_id}/abono")
def abonar(
    request: Request,
    cliente_id: int,
    monto: str = Form(""),
    forma: str = Form("efectivo"),
    recibido: str = Form(""),
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    c = _cliente(sesion, cliente_id)
    try:
        r = registrar_abono(
            sesion,
            c,
            u,
            _monto(monto, "cuánto abona"),
            forma,
            _monto(recibido, "lo recibido", obligatorio=False),
        )
        sesion.commit()
    except ErrorFiado as e:
        sesion.rollback()
        avisar(request, str(e), "error")
        return _redir(f"/fiado/{cliente_id}")
    texto = f"Abono de {a_texto(r.abono.monto_centavos)} registrado."
    if r.abono.cambio_centavos:
        texto += f" Cambio: {a_texto(r.abono.cambio_centavos)}."
    texto += f" Ahora debe {a_texto(r.saldo)}."
    if r.liquidados:
        texto += f" Tickets liquidados: {', '.join('#' + str(v.id) for v in r.liquidados)}."
    avisar(request, texto)
    return _redir(f"/fiado/{cliente_id}")


@router.post("/fiado/{cliente_id}/editar")
def editar(
    request: Request,
    cliente_id: int,
    nombre: str = Form(""),
    limite: str = Form(""),
    telefono: str = Form(""),
    notas: str = Form(""),
    activo: str = Form(""),
    _u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    c = _cliente(sesion, cliente_id)
    try:
        editar_cliente(
            sesion, c, nombre, _monto(limite, "el límite de fiado"), telefono, notas, bool(activo)
        )
        sesion.commit()
        avisar(request, "Datos del cliente guardados.")
    except ErrorFiado as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir(f"/fiado/{cliente_id}")


@router.post("/fiado/abonos/{abono_id}/anular")
def anular(
    request: Request,
    abono_id: int,
    pin_dueno: str = Form(""),
    motivo: str = Form(""),
    _u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    a = sesion.get(AbonoFiado, abono_id)
    if a is None:
        raise HTTPException(404, "Abono no encontrado")
    try:
        dueno = dueno_por_pin(sesion, pin_dueno, request.app.state.bloqueos)
        anular_abono(sesion, a, dueno, motivo)
        sesion.commit()
        avisar(request, f"Abono de {a_texto(a.monto_centavos)} anulado (autorizó {dueno.nombre}).")
    except (ErrorUsuario, ErrorFiado) as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir(f"/fiado/{a.cliente_id}")
