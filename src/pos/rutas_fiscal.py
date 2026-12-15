"""Pantallas fiscales (solo el dueño): cálculo del mes, tabla ISR, depósitos de la terminal,
complementos de pago y notas de crédito de proveedores."""

from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from pos.cfdi import ErrorCfdi, leer_cfdi, leer_complemento_pago
from pos.compras import FORMAS_PAGO_SAT, ErrorCompra
from pos.deps import avisar, requiere_dueno, sesion_dep
from pos.dinero import de_texto
from pos.fiscal import (
    AVISO,
    MESES,
    ErrorFiscal,
    agregar_deposito,
    calcular_mes,
    csv_compras,
    csv_resumen,
    guardar_datos_mes,
    guardar_tabla_isr,
    limites_mes,
    nombre_mes,
    tabla_isr,
    texto_tabla,
)
from pos.modelos import DepositoTerminal, NotaCredito, Usuario
from pos.pagos_compras import (
    anular_complemento,
    cancelar_nota,
    importar_nota,
    importar_pago,
    listar_notas,
    proponer_nota,
    proponer_pago,
)
from pos.plantillas import PLANTILLAS
from pos.rutas_inventario import _dir_temporal

router = APIRouter()


def _redir(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _hoy(request: Request) -> date:
    return datetime.now(ZoneInfo(request.app.state.ajustes.zona_horaria)).date()


def _monto(texto: str) -> int:
    texto = (texto or "").strip()
    if not texto:
        return 0
    try:
        return de_texto(texto)
    except ValueError as e:
        raise ErrorFiscal(str(e)) from e


# --- Complementos de pago y notas de crédito ------------------------------------------------


def _temporal(request: Request, token: str) -> Path:
    if not token.isalnum() or len(token) != 32:
        raise HTTPException(400, "Solicitud inválida")
    return _dir_temporal(request) / f"{token}.xml"


def _archivar(request: Request, anio: int, uuid: str) -> tuple[Path, str]:
    rel = Path("cfdi_recibidos") / str(anio) / f"{uuid}.xml"
    destino = request.app.state.ajustes.data_dir / rel
    destino.parent.mkdir(parents=True, exist_ok=True)
    return destino, rel.as_posix()


@router.get("/compras/pago/{token}", response_class=HTMLResponse)
def pago_vista(
    request: Request,
    token: str,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    temporal = _temporal(request, token)
    if not temporal.exists():
        avisar(request, "La vista previa caducó; vuelve a subir el XML.", "error")
        return _redir("/compras/xml/subir")
    try:
        prop = proponer_pago(sesion, leer_complemento_pago(temporal.read_bytes()))
    except (ErrorCfdi, ErrorCompra) as e:
        temporal.unlink(missing_ok=True)
        avisar(request, str(e), "error")
        return _redir("/compras/xml/subir")
    return PLANTILLAS.TemplateResponse(
        request, "compras/pago.html", {"prop": prop, "token": token, "formas": FORMAS_PAGO_SAT}
    )


@router.post("/compras/pago/{token}")
def pago_confirmar(
    request: Request,
    token: str,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    temporal = _temporal(request, token)
    if not temporal.exists():
        avisar(request, "La vista previa caducó; vuelve a subir el XML.", "error")
        return _redir("/compras/xml/subir")
    contenido = temporal.read_bytes()
    try:
        comp = leer_complemento_pago(contenido)
        prop = proponer_pago(sesion, comp)
        destino, rel = _archivar(request, comp.cfdi.fecha.year, comp.cfdi.uuid)
        pagos = importar_pago(sesion, prop, u, rel)
        destino.write_bytes(contenido)
        sesion.commit()
    except (ErrorCfdi, ErrorCompra) as e:
        sesion.rollback()
        avisar(request, str(e), "error")
        return _redir(f"/compras/pago/{token}")
    temporal.unlink(missing_ok=True)
    avisar(request, f"Complemento {comp.cfdi.uuid} registrado ({len(pagos)} factura(s)).")
    return _redir(f"/compras/{pagos[0].compra_id}")


@router.post("/compras/pagos/anular")
def pago_anular(
    request: Request,
    uuid: str = Form(""),
    compra_id: int = Form(0),
    motivo: str = Form(""),
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    try:
        n = anular_complemento(sesion, uuid.strip().upper(), u, motivo)
        sesion.commit()
        avisar(request, f"Complemento anulado ({n} pago(s)).")
    except ErrorCompra as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir(f"/compras/{compra_id}" if compra_id else "/compras")


@router.get("/compras/nota/{token}", response_class=HTMLResponse)
def nota_vista(
    request: Request,
    token: str,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    temporal = _temporal(request, token)
    if not temporal.exists():
        avisar(request, "La vista previa caducó; vuelve a subir el XML.", "error")
        return _redir("/compras/xml/subir")
    try:
        prop = proponer_nota(sesion, leer_cfdi(temporal.read_bytes(), ("E",)))
    except (ErrorCfdi, ErrorCompra) as e:
        temporal.unlink(missing_ok=True)
        avisar(request, str(e), "error")
        return _redir("/compras/xml/subir")
    return PLANTILLAS.TemplateResponse(
        request, "compras/nota.html", {"prop": prop, "token": token, "formas": FORMAS_PAGO_SAT}
    )


@router.post("/compras/nota/{token}")
def nota_confirmar(
    request: Request,
    token: str,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    temporal = _temporal(request, token)
    if not temporal.exists():
        avisar(request, "La vista previa caducó; vuelve a subir el XML.", "error")
        return _redir("/compras/xml/subir")
    contenido = temporal.read_bytes()
    try:
        cfdi = leer_cfdi(contenido, ("E",))
        prop = proponer_nota(sesion, cfdi)
        destino, rel = _archivar(request, cfdi.fecha.year, cfdi.uuid)
        nota = importar_nota(sesion, prop, u, rel)
        destino.write_bytes(contenido)
        sesion.commit()
    except (ErrorCfdi, ErrorCompra) as e:
        sesion.rollback()
        avisar(request, str(e), "error")
        return _redir(f"/compras/nota/{token}")
    temporal.unlink(missing_ok=True)
    avisar(request, f"Nota de crédito {nota.uuid} registrada.")
    return _redir("/compras/notas")


@router.get("/compras/notas", response_class=HTMLResponse)
def notas(
    request: Request, u: Usuario = Depends(requiere_dueno), sesion: Session = Depends(sesion_dep)
):
    return PLANTILLAS.TemplateResponse(
        request, "compras/notas.html", {"notas": listar_notas(sesion)}
    )


@router.post("/compras/notas/{nota_id}/cancelar")
def nota_cancelar(
    request: Request,
    nota_id: int,
    motivo: str = Form(""),
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    nota = sesion.get(NotaCredito, nota_id)
    if nota is None:
        raise HTTPException(404, "Nota no encontrada")
    try:
        cancelar_nota(sesion, nota, u, motivo)
        sesion.commit()
        avisar(request, f"Nota {nota.id} cancelada.")
    except ErrorCompra as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir("/compras/notas")


# --- Cálculo del mes ------------------------------------------------------------------------


def _mes(request: Request, anio: int | None, mes: int | None) -> tuple[int, int]:
    hoy = _hoy(request)
    anio, mes = anio or hoy.year, mes or hoy.month
    try:
        limites_mes(anio, mes)
    except ErrorFiscal as e:
        raise HTTPException(404, str(e)) from e
    if not 2020 <= anio <= 2100:
        raise HTTPException(404, "Año inválido")
    return anio, mes


def _vecinos(anio: int, mes: int) -> tuple[tuple[int, int], tuple[int, int]]:
    anterior = (anio - 1, 12) if mes == 1 else (anio, mes - 1)
    siguiente = (anio + 1, 1) if mes == 12 else (anio, mes + 1)
    return anterior, siguiente


def _contexto_mes(request: Request, sesion: Session, anio: int, mes: int) -> dict:
    r, det = calcular_mes(sesion, anio, mes, request.app.state.ajustes.zona_horaria)
    anterior, siguiente = _vecinos(anio, mes)
    return {
        "r": r,
        "e": r.e,
        "det": det,
        "anio": anio,
        "mes": mes,
        "nombre": nombre_mes(anio, mes),
        "anterior": anterior,
        "siguiente": siguiente,
        "aviso": AVISO,
        "formas": FORMAS_PAGO_SAT,
        "meses": MESES,
    }


@router.get("/fiscal", response_class=HTMLResponse)
def fiscal(
    request: Request,
    anio: int | None = None,
    mes: int | None = None,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    anio, mes = _mes(request, anio, mes)
    return PLANTILLAS.TemplateResponse(
        request, "fiscal/mes.html", _contexto_mes(request, sesion, anio, mes)
    )


@router.get("/fiscal/{anio}/{mes}/imprimir", response_class=HTMLResponse)
def fiscal_imprimir(
    request: Request,
    anio: int,
    mes: int,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    anio, mes = _mes(request, anio, mes)
    return PLANTILLAS.TemplateResponse(
        request, "fiscal/imprimir.html", _contexto_mes(request, sesion, anio, mes)
    )


@router.post("/fiscal/{anio}/{mes}/datos")
def fiscal_datos(
    request: Request,
    anio: int,
    mes: int,
    iva_retenido: str = Form(""),
    saldo_favor: str = Form(""),
    notas: str = Form(""),
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    anio, mes = _mes(request, anio, mes)
    try:
        guardar_datos_mes(sesion, anio, mes, _monto(iva_retenido), _monto(saldo_favor), notas)
        sesion.commit()
        avisar(request, "Datos del mes guardados.")
    except ErrorFiscal as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return _redir(f"/fiscal?anio={anio}&mes={mes}")


def _csv(contenido: str, nombre: str) -> Response:
    return Response(
        contenido,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{nombre}"'},
    )


@router.get("/fiscal/{anio}/{mes}/resumen.csv")
def fiscal_resumen_csv(
    request: Request,
    anio: int,
    mes: int,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    anio, mes = _mes(request, anio, mes)
    r, _ = calcular_mes(sesion, anio, mes, request.app.state.ajustes.zona_horaria)
    return _csv(csv_resumen(r), f"fiscal_{anio}-{mes:02d}_resumen.csv")


@router.get("/fiscal/{anio}/{mes}/compras.csv")
def fiscal_compras_csv(
    request: Request,
    anio: int,
    mes: int,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    anio, mes = _mes(request, anio, mes)
    _, det = calcular_mes(sesion, anio, mes, request.app.state.ajustes.zona_horaria)
    return _csv(csv_compras(det), f"fiscal_{anio}-{mes:02d}_compras.csv")


# --- Tabla ISR ------------------------------------------------------------------------------


@router.get("/fiscal/isr", response_class=HTMLResponse)
def isr_form(
    request: Request,
    anio: int | None = None,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    anio = anio or _hoy(request).year
    tabla = tabla_isr(sesion, anio)
    return PLANTILLAS.TemplateResponse(
        request,
        "fiscal/isr.html",
        {"anio": anio, "tabla": tabla, "texto": texto_tabla(tabla) if tabla else "", "error": None},
    )


@router.post("/fiscal/isr", response_class=HTMLResponse)
def isr_guardar(
    request: Request,
    anio: int = Form(...),
    texto: str = Form(""),
    confirmada: str = Form(""),
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    try:
        guardar_tabla_isr(sesion, anio, texto, confirmada == "1")
        sesion.commit()
    except ErrorFiscal as e:
        sesion.rollback()
        return PLANTILLAS.TemplateResponse(
            request,
            "fiscal/isr.html",
            {"anio": anio, "tabla": tabla_isr(sesion, anio), "texto": texto, "error": str(e)},
            422,
        )
    avisar(request, f"Tabla ISR {anio} guardada.")
    return _redir(f"/fiscal/isr?anio={anio}")


# --- Depósitos de la terminal ---------------------------------------------------------------


@router.get("/fiscal/depositos", response_class=HTMLResponse)
def depositos(
    request: Request,
    anio: int | None = None,
    mes: int | None = None,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    anio, mes = _mes(request, anio, mes)
    return PLANTILLAS.TemplateResponse(
        request, "fiscal/depositos.html", _contexto_mes(request, sesion, anio, mes)
    )


@router.post("/fiscal/depositos")
def deposito_agregar(
    request: Request,
    fecha: str = Form(""),
    monto: str = Form(""),
    comision: str = Form(""),
    notas: str = Form(""),
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    try:
        try:
            f = date.fromisoformat(fecha)
        except ValueError as e:
            raise ErrorFiscal("Fecha inválida.") from e
        agregar_deposito(sesion, f, _monto(monto), _monto(comision), notas, u.id)
        sesion.commit()
        avisar(request, "Depósito registrado.")
        return _redir(f"/fiscal/depositos?anio={f.year}&mes={f.month}")
    except ErrorFiscal as e:
        sesion.rollback()
        avisar(request, str(e), "error")
        return _redir("/fiscal/depositos")


@router.post("/fiscal/depositos/{deposito_id}/borrar")
def deposito_borrar(
    request: Request,
    deposito_id: int,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    d = sesion.get(DepositoTerminal, deposito_id)
    if d is None:
        raise HTTPException(404, "Depósito no encontrado")
    anio, mes = d.fecha.year, d.fecha.month
    sesion.delete(d)
    sesion.commit()
    avisar(request, "Depósito borrado.")
    return _redir(f"/fiscal/depositos?anio={anio}&mes={mes}")
