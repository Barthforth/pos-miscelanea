"""Bitácora: quién hizo qué, cuándo y desde dónde (fase 13).

Cómo se llena:
- Un middleware registra **cada POST** (toda acción que cambia algo) y unas cuantas descargas
  de datos fiscales. Así una pantalla nueva no puede quedar fuera por olvido: hay un test que
  exige que toda ruta POST esté en `ACCIONES` (con descripción, o marcada como rutina).
- El detalle sale del aviso que ve el usuario («Abono de $40.00 registrado…») o de una nota
  que la ruta deja con `anotar()`. **Nunca** se guardan PIN, contraseñas ni el formulario.
- Los procesos sin pantalla (el respaldo diario) usan `registrar()` directamente.

La tabla es de solo agregar: la base rechaza UPDATE y DELETE (migración 0010).
"""

import logging
from dataclasses import dataclass
from datetime import datetime

from fastapi import Request
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload
from starlette.responses import Response

from pos.modelos import Bitacora, Usuario

log = logging.getLogger(__name__)

DETALLE_MAX = 500

# Ruta (como está declarada) -> (clave, descripción). None = rutina de caja que no se registra
# (escanear un producto); quitar líneas, cambiar cantidades y vaciar sí se registran.
ACCIONES: dict[tuple[str, str], tuple[str, str] | None] = {
    # Usuarios y acceso
    ("POST", "/configuracion-inicial"): (
        "usuarios.inicial",
        "Configuración inicial (primer dueño)",
    ),
    ("POST", "/entrar"): ("acceso.entrar", "Entrada con PIN"),
    ("POST", "/m/entrar"): ("acceso.entrar_movil", "Entrada desde el celular"),
    ("POST", "/salir"): ("acceso.salir", "Salida"),
    ("POST", "/usuarios"): ("usuarios.crear", "Alta de usuario"),
    ("POST", "/usuarios/{usuario_id}/pin"): ("usuarios.pin", "Cambio de PIN"),
    ("POST", "/usuarios/{usuario_id}/activo"): ("usuarios.activo", "Activar/desactivar usuario"),
    ("POST", "/usuarios/{usuario_id}/contrasena"): (
        "usuarios.contrasena",
        "Acceso desde el celular (contraseña)",
    ),
    # Caja
    ("POST", "/caja/agregar"): None,
    ("POST", "/caja/producto/{producto_id}"): None,
    ("POST", "/caja/linea/{linea_id}/cantidad"): ("caja.cantidad", "Cambio de cantidad en ticket"),
    ("POST", "/caja/linea/{linea_id}/quitar"): ("caja.quitar", "Quitar producto del ticket"),
    ("POST", "/caja/vaciar"): ("caja.vaciar", "Vaciar ticket"),
    ("POST", "/caja/espera"): ("caja.espera", "Poner ticket en espera"),
    ("POST", "/caja/recuperar/{venta_id}"): ("caja.recuperar", "Recuperar ticket en espera"),
    ("POST", "/caja/cobrar"): ("caja.cobrar", "Cobro"),
    ("POST", "/ventas/{venta_id}/cancelar"): ("ventas.cancelar", "Cancelación de venta"),
    # Turnos
    ("POST", "/turno/abrir"): ("turno.abrir", "Apertura de turno"),
    ("POST", "/turno/movimiento"): ("turno.movimiento", "Entrada/salida de efectivo"),
    ("POST", "/turno/cerrar"): ("turno.cerrar", "Corte de caja"),
    # Fiado
    ("POST", "/fiado/clientes"): ("fiado.cliente", "Alta de cliente de fiado"),
    ("POST", "/fiado/{cliente_id}/abono"): ("fiado.abono", "Abono de fiado"),
    ("POST", "/fiado/{cliente_id}/editar"): ("fiado.editar", "Cambio de cliente de fiado"),
    ("POST", "/fiado/abonos/{abono_id}/anular"): ("fiado.anular", "Anulación de abono"),
    # Catálogo
    ("POST", "/catalogo/nuevo"): ("catalogo.nuevo", "Alta de producto"),
    ("POST", "/catalogo/{producto_id}/editar"): ("catalogo.editar", "Cambio de producto"),
    ("POST", "/catalogo/importar"): ("catalogo.importar", "Importación de catálogo (CSV)"),
    ("POST", "/api/productos"): ("catalogo.api", "Alta de producto (API)"),
    # Inventario y compras
    ("POST", "/inventario/{producto_id}/merma"): ("inventario.merma", "Merma"),
    ("POST", "/inventario/{producto_id}/ajuste"): ("inventario.ajuste", "Ajuste de inventario"),
    ("POST", "/inventario/{producto_id}/minimo"): ("inventario.minimo", "Cambio de mínimo"),
    ("POST", "/compras/rfc"): ("compras.rfc", "Proveedor (RFC)"),
    ("POST", "/compras/nueva"): ("compras.nueva", "Nueva compra"),
    ("POST", "/compras/{compra_id}/linea"): ("compras.linea", "Línea de compra"),
    ("POST", "/compras/{compra_id}/linea/{linea_id}/quitar"): (
        "compras.quitar_linea",
        "Quitar línea de compra",
    ),
    ("POST", "/compras/{compra_id}/registrar"): ("compras.registrar", "Registro de compra"),
    ("POST", "/compras/{compra_id}/descartar"): ("compras.descartar", "Descartar compra"),
    ("POST", "/compras/{compra_id}/cancelar"): ("compras.cancelar", "Cancelación de compra"),
    ("POST", "/compras/xml/subir"): ("compras.xml_subir", "Carga de XML de compra"),
    ("POST", "/compras/xml/confirmar"): ("compras.xml_confirmar", "Compra desde XML"),
    ("POST", "/compras/pago/{token}"): ("compras.pago", "Pago a proveedor"),
    ("POST", "/compras/pagos/anular"): ("compras.pago_anular", "Anulación de pago a proveedor"),
    ("POST", "/compras/nota/{token}"): ("compras.nota", "Nota de crédito"),
    ("POST", "/compras/notas/{nota_id}/cancelar"): (
        "compras.nota_cancelar",
        "Cancelación de nota de crédito",
    ),
    # Fiscal
    ("POST", "/fiscal/{anio}/{mes}/datos"): ("fiscal.datos", "Datos del mes fiscal"),
    ("POST", "/fiscal/isr"): ("fiscal.isr", "Tabla de ISR"),
    ("POST", "/fiscal/depositos"): ("fiscal.deposito", "Depósito de la terminal"),
    ("POST", "/fiscal/depositos/{deposito_id}/borrar"): (
        "fiscal.deposito_borrar",
        "Borrado de depósito de la terminal",
    ),
    ("POST", "/fiscal/global/configuracion"): (
        "global.configuracion",
        "Configuración de factura global",
    ),
    ("POST", "/fiscal/global/preparar"): ("global.preparar", "Preparar factura global"),
    ("POST", "/fiscal/global/{fg_id}/descartar"): ("global.descartar", "Descartar factura global"),
    ("POST", "/fiscal/global/{fg_id}/timbrar"): ("global.timbrar", "Timbrar factura global"),
    ("POST", "/fiscal/global/{fg_id}/bajar-xml"): ("global.bajar_xml", "Bajar XML timbrado"),
    ("POST", "/fiscal/global/{fg_id}/cancelar"): ("global.cancelar", "Cancelar factura global"),
    ("POST", "/ventas/{venta_id}/facturada-aparte"): (
        "ventas.facturada_aparte",
        "Venta facturada aparte",
    ),
    # Asistente y báscula
    ("POST", "/asistente"): ("asistente.pregunta", "Pregunta al asistente"),
    ("POST", "/asistente/agregar"): ("asistente.agregar", "Propuesta del asistente agregada"),
    ("POST", "/bascula/probar"): ("bascula.probar", "Prueba de báscula"),
    # Impresora (fase 15)
    ("POST", "/ventas/{venta_id}/imprimir"): ("ticket.imprimir", "Impresión de ticket de venta"),
    ("POST", "/turnos/{turno_id}/imprimir"): ("ticket.corte", "Impresión de corte"),
    ("POST", "/fiado/{cliente_id}/imprimir"): (
        "ticket.estado_cuenta",
        "Impresión de estado de cuenta",
    ),
    ("POST", "/impresora/prueba"): ("impresora.prueba", "Prueba de impresora"),
    ("POST", "/impresora/cajon"): ("impresora.cajon", "Apertura del cajón sin venta"),
    ("POST", "/impresora/textos"): ("impresora.textos", "Encabezado y pie del ticket"),
    # Respaldos
    ("POST", "/respaldos/crear"): ("respaldo.crear", "Respaldo manual"),
    ("POST", "/respaldos/probar"): ("respaldo.probar", "Prueba de restauración"),
    # Piloto (fase 14)
    ("POST", "/piloto/periodo"): ("piloto.periodo", "Fechas del piloto"),
    ("POST", "/piloto/dia"): ("piloto.dia", "Comparación del día con el método actual"),
    ("POST", "/incidencias"): ("piloto.incidencia", "Problema reportado"),
    ("POST", "/incidencias/{incidencia_id}/resolver"): (
        "piloto.resolver",
        "Problema resuelto",
    ),
    # Descargas de datos fiscales (GET que sí se registran)
    ("GET", "/fiscal/global/{fg_id}/xml"): (
        "descarga.global_xml",
        "Descarga de XML de factura global",
    ),
    ("GET", "/fiscal/global/{fg_id}/csv"): (
        "descarga.global_csv",
        "Descarga de CSV de factura global",
    ),
    ("GET", "/fiscal/{anio}/{mes}/resumen.csv"): ("descarga.fiscal", "Descarga del resumen fiscal"),
    ("GET", "/fiscal/{anio}/{mes}/compras.csv"): (
        "descarga.compras",
        "Descarga de compras del mes",
    ),
    ("GET", "/reportes/productos.csv"): ("descarga.productos", "Descarga de reporte de productos"),
}


def registrar(
    sesion: Session,
    accion: str,
    descripcion: str,
    *,
    usuario_id: int | None = None,
    detalle: str | None = None,
    resultado: str = "ok",
    ruta: str | None = None,
    ip: str | None = None,
) -> Bitacora:
    """Agrega un renglón (lo guarda quien hace commit de la sesión)."""
    if detalle and len(detalle) > DETALLE_MAX:
        detalle = detalle[: DETALLE_MAX - 1] + "…"
    b = Bitacora(
        accion=accion,
        descripcion=descripcion,
        usuario_id=usuario_id,
        detalle=detalle,
        resultado=resultado,
        ruta=ruta,
        ip=ip,
    )
    sesion.add(b)
    return b


def anotar(request: Request, texto: str, resultado: str | None = None) -> None:
    """Deja el detalle que se guardará en la bitácora para esta petición."""
    request.state.bitacora_detalle = texto
    if resultado:
        request.state.bitacora_resultado = resultado


def _resultado(request: Request, respuesta: Response) -> str:
    forzado = getattr(request.state, "bitacora_resultado", None)
    if forzado:
        return forzado
    if respuesta.status_code >= 500:
        return "error"
    if respuesta.status_code >= 400:
        return "rechazado"
    aviso = getattr(request.state, "ultimo_aviso", None)
    if aviso and aviso.get("tipo") == "error":
        return "rechazado"
    return "ok"


def _detalle(request: Request) -> str | None:
    nota = getattr(request.state, "bitacora_detalle", None)
    if nota:
        return nota
    aviso = getattr(request.state, "ultimo_aviso", None)
    return aviso["texto"] if aviso else None


def _accion(request: Request) -> tuple[str, str] | None:
    ruta = request.scope.get("route")
    plantilla = getattr(ruta, "path", None)
    if plantilla is None:
        return None
    clave = (request.method, plantilla)
    if clave in ACCIONES:
        return ACCIONES[clave]
    if request.method == "POST":  # una ruta nueva sin describir: se registra de todos modos
        return ("otra", f"POST {plantilla}")
    return None


async def middleware_bitacora(request: Request, call_next) -> Response:
    """Debe ir *dentro* del middleware de sesión (para saber quién era y quién quedó)."""
    if request.method not in ("POST", "GET"):
        return await call_next(request)
    uid_antes = request.session.get("uid") if "session" in request.scope else None
    try:
        respuesta = await call_next(request)
    except Exception:
        _guardar(request, uid_antes, None, "error")
        raise
    _guardar(request, uid_antes, respuesta, None)
    return respuesta


def _guardar(request: Request, uid_antes, respuesta: Response | None, resultado) -> None:
    accion = _accion(request)
    if accion is None:
        return
    uid_despues = request.session.get("uid") if "session" in request.scope else None
    # Quien la ruta señala (p. ej. el usuario de un intento de entrada fallido) manda sobre
    # la sesión que el navegador ya traía.
    uid = getattr(request.state, "bitacora_uid", None) or uid_despues or uid_antes
    try:
        with request.app.state.sesiones() as s:
            registrar(
                s,
                accion[0],
                accion[1],
                usuario_id=uid,
                detalle=_detalle(request),
                resultado=resultado or _resultado(request, respuesta),
                ruta=request.url.path[:200],
                ip=request.client.host if request.client else None,
            )
            s.commit()
    except Exception:  # la bitácora nunca debe tumbar una venta
        log.exception("No se pudo escribir en la bitácora")


# --- Consulta ---------------------------------------------------------------------------------


@dataclass
class Filtro:
    desde: datetime | None = None  # UTC sin zona, inclusive
    hasta: datetime | None = None  # UTC sin zona, exclusivo
    usuario_id: int | None = None
    texto: str = ""
    solo_rechazos: bool = False


def consultar(sesion: Session, f: Filtro, limite: int = 300) -> list[Bitacora]:
    q = select(Bitacora).options(joinedload(Bitacora.usuario))
    if f.desde:
        q = q.where(Bitacora.creado_en >= f.desde)
    if f.hasta:
        q = q.where(Bitacora.creado_en < f.hasta)
    if f.usuario_id:
        q = q.where(Bitacora.usuario_id == f.usuario_id)
    if f.solo_rechazos:
        q = q.where(Bitacora.resultado != "ok")
    if f.texto.strip():
        patron = f"%{f.texto.strip().lower()}%"
        q = q.where(
            or_(
                func.lower(Bitacora.descripcion).like(patron),
                func.lower(Bitacora.detalle).like(patron),
                func.lower(Bitacora.accion).like(patron),
            )
        )
    return list(sesion.scalars(q.order_by(Bitacora.id.desc()).limit(limite)))


def usuarios_para_filtro(sesion: Session) -> list[Usuario]:
    return list(sesion.scalars(select(Usuario).order_by(Usuario.nombre)))
