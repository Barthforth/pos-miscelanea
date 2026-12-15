"""Pantallas de la factura global (solo el dueño): configuración, periodos pendientes con su
plazo, vista previa, preparar/descartar, XML sin timbrar y CSV. El timbrado pasa por el
`FacturadorBase` de la app (sin conexión hasta la fase 16)."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from pos.bitacora import anotar
from pos.deps import avisar, requiere_dueno, sesion_dep
from pos.factura_global import (
    AVISO,
    FORMAS_TARJETA,
    PERIODICIDADES,
    ErrorFacturaGlobal,
    armar,
    canceladas_despues,
    config_global,
    csv_conceptos,
    descartar,
    guardar_config_global,
    listar,
    marcar_facturada_aparte,
    pendientes,
    periodo_de,
    prefactura_de,
    preparar,
    quitar_facturada_aparte,
    ventas_por_facturar,
    xml_sin_timbrar,
)
from pos.facturador import (
    MOTIVOS_CANCELACION,
    ErrorFacturador,
    bajar_xml,
    cancelar_global,
    timbrar_global,
)
from pos.modelos import FacturaGlobal, Usuario, Venta
from pos.plantillas import PLANTILLAS
from pos.usuarios import ErrorUsuario, dueno_por_pin

router = APIRouter()
FORMAS_SAT = {"01": "Efectivo", "03": "Transferencia", **FORMAS_TARJETA}


def _redir(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _zona(request: Request) -> str:
    return request.app.state.ajustes.zona_horaria


def _ahora(request: Request) -> datetime:
    return datetime.now(ZoneInfo(_zona(request)))


def _contexto(request: Request, **extra) -> dict:
    return {
        "aviso": AVISO,
        "periodicidades": PERIODICIDADES,
        "formas_sat": FORMAS_SAT,
        "formas_tarjeta": FORMAS_TARJETA,
        "facturador": request.app.state.facturador,
        "motivos_cancelacion": MOTIVOS_CANCELACION,
        **extra,
    }


@router.get("/fiscal/global", response_class=HTMLResponse)
def inicio(
    request: Request, u: Usuario = Depends(requiere_dueno), sesion: Session = Depends(sesion_dep)
):
    cfg = config_global(sesion)
    ahora = _ahora(request)
    return PLANTILLAS.TemplateResponse(
        request,
        "factura_global/inicio.html",
        _contexto(
            request,
            cfg=cfg,
            pendientes=pendientes(sesion, cfg, ahora, _zona(request)),
            facturas=listar(sesion),
            ahora=ahora,
        ),
    )


@router.get("/fiscal/global/configuracion", response_class=HTMLResponse)
def configuracion(
    request: Request, u: Usuario = Depends(requiere_dueno), sesion: Session = Depends(sesion_dep)
):
    return PLANTILLAS.TemplateResponse(
        request,
        "factura_global/configuracion.html",
        _contexto(request, cfg=config_global(sesion), error=None),
    )


@router.post("/fiscal/global/configuracion", response_class=HTMLResponse)
def configuracion_guardar(
    request: Request,
    nombre: str = Form(""),
    cp: str = Form(""),
    periodicidad: str = Form(""),
    serie: str = Form(""),
    forma_tarjeta: str = Form(""),
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    try:
        guardar_config_global(sesion, nombre, cp, periodicidad, serie, forma_tarjeta)
        sesion.commit()
    except ErrorFacturaGlobal as e:
        sesion.rollback()
        cfg = config_global(sesion)
        cfg.nombre, cfg.cp, cfg.periodicidad, cfg.serie, cfg.forma_tarjeta = (
            nombre,
            cp,
            periodicidad,
            serie,
            forma_tarjeta,
        )
        return PLANTILLAS.TemplateResponse(
            request,
            "factura_global/configuracion.html",
            _contexto(request, cfg=cfg, error=str(e)),
            422,
        )
    avisar(request, "Configuración de la factura global guardada.")
    return _redir("/fiscal/global")


def _dia(texto: str) -> date:
    try:
        return date.fromisoformat(texto)
    except ValueError as e:
        raise HTTPException(400, "Fecha inválida") from e


@router.get("/fiscal/global/vista", response_class=HTMLResponse)
def vista(
    request: Request,
    dia: str = "",
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    cfg = config_global(sesion)
    if not cfg.periodicidad:
        avisar(request, "Primero configura la factura global.", "alerta")
        return _redir("/fiscal/global/configuracion")
    periodo = periodo_de(_dia(dia), cfg.periodicidad)
    pf = armar(cfg, periodo, ventas_por_facturar(sesion, periodo, _zona(request)))
    abierto = periodo.fin >= _ahora(request).date()
    return PLANTILLAS.TemplateResponse(
        request,
        "factura_global/vista.html",
        _contexto(
            request, pf=pf, periodo=periodo, abierto=abierto, limite=periodo.limite(_zona(request))
        ),
    )


@router.post("/fiscal/global/preparar")
def preparar_ruta(
    request: Request,
    dia: str = Form(""),
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    try:
        fg = preparar(sesion, _dia(dia), u, _zona(request), _ahora(request).date())
        sesion.commit()
    except ErrorFacturaGlobal as e:
        sesion.rollback()
        avisar(request, str(e), "error")
        return _redir(f"/fiscal/global/vista?dia={dia}")
    avisar(request, f"Factura global {fg.serie}-{fg.folio} preparada ({fg.tickets} tickets).")
    return _redir(f"/fiscal/global/{fg.id}")


def _global(sesion: Session, fg_id: int) -> FacturaGlobal:
    fg = sesion.get(FacturaGlobal, fg_id)
    if fg is None:
        raise HTTPException(404, "Factura global no encontrada")
    return fg


@router.get("/fiscal/global/{fg_id}", response_class=HTMLResponse)
def detalle(
    request: Request,
    fg_id: int,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    fg = _global(sesion, fg_id)
    periodo = periodo_de(fg.fecha_inicio, fg.periodicidad)
    return PLANTILLAS.TemplateResponse(
        request,
        "factura_global/detalle.html",
        _contexto(
            request,
            fg=fg,
            limite=periodo.limite(_zona(request)),
            ahora=_ahora(request),
            canceladas=canceladas_despues(fg),
        ),
    )


def _xml(request: Request, sesion: Session, fg: FacturaGlobal) -> str:
    pf = prefactura_de(sesion, fg)
    return xml_sin_timbrar(pf, fg.serie, fg.folio, _ahora(request))


@router.get("/fiscal/global/{fg_id}/xml")
def descargar_xml(
    request: Request,
    fg_id: int,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    fg = _global(sesion, fg_id)
    if fg.estado == "timbrada":
        if not fg.archivo_xml:
            raise HTTPException(404, "Falta bajar el XML timbrado del proveedor")
        contenido = (request.app.state.ajustes.data_dir / fg.archivo_xml).read_bytes()
        nombre = f"{fg.uuid}{'_PRUEBA' if fg.timbrado_pruebas else ''}.xml"
    else:
        contenido = _xml(request, sesion, fg).encode("utf-8")
        nombre = f"global_{fg.serie}-{fg.folio}_SIN_TIMBRAR.xml"
    return Response(
        contenido,
        media_type="application/xml",
        headers={"Content-Disposition": f'attachment; filename="{nombre}"'},
    )


@router.get("/fiscal/global/{fg_id}/csv")
def descargar_csv(
    request: Request,
    fg_id: int,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    fg = _global(sesion, fg_id)
    return Response(
        csv_conceptos(prefactura_de(sesion, fg)),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="global_{fg.serie}-{fg.folio}.csv"'},
    )


@router.post("/fiscal/global/{fg_id}/descartar")
def descartar_ruta(
    request: Request,
    fg_id: int,
    motivo: str = Form(""),
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    fg = _global(sesion, fg_id)
    try:
        descartar(sesion, fg, u, motivo)
        sesion.commit()
        avisar(
            request, f"Factura global {fg.serie}-{fg.folio} descartada; sus ventas se liberaron."
        )
    except ErrorFacturaGlobal as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir(f"/fiscal/global/{fg_id}")


@router.post("/fiscal/global/{fg_id}/timbrar")
def timbrar_ruta(
    request: Request,
    fg_id: int,
    forzar: str = Form(""),
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    fg = _global(sesion, fg_id)
    facturador = request.app.state.facturador
    nombre = f"{fg.serie}-{fg.folio}"
    try:
        timbrar_global(
            sesion,
            fg,
            facturador,
            u,
            request.app.state.ajustes.data_dir,
            _zona(request),
            forzar=bool(forzar),
        )
        sesion.commit()
    except ErrorFacturaGlobal as e:
        sesion.rollback()
        avisar(request, str(e), "error")
        return _redir(f"/fiscal/global/{fg_id}")
    except ErrorFacturador as e:
        sesion.commit()  # el intento queda anotado: la global entra a la cola
        anotar(request, f"{nombre}: no se timbró ({e})", "error")
        avisar(request, f"No se timbró: {e}", "error")
        return _redir(f"/fiscal/global/{fg_id}")
    prueba = " DE PRUEBA (sin validez fiscal)" if fg.timbrado_pruebas else ""
    anotar(request, f"{nombre} timbrada{prueba} con {facturador.nombre}; UUID {fg.uuid}")
    avisar(request, f"Factura global {nombre} timbrada{prueba}. UUID {fg.uuid}.")
    if fg.error_timbrado:
        avisar(request, fg.error_timbrado, "alerta")
    return _redir(f"/fiscal/global/{fg_id}")


@router.post("/fiscal/global/{fg_id}/bajar-xml")
def bajar_xml_ruta(
    request: Request,
    fg_id: int,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    fg = _global(sesion, fg_id)
    try:
        bajar_xml(fg, request.app.state.facturador, request.app.state.ajustes.data_dir)
        sesion.commit()
        avisar(request, "XML timbrado guardado.")
    except (ErrorFacturaGlobal, ErrorFacturador) as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir(f"/fiscal/global/{fg_id}")


@router.post("/fiscal/global/{fg_id}/cancelar")
def cancelar_ruta(
    request: Request,
    fg_id: int,
    motivo: str = Form(""),
    nota: str = Form(""),
    pin_dueno: str = Form(""),
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    fg = _global(sesion, fg_id)
    nombre = f"{fg.serie}-{fg.folio}"
    try:
        dueno_por_pin(sesion, pin_dueno, request.app.state.bloqueos)
        liberadas = cancelar_global(
            sesion,
            fg,
            request.app.state.facturador,
            u,
            motivo,
            nota,
            request.app.state.ajustes.data_dir,
        )
        sesion.commit()
    except (ErrorUsuario, ErrorFacturaGlobal, ErrorFacturador) as e:
        sesion.rollback()
        anotar(request, f"{nombre}: no se canceló ({e})")
        avisar(request, str(e), "error")
        return _redir(f"/fiscal/global/{fg_id}")
    donde = "solo en el POS (era de prueba)" if fg.timbrado_pruebas else "ante el SAT"
    anotar(
        request,
        f"{nombre} (UUID {fg.uuid}) cancelada {donde}, motivo {motivo}: {fg.nota_cancelacion}. "
        f"Tickets liberados: {fg.ventas_liberadas}",
    )
    avisar(
        request,
        f"Factura global {nombre} cancelada {donde}. "
        + (
            "Su ticket quedó libre"
            if len(liberadas) == 1
            else f"Sus {len(liberadas)} tickets quedaron libres"
        )
        + ": prepara de nuevo la global del periodo.",
    )
    return _redir(f"/fiscal/global/{fg_id}")


# --- Venta facturada aparte -----------------------------------------------------------------


def _venta(sesion: Session, venta_id: int) -> Venta:
    v = sesion.get(Venta, venta_id)
    if v is None or v.estado not in ("pagada", "cancelada"):
        raise HTTPException(404, "Venta no encontrada")
    return v


@router.post("/ventas/{venta_id}/facturada-aparte")
def facturada_aparte(
    request: Request,
    venta_id: int,
    referencia: str = Form(""),
    quitar: str = Form(""),
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    v = _venta(sesion, venta_id)
    try:
        if quitar:
            quitar_facturada_aparte(sesion, v, u)
            mensaje = "La venta vuelve a entrar en la factura global."
        else:
            marcar_facturada_aparte(sesion, v, u, referencia)
            mensaje = "Venta marcada como facturada aparte: no entra en la factura global."
        sesion.commit()
        avisar(request, mensaje)
    except ErrorFacturaGlobal as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir(f"/ventas/{venta_id}")
