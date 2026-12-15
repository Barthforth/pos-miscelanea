"""Pantallas de caja (venta), cobro, comprobante y ventas del día."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from pos.deps import avisar, sesion_dep, usuario_actual
from pos.dinero import de_texto
from pos.fiado import cuentas, saldo
from pos.modelos import Cliente, Producto, Usuario, Venta
from pos.plantillas import PLANTILLAS
from pos.rutas_impresora import despues_de_cobrar
from pos.turnos import turno_abierto
from pos.usuarios import ErrorUsuario, dueno_por_pin
from pos.ventas import (
    FORMAS_PAGO,
    ErrorVenta,
    agregar_por_entrada,
    agregar_producto,
    cambiar_cantidad,
    cancelar_venta,
    cobrar,
    desglose_de,
    en_espera,
    linea_de,
    poner_en_espera,
    quitar_linea,
    recuperar,
    resumir,
    vaciar,
    venta_abierta,
    ventas_del_dia,
)

router = APIRouter()

A_CAJA = "/caja"


def _botones_rapidos(sesion: Session) -> list[Producto]:
    return list(
        sesion.scalars(
            select(Producto)
            .where(Producto.activo.is_(True), Producto.boton_rapido.is_(True))
            .order_by(Producto.nombre)
        )
    )


def _redir(url: str = A_CAJA) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


@router.get("/caja", response_class=HTMLResponse)
def caja(
    request: Request,
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    venta = venta_abierta(sesion, u)
    sesion.commit()
    candidatos_ids = request.session.pop("candidatos", None)
    candidatos = (
        list(sesion.scalars(select(Producto).where(Producto.id.in_(candidatos_ids["ids"]))))
        if candidatos_ids
        else []
    )
    return PLANTILLAS.TemplateResponse(
        request,
        "caja/caja.html",
        {
            "venta": venta,
            "d": desglose_de(venta),
            "botones": _botones_rapidos(sesion),
            "espera": en_espera(sesion),
            "candidatos": candidatos,
            "cantidad_candidatos": (candidatos_ids or {}).get("cantidad") or "",
            "turno": turno_abierto(sesion),
            "bascula": request.app.state.bascula.configurada,
        },
    )


@router.post("/caja/agregar")
def agregar(
    request: Request,
    entrada: str = Form(""),
    cantidad: str = Form(""),
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    venta = venta_abierta(sesion, u)
    try:
        r = agregar_por_entrada(sesion, venta, entrada, cantidad or None)
        if isinstance(r, list):
            request.session["candidatos"] = {"ids": [p.id for p in r], "cantidad": cantidad}
            avisar(request, f"Varias coincidencias para «{entrada.strip()}»: elige una.", "alerta")
        sesion.commit()
    except ErrorVenta as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir()


@router.post("/caja/producto/{producto_id}")
def agregar_boton(
    request: Request,
    producto_id: int,
    cantidad: str = Form(""),
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    p = sesion.get(Producto, producto_id)
    try:
        if p is None:
            raise ErrorVenta("Producto no encontrado.")
        agregar_producto(sesion, venta_abierta(sesion, u), p, cantidad or None)
        sesion.commit()
    except ErrorVenta as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir()


@router.post("/caja/linea/{linea_id}/cantidad")
def linea_cantidad(
    request: Request,
    linea_id: int,
    cantidad: str = Form(""),
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    try:
        cambiar_cantidad(sesion, linea_de(sesion, u, linea_id), cantidad)
        sesion.commit()
    except ErrorVenta as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir()


@router.post("/caja/linea/{linea_id}/quitar")
def linea_quitar(
    request: Request,
    linea_id: int,
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    try:
        quitar_linea(sesion, linea_de(sesion, u, linea_id))
        sesion.commit()
    except ErrorVenta as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir()


@router.post("/caja/vaciar")
def caja_vaciar(
    request: Request, u: Usuario = Depends(usuario_actual), sesion: Session = Depends(sesion_dep)
):
    vaciar(sesion, venta_abierta(sesion, u))
    sesion.commit()
    return _redir()


@router.post("/caja/espera")
def caja_espera(
    request: Request,
    etiqueta: str = Form(""),
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    try:
        poner_en_espera(sesion, venta_abierta(sesion, u), etiqueta)
        sesion.commit()
        avisar(request, "Ticket puesto en espera.")
    except ErrorVenta as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir()


@router.post("/caja/recuperar/{venta_id}")
def caja_recuperar(
    request: Request,
    venta_id: int,
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    try:
        recuperar(sesion, u, venta_id)
        sesion.commit()
    except ErrorVenta as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir()


@router.get("/caja/cobrar", response_class=HTMLResponse)
def cobrar_form(
    request: Request, u: Usuario = Depends(usuario_actual), sesion: Session = Depends(sesion_dep)
):
    venta = venta_abierta(sesion, u)
    if not venta.lineas:
        avisar(request, "El ticket está vacío.", "error")
        return _redir()
    return PLANTILLAS.TemplateResponse(
        request,
        "caja/cobrar.html",
        {
            "venta": venta,
            "d": desglose_de(venta),
            "v": {},
            "clientes": cuentas(sesion, solo_activos=True),
        },
    )


def _monto(texto: str) -> int:
    texto = (texto or "").strip()
    return de_texto(texto) if texto else 0


@router.post("/caja/cobrar", response_class=HTMLResponse)
def cobrar_post(
    request: Request,
    efectivo: str = Form(""),
    tarjeta: str = Form(""),
    transferencia: str = Form(""),
    fiar: str = Form(""),
    cliente_id: str = Form(""),
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    venta = venta_abierta(sesion, u)
    valores = {"efectivo": efectivo, "tarjeta": tarjeta, "transferencia": transferencia}
    try:
        if fiar:
            cliente = sesion.get(Cliente, int(cliente_id)) if cliente_id.isdigit() else None
            cobrar(sesion, venta, cliente=cliente, fiar=True)
        else:
            try:
                montos = {k: _monto(v) for k, v in valores.items()}
            except ValueError as e:
                raise ErrorVenta(str(e)) from e
            cobrar(sesion, venta, montos["efectivo"], montos["tarjeta"], montos["transferencia"])
        sesion.commit()
    except ErrorVenta as e:
        sesion.rollback()
        return PLANTILLAS.TemplateResponse(
            request,
            "caja/cobrar.html",
            {
                "venta": venta,
                "d": desglose_de(venta),
                "v": {**valores, "cliente_id": cliente_id},
                "error": str(e),
                "clientes": cuentas(sesion, solo_activos=True),
            },
            422,
        )
    despues_de_cobrar(request, sesion, venta)
    return _redir(f"/ventas/{venta.id}?recien=1")


@router.get("/ventas", response_class=HTMLResponse)
def ventas_hoy(
    request: Request,
    dia: str = "",
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    zona = request.app.state.ajustes.zona_horaria
    hoy = datetime.now(ZoneInfo(zona)).date()
    try:
        fecha = date.fromisoformat(dia) if dia else hoy
    except ValueError:
        fecha = hoy
    ventas = ventas_del_dia(sesion, fecha, zona)
    return PLANTILLAS.TemplateResponse(
        request,
        "caja/ventas.html",
        {"ventas": ventas, "r": resumir(ventas), "fecha": fecha, "hoy": hoy, "formas": FORMAS_PAGO},
    )


def _venta_cobrada(sesion: Session, venta_id: int) -> Venta:
    v = sesion.get(Venta, venta_id)
    if v is None or v.estado not in ("pagada", "cancelada"):
        raise HTTPException(404, "Venta no encontrada")
    return v


@router.get("/ventas/{venta_id}", response_class=HTMLResponse)
def comprobante(
    request: Request,
    venta_id: int,
    recien: int = 0,
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    v = _venta_cobrada(sesion, venta_id)
    return PLANTILLAS.TemplateResponse(
        request,
        "caja/comprobante.html",
        {
            "v": v,
            "recien": bool(recien),
            "formas": FORMAS_PAGO,
            "saldo_cliente": saldo(sesion, v.cliente) if v.cliente else None,
        },
    )


@router.post("/ventas/{venta_id}/cancelar")
def cancelar(
    request: Request,
    venta_id: int,
    pin_dueno: str = Form(""),
    motivo: str = Form(""),
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    v = _venta_cobrada(sesion, venta_id)
    try:
        dueno = dueno_por_pin(sesion, pin_dueno, request.app.state.bloqueos)
        cancelar_venta(sesion, v, dueno, motivo)
        sesion.commit()
        avisar(request, f"Venta {v.id} cancelada (autorizó {dueno.nombre}).")
        if v.factura_global is not None and v.factura_global.estado != "descartada":
            fg = v.factura_global
            avisar(
                request,
                f"Esta venta ya estaba en la factura global {fg.serie}-{fg.folio} "
                f"({fg.estado}). Revísala en Fiscal → Factura global.",
                "alerta",
            )
    except (ErrorUsuario, ErrorVenta) as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir(f"/ventas/{venta_id}")
