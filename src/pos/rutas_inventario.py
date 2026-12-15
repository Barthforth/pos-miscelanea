"""Pantallas de inventario (existencias, kárdex, mermas, ajustes) y compras."""

import secrets
import time
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from pos.cfdi import ErrorCfdi, leer_cfdi, tipo_de_cfdi
from pos.compras import (
    FORMAS_MANUALES,
    FORMAS_PAGO_SAT,
    ErrorCompra,
    agregar_linea_manual,
    borrador_de,
    cancelar_compra,
    descartar_borrador,
    guardar_rfc_negocio,
    importar,
    listar_compras,
    proponer,
    quitar_linea,
    registrar_manual,
    resolver_producto,
    rfc_negocio,
)
from pos.deps import avisar, requiere_dueno, sesion_dep, usuario_actual
from pos.inventario import (
    NOMBRES_TIPO,
    ErrorInventario,
    ajustar_existencia,
    costo_unitario,
    fijar_minimo,
    kardex,
    listar,
    registrar_merma,
    resumen,
    texto_cantidad,
    valor_existencia,
)
from pos.modelos import CAUSAS_MERMA, Compra, Producto, Usuario
from pos.pagos_compras import pagos_de
from pos.plantillas import PLANTILLAS

router = APIRouter()


def _redir(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _hoy(request: Request) -> date:
    return datetime.now(ZoneInfo(request.app.state.ajustes.zona_horaria)).date()


def _producto(sesion: Session, producto_id: int) -> Producto:
    p = sesion.get(Producto, producto_id)
    if p is None:
        raise HTTPException(404, "Producto no encontrado")
    return p


def _productos_activos(sesion: Session) -> list[Producto]:
    return list(
        sesion.scalars(select(Producto).where(Producto.activo.is_(True)).order_by(Producto.nombre))
    )


# --- Inventario -----------------------------------------------------------------------------


@router.get("/inventario", response_class=HTMLResponse)
def inventario(
    request: Request,
    q: str = "",
    filtro: str = "",
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    productos = listar(sesion, q, filtro)
    return PLANTILLAS.TemplateResponse(
        request,
        "inventario/lista.html",
        {
            "productos": productos,
            "q": q,
            "filtro": filtro,
            "r": resumen(sesion),
            "valor": valor_existencia,
        },
    )


@router.get("/inventario/{producto_id}", response_class=HTMLResponse)
def inventario_producto(
    request: Request,
    producto_id: int,
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    p = _producto(sesion, producto_id)
    return PLANTILLAS.TemplateResponse(
        request,
        "inventario/producto.html",
        {
            "p": p,
            "movs": kardex(sesion, p),
            "tipos": NOMBRES_TIPO,
            "causas": CAUSAS_MERMA,
            "minimo": texto_cantidad(p.minimo_milesimas, p.unidad_venta),
        },
    )


@router.post("/inventario/{producto_id}/merma")
def merma(
    request: Request,
    producto_id: int,
    cantidad: str = Form(""),
    causa: str = Form(""),
    motivo: str = Form(""),
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    p = _producto(sesion, producto_id)
    try:
        registrar_merma(sesion, p, cantidad, causa, motivo, u)
        sesion.commit()
        avisar(request, "Merma registrada.")
    except ErrorInventario as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir(f"/inventario/{producto_id}")


@router.post("/inventario/{producto_id}/ajuste")
def ajuste(
    request: Request,
    producto_id: int,
    existencia: str = Form(""),
    motivo: str = Form(""),
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    p = _producto(sesion, producto_id)
    try:
        ajustar_existencia(sesion, p, existencia, motivo, u)
        sesion.commit()
        avisar(request, "Existencia ajustada.")
    except ErrorInventario as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir(f"/inventario/{producto_id}")


@router.post("/inventario/{producto_id}/minimo")
def minimo(
    request: Request,
    producto_id: int,
    minimo: str = Form(""),
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    p = _producto(sesion, producto_id)
    try:
        fijar_minimo(sesion, p, minimo)
        sesion.commit()
        avisar(request, "Mínimo guardado." if minimo.strip() else "Mínimo quitado.")
    except ErrorInventario as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir(f"/inventario/{producto_id}")


# --- Compras: lista y configuración ---------------------------------------------------------


@router.get("/compras", response_class=HTMLResponse)
def compras(
    request: Request, u: Usuario = Depends(requiere_dueno), sesion: Session = Depends(sesion_dep)
):
    return PLANTILLAS.TemplateResponse(
        request,
        "compras/lista.html",
        {
            "compras": listar_compras(sesion),
            "rfc": rfc_negocio(sesion),
            "formas": FORMAS_PAGO_SAT,
        },
    )


@router.post("/compras/rfc")
def compras_rfc(
    request: Request,
    rfc: str = Form(""),
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    try:
        guardado = guardar_rfc_negocio(sesion, rfc)
        sesion.commit()
        avisar(request, f"RFC del negocio guardado: {guardado}.")
    except ErrorCompra as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir("/compras")


# --- Compra manual --------------------------------------------------------------------------


@router.post("/compras/nueva")
def compra_nueva(
    request: Request, u: Usuario = Depends(requiere_dueno), sesion: Session = Depends(sesion_dep)
):
    c = borrador_de(sesion, u)
    c.fecha = _hoy(request)
    sesion.commit()
    return _redir(f"/compras/{c.id}")


def _compra(sesion: Session, compra_id: int) -> Compra:
    c = sesion.get(Compra, compra_id)
    if c is None:
        raise HTTPException(404, "Compra no encontrada")
    return c


@router.get("/compras/{compra_id}", response_class=HTMLResponse)
def compra(
    request: Request,
    compra_id: int,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    c = _compra(sesion, compra_id)
    if c.estado == "borrador":
        return PLANTILLAS.TemplateResponse(
            request,
            "compras/captura.html",
            {
                "c": c,
                "productos": _productos_activos(sesion),
                "formas": {k: FORMAS_PAGO_SAT[k] for k in FORMAS_MANUALES},
                "total": sum(lin.importe_centavos for lin in c.lineas),
                "hoy": _hoy(request),
                "costo": costo_unitario,
            },
        )
    pagos = pagos_de(sesion, c) if c.con_cfdi else []
    return PLANTILLAS.TemplateResponse(
        request,
        "compras/detalle.html",
        {
            "c": c,
            "formas": FORMAS_PAGO_SAT,
            "pagos": pagos,
            "pagado": sum(p.monto_centavos for p in pagos if p.estado == "vigente"),
        },
    )


@router.post("/compras/{compra_id}/linea")
def compra_linea(
    request: Request,
    compra_id: int,
    producto: str = Form(""),
    cantidad: str = Form(""),
    empaque: str = Form("suelto"),
    importe: str = Form(""),
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    c = _compra(sesion, compra_id)
    try:
        p = resolver_producto(sesion, producto) if producto.strip() else None
        if p is None:
            raise ErrorCompra(f"No se encontró el producto «{producto.strip()}».")
        agregar_linea_manual(sesion, c, p, cantidad, empaque, importe)
        sesion.commit()
    except ErrorCompra as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir(f"/compras/{compra_id}")


@router.post("/compras/{compra_id}/linea/{linea_id}/quitar")
def compra_linea_quitar(
    request: Request,
    compra_id: int,
    linea_id: int,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    try:
        quitar_linea(sesion, _compra(sesion, compra_id), linea_id)
        sesion.commit()
    except ErrorCompra as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir(f"/compras/{compra_id}")


@router.post("/compras/{compra_id}/registrar")
def compra_registrar(
    request: Request,
    compra_id: int,
    proveedor: str = Form(""),
    fecha: str = Form(""),
    forma_pago: str = Form(""),
    notas: str = Form(""),
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    c = _compra(sesion, compra_id)
    try:
        try:
            f = date.fromisoformat(fecha)
        except ValueError as e:
            raise ErrorCompra("Fecha inválida.") from e
        if f > _hoy(request):
            raise ErrorCompra("La fecha de compra no puede ser futura.")
        registrar_manual(sesion, c, u, proveedor, f, forma_pago, notas)
        sesion.commit()
        avisar(request, f"Compra {c.id} registrada; el inventario y los costos se actualizaron.")
    except ErrorCompra as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir(f"/compras/{compra_id}")


@router.post("/compras/{compra_id}/descartar")
def compra_descartar(
    request: Request,
    compra_id: int,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    try:
        descartar_borrador(sesion, _compra(sesion, compra_id))
        sesion.commit()
        avisar(request, "Captura descartada.")
    except ErrorCompra as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir("/compras")


@router.post("/compras/{compra_id}/cancelar")
def compra_cancelar(
    request: Request,
    compra_id: int,
    motivo: str = Form(""),
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    c = _compra(sesion, compra_id)
    try:
        cancelar_compra(sesion, c, u, motivo)
        sesion.commit()
        avisar(request, f"Compra {c.id} cancelada; se retiró del inventario lo que había entrado.")
    except ErrorCompra as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir(f"/compras/{compra_id}")


# --- Importar XML ---------------------------------------------------------------------------


def _dir_temporal(request: Request) -> Path:
    """Vistas previas pendientes. Las de más de un día (abandonadas) se borran."""
    d = request.app.state.ajustes.data_dir / "tmp_xml"
    d.mkdir(parents=True, exist_ok=True)
    limite = time.time() - 24 * 3600
    for viejo in d.glob("*.xml"):
        if viejo.stat().st_mtime < limite:
            viejo.unlink(missing_ok=True)
    return d


def _vista_xml(request: Request, sesion: Session, prop, token: str, status: int = 200):
    return PLANTILLAS.TemplateResponse(
        request,
        "compras/xml.html",
        {
            "prop": prop,
            "token": token,
            "productos": _productos_activos(sesion),
            "formas": FORMAS_PAGO_SAT,
        },
        status,
    )


@router.get("/compras/xml/subir", response_class=HTMLResponse)
def xml_form(
    request: Request, u: Usuario = Depends(requiere_dueno), sesion: Session = Depends(sesion_dep)
):
    if not rfc_negocio(sesion):
        avisar(request, "Primero captura el RFC del negocio.", "alerta")
        return _redir("/compras")
    return _vista_xml(request, sesion, None, "")


@router.post("/compras/xml/subir", response_class=HTMLResponse)
async def xml_subir(
    request: Request,
    archivo: UploadFile = File(...),
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    contenido = await archivo.read()
    try:
        tipo = tipo_de_cfdi(contenido)
        if tipo in ("P", "E"):
            # Complemento de pago o nota de crédito: su vista previa está en rutas_fiscal.
            token = secrets.token_hex(16)
            (_dir_temporal(request) / f"{token}.xml").write_bytes(contenido)
            return _redir(f"/compras/{'pago' if tipo == 'P' else 'nota'}/{token}")
        cfdi = leer_cfdi(contenido)
        prop = proponer(sesion, cfdi)
    except (ErrorCfdi, ErrorCompra) as e:
        avisar(request, str(e), "error")
        return _redir("/compras/xml/subir")
    token = secrets.token_hex(16)
    (_dir_temporal(request) / f"{token}.xml").write_bytes(contenido)
    return _vista_xml(request, sesion, prop, token)


@router.post("/compras/xml/confirmar", response_class=HTMLResponse)
async def xml_confirmar(
    request: Request,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    form = await request.form()
    token = str(form.get("token", ""))
    if not token.isalnum() or len(token) != 32:
        raise HTTPException(400, "Solicitud inválida")
    temporal = _dir_temporal(request) / f"{token}.xml"
    if not temporal.exists():
        avisar(request, "La vista previa caducó; vuelve a subir el XML.", "error")
        return _redir("/compras/xml/subir")
    cfdi = leer_cfdi(temporal.read_bytes())
    decisiones = {
        i: {
            "producto": str(form.get(f"producto_{i}", "")),
            "factor": str(form.get(f"factor_{i}", "1")),
            "no_inventariable": form.get(f"no_inv_{i}") == "1",
        }
        for i in range(len(cfdi.conceptos))
    }
    prop = proponer(sesion, cfdi, decisiones)
    if not prop.lista:
        return _vista_xml(request, sesion, prop, token, 422)

    destino_rel = Path("cfdi_recibidos") / str(cfdi.fecha.year) / f"{cfdi.uuid}.xml"
    destino = request.app.state.ajustes.data_dir / destino_rel
    destino.parent.mkdir(parents=True, exist_ok=True)
    try:
        c = importar(sesion, prop, u, destino_rel.as_posix())
        sesion.flush()
        destino.write_bytes(temporal.read_bytes())
        sesion.commit()
    except ErrorCompra as e:
        sesion.rollback()
        avisar(request, str(e), "error")
        return _redir("/compras/xml/subir")
    temporal.unlink(missing_ok=True)
    avisar(request, f"Factura {cfdi.uuid} registrada como compra {c.id}.")
    return _redir(f"/compras/{c.id}")
