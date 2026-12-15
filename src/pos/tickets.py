"""Contenido de los tickets impresos (fase 15): venta, corte de turno y estado de cuenta.

Solo acomoda datos que ya están guardados (totales y desglose congelados al cobrar o al
cortar). No calcula impuestos.
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from pos.dinero import a_texto
from pos.factura_global import config_global
from pos.fiado import estado_de_cuenta, saldo
from pos.impresora import Documento
from pos.modelos import Cliente, Configuracion, Turno, Venta
from pos.turnos import calcular_corte
from pos.ventas import FORMAS_PAGO, formato_cantidad

CLAVE_ENCABEZADO = "ticket_encabezado"
CLAVE_PIE = "ticket_pie"
PIE_OMISION = "¡Gracias por su compra!"
ENCABEZADO_MAX = 400
MOVIMIENTOS_ESTADO = 15


def _local(dt: datetime | None, zona: str) -> str:
    if dt is None:
        return ""
    return dt.replace(tzinfo=UTC).astimezone(ZoneInfo(zona)).strftime("%d/%m/%Y %H:%M")


def textos(sesion: Session) -> tuple[str, str]:
    enc = sesion.get(Configuracion, CLAVE_ENCABEZADO)
    pie = sesion.get(Configuracion, CLAVE_PIE)
    return (enc.valor if enc else ""), (pie.valor if pie else PIE_OMISION)


def guardar_textos(sesion: Session, encabezado: str, pie: str) -> None:
    def limpio(t: str) -> str:
        renglones = [" ".join(r.split()) for r in (t or "").splitlines()]
        return "\n".join(r for r in renglones if r)[:ENCABEZADO_MAX]

    for clave, valor, desc in (
        (CLAVE_ENCABEZADO, limpio(encabezado), "Encabezado del ticket impreso"),
        (CLAVE_PIE, limpio(pie), "Pie del ticket impreso"),
    ):
        c = sesion.get(Configuracion, clave)
        if c is None:
            sesion.add(Configuracion(clave=clave, valor=valor, descripcion=desc))
        else:
            c.valor = valor
    sesion.flush()


def _encabezado(doc: Documento, sesion: Session) -> None:
    enc, _ = textos(sesion)
    renglones = enc.splitlines()
    if renglones:
        doc.linea(renglones[0], alinear="centro", negrita=True, grande=True)
        for r in renglones[1:]:
            doc.linea(r, alinear="centro")
    rfc = config_global(sesion).rfc
    if rfc:
        doc.linea(f"RFC: {rfc}", alinear="centro")
    doc.separador()


def _pie(doc: Documento, sesion: Session) -> None:
    _, pie = textos(sesion)
    if pie:
        doc.linea()
        for r in pie.splitlines():
            doc.linea(r, alinear="centro")


def ticket_venta(doc: Documento, sesion: Session, v: Venta, zona: str) -> Documento:
    _encabezado(doc, sesion)
    if v.impresiones > 1:
        doc.linea("*** REIMPRESIÓN ***", alinear="centro", negrita=True)
    if v.estado == "cancelada":
        doc.linea("*** VENTA CANCELADA ***", alinear="centro", negrita=True)
    doc.izq_der(f"Ticket {v.id}", _local(v.pagada_en, zona))
    doc.linea(f"Atendió: {v.usuario.nombre}")
    doc.separador()
    for ln in v.lineas:
        cant = formato_cantidad(ln.cantidad_milesimas, ln.unidad_venta)
        unidad = " x" if ln.unidad_venta == "pieza" else ""  # «0.750 kg» ya trae la unidad
        doc.linea(f"{cant}{unidad} {ln.descripcion}")
        precio = a_texto(ln.precio_unitario_centavos) + ("/kg" if ln.unidad_venta == "kg" else "")
        doc.izq_der(f"   {precio}", a_texto(ln.importe_centavos))
    doc.separador()
    doc.izq_der("TOTAL", a_texto(v.total_centavos), negrita=True, grande=True)
    cambio = 0
    for p in v.pagos:
        doc.izq_der(FORMAS_PAGO.get(p.forma, p.forma), a_texto(p.monto_centavos))
        if p.recibido_centavos is not None and p.recibido_centavos != p.monto_centavos:
            doc.izq_der("  Recibido", a_texto(p.recibido_centavos))
        cambio += p.cambio_centavos
    if cambio:
        doc.izq_der("Cambio", a_texto(cambio), negrita=True)
    doc.linea()
    partes = []
    if v.total16_centavos:
        partes.append(f"Tasa 16%: {a_texto(v.total16_centavos)} (IVA {a_texto(v.iva16_centavos)})")
    if v.total0_centavos:
        partes.append(f"Tasa 0%: {a_texto(v.total0_centavos)}")
    if partes:
        doc.linea("IVA incluido. " + " · ".join(partes))
    if v.cliente is not None:
        doc.separador()
        doc.linea(f"Fiado a: {v.cliente.nombre}", negrita=True)
        doc.izq_der("Saldo actual", a_texto(saldo(sesion, v.cliente)))
    _pie(doc, sesion)
    return doc


def ticket_corte(doc: Documento, sesion: Session, t: Turno, zona: str) -> Documento:
    c = calcular_corte(sesion, t)
    _encabezado(doc, sesion)
    doc.linea(f"CORTE DE CAJA · Turno {t.id}", alinear="centro", negrita=True)

    def corta(dt):  # «05/12 17:10»: cabe en un renglón de 58 mm
        texto = _local(dt, zona)
        return texto[:5] + texto[10:]

    doc.linea(f"Abrió: {t.abierto_por.nombre} {corta(t.abierto_en)}")
    if t.cerrado_en:
        doc.linea(f"Cerró: {t.cerrado_por.nombre} {corta(t.cerrado_en)}")
    else:
        doc.linea("Turno abierto (corte parcial)", negrita=True)
    doc.separador()
    doc.izq_der(f"Ventas ({c.tickets} tickets)", a_texto(c.ventas))
    if c.tickets_cancelados:
        doc.izq_der("Cancelaciones", str(c.tickets_cancelados))
    for forma in ("efectivo", "tarjeta", "transferencia"):
        if c.neto(forma):
            doc.izq_der(f"  {FORMAS_PAGO[forma]}", a_texto(c.neto(forma)))
    if c.fiado_otorgado:
        doc.izq_der("  Fiado (no es dinero)", a_texto(c.fiado_otorgado))
    if c.abonos_total:
        doc.izq_der("Abonos de fiado", a_texto(c.abonos_total))
    doc.separador()
    doc.izq_der("Fondo", a_texto(c.fondo))
    if c.entradas:
        doc.izq_der("Entradas de efectivo", a_texto(c.entradas))
    if c.retiros:
        doc.izq_der("Retiros de efectivo", "-" + a_texto(c.retiros))
    esperado = (
        t.efectivo_esperado_centavos
        if t.efectivo_esperado_centavos is not None
        else c.efectivo_esperado
    )
    doc.izq_der("Efectivo esperado", a_texto(esperado), negrita=True)
    if t.efectivo_contado_centavos is not None:
        doc.izq_der("Efectivo contado", a_texto(t.efectivo_contado_centavos), negrita=True)
        dif = t.diferencia_efectivo or 0
        etiqueta = "Sobrante" if dif > 0 else "Faltante" if dif < 0 else "Diferencia"
        doc.izq_der(etiqueta, a_texto(abs(dif)), negrita=True)
    tarjeta = (
        t.tarjeta_esperada_centavos
        if t.tarjeta_esperada_centavos is not None
        else c.tarjeta_esperada
    )
    if tarjeta or t.tarjeta_terminal_centavos:
        doc.izq_der("Tarjeta esperada", a_texto(tarjeta))
        if t.tarjeta_terminal_centavos is not None:
            doc.izq_der("Tarjeta en terminal", a_texto(t.tarjeta_terminal_centavos))
    if t.notas:
        doc.linea(f"Notas: {t.notas}")
    doc.linea()
    doc.linea("Firma: ______________________", alinear="centro")
    return doc


def ticket_estado_cuenta(
    doc: Documento, sesion: Session, cliente: Cliente, zona: str, ahora: datetime
) -> Documento:
    _encabezado(doc, sesion)
    doc.linea("ESTADO DE CUENTA", alinear="centro", negrita=True)
    doc.linea(cliente.nombre, alinear="centro", negrita=True)
    doc.linea(f"Al {_local(ahora, zona)}", alinear="centro")
    doc.separador()
    movs = [m for m in estado_de_cuenta(sesion, cliente) if m.vigente]
    if len(movs) > MOVIMIENTOS_ESTADO:
        doc.linea(f"(últimos {MOVIMIENTOS_ESTADO} movimientos)")
        movs = movs[-MOVIMIENTOS_ESTADO:]
    for m in movs:
        fecha = _local(m.fecha, zona)[:5]
        if m.cargo:
            doc.izq_der(f"{fecha} {m.descripcion}", "+" + a_texto(m.cargo))
        else:
            doc.izq_der(f"{fecha} {m.descripcion}", "-" + a_texto(m.abono))
    doc.separador()
    doc.izq_der("DEBE", a_texto(saldo(sesion, cliente)), negrita=True, grande=True)
    _pie(doc, sesion)
    return doc


def ticket_prueba(doc: Documento, sesion: Session, descripcion: str) -> Documento:
    _encabezado(doc, sesion)
    doc.linea("PRUEBA DE IMPRESIÓN", alinear="centro", negrita=True)
    doc.linea(descripcion)
    doc.linea("Acentos: áéíóú ÁÉÍÓÚ ñÑ ü ¿? ¡!")
    doc.linea("1234567890" * 5)
    doc.izq_der("Izquierda", "Derecha")
    doc.linea("Letra grande", grande=True)
    doc.linea("Si ves bien los acentos y el corte, ya quedó.")
    return doc
