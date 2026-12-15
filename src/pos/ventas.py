"""Caja: tickets, cantidades, desglose de IVA, cobro y cancelación.

Convenciones:
- Cantidades en milésimas (entero): 1 pieza = 1000; 0.750 kg = 750 (gramos).
- Importe de línea = precio con IVA × cantidad, redondeado a centavos.
- Desglose por ticket y por tasa (precios con IVA incluido):
      base16 = redondear(total16 / 1.16)   iva16 = total16 − base16   (base0 = total0)
  Así base + IVA siempre suma exactamente lo cobrado. Cada ticket será un concepto de
  la factura global (fase 8). El criterio de redondeo lo confirma el contador (D-006).
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from pos.catalogo import buscar_productos, por_codigo
from pos.dinero import a_texto, redondear_a_centavos
from pos.fiado import ErrorFiado, puede_cancelarse, validar_fiado
from pos.inventario import entrada_por_cancelacion_venta, salida_por_venta
from pos.modelos import Cliente, Pago, Producto, Usuario, Venta, VentaLinea, ahora_utc
from pos.turnos import asegurar_turno

MAX_PIEZAS = 999
MAX_GRAMOS = 100_000  # 100 kg
FORMAS_PAGO = {
    "efectivo": "Efectivo",
    "tarjeta": "Tarjeta",
    "transferencia": "Transferencia",
    "fiado": "Fiado",
}
DIVISOR_16 = Decimal("1.16")

RE_KG = re.compile(r"^\d+(\.\d{1,3})?$")
RE_GRAMOS = re.compile(r"^\d+$")


class ErrorVenta(ValueError):
    pass


# --- Funciones puras ------------------------------------------------------------------------


def parse_cantidad(texto: str | None, unidad: str) -> int:
    """Texto capturado -> milésimas. Pieza: entero ("3"). Kg: "0.750", "1.5kg" o "750g"."""
    t = (texto or "").strip().lower().replace(" ", "")
    if unidad == "pieza":
        if not t:
            return 1000
        if not t.isdigit() or not 1 <= int(t) <= MAX_PIEZAS:
            raise ErrorVenta(f"Cantidad de piezas inválida: {texto!r} (entero de 1 a {MAX_PIEZAS})")
        return int(t) * 1000
    if unidad != "kg":
        raise ErrorVenta(f"Unidad desconocida: {unidad}")
    if not t:
        raise ErrorVenta("Se vende por kilo: captura el peso (p. ej. 0.750 o 750g).")
    if t.endswith("kg"):
        t = t[:-2]
    elif t.endswith("g"):
        g = t[:-1]
        if not RE_GRAMOS.match(g):
            raise ErrorVenta(f"Peso inválido: {texto!r}")
        gramos = int(g)
        if not 1 <= gramos <= MAX_GRAMOS:
            raise ErrorVenta(f"Peso fuera de rango: {texto!r}")
        return gramos
    if not RE_KG.match(t):
        raise ErrorVenta(f"Peso inválido: {texto!r} (usa punto decimal, máximo 3 decimales)")
    try:
        gramos = int(Decimal(t) * 1000)
    except InvalidOperation as e:
        raise ErrorVenta(f"Peso inválido: {texto!r}") from e
    if not 1 <= gramos <= MAX_GRAMOS:
        raise ErrorVenta(f"Peso fuera de rango: {texto!r}")
    return gramos


def formato_cantidad(milesimas: int, unidad: str) -> str:
    if unidad == "pieza":
        return str(milesimas // 1000)
    return f"{Decimal(milesimas) / 1000:.3f} kg"


def importe_linea(precio_centavos: int, milesimas: int) -> int:
    return redondear_a_centavos(Decimal(precio_centavos) * milesimas / 1000)


@dataclass(frozen=True)
class Desglose:
    total16: int = 0
    base16: int = 0
    iva16: int = 0
    total0: int = 0

    @property
    def total(self) -> int:
        return self.total16 + self.total0


def desglose(lineas: list[tuple[str, int]]) -> Desglose:
    """[(tasa, importe con IVA), ...] -> totales por tasa con base e IVA."""
    total16 = sum(imp for tasa, imp in lineas if tasa == "16")
    total0 = sum(imp for tasa, imp in lineas if tasa == "0")
    base16 = redondear_a_centavos(Decimal(total16) / DIVISOR_16)
    return Desglose(total16=total16, base16=base16, iva16=total16 - base16, total0=total0)


def separar_entrada(texto: str) -> tuple[str | None, str]:
    """'3*7500000000001' -> ('3', '7500000000001'); '0.5*JIT' -> ('0.5', 'JIT')."""
    t = (texto or "").strip()
    if "*" in t:
        cantidad, _, codigo = t.partition("*")
        return cantidad.strip() or None, codigo.strip()
    return None, t


@dataclass
class PagoCalculado:
    forma: str
    monto: int
    recibido: int | None = None
    cambio: int = 0


@dataclass
class ResultadoCobro:
    pagos: list[PagoCalculado] = field(default_factory=list)

    @property
    def cambio(self) -> int:
        return sum(p.cambio for p in self.pagos)


def calcular_pago(
    total: int, efectivo_recibido: int = 0, tarjeta: int = 0, transferencia: int = 0
) -> ResultadoCobro:
    """Reparte el total entre formas de pago. Solo el efectivo da cambio."""
    if total <= 0:
        raise ErrorVenta("El ticket está vacío.")
    if min(efectivo_recibido, tarjeta, transferencia) < 0:
        raise ErrorVenta("Los montos no pueden ser negativos.")
    no_efectivo = tarjeta + transferencia
    if no_efectivo > total:
        raise ErrorVenta(
            f"Tarjeta + transferencia ({a_texto(no_efectivo)}) exceden el total ({a_texto(total)})."
        )
    r = ResultadoCobro()
    if tarjeta:
        r.pagos.append(PagoCalculado("tarjeta", tarjeta))
    if transferencia:
        r.pagos.append(PagoCalculado("transferencia", transferencia))
    falta = total - no_efectivo
    if falta > 0:
        if efectivo_recibido < falta:
            raise ErrorVenta(f"Falta {a_texto(falta - efectivo_recibido)} por cobrar.")
        r.pagos.append(
            PagoCalculado("efectivo", falta, efectivo_recibido, efectivo_recibido - falta)
        )
    elif efectivo_recibido:
        raise ErrorVenta("Ya está cubierto con tarjeta/transferencia; no captures efectivo.")
    return r


def limites_dia_utc(dia: date, zona: str) -> tuple[datetime, datetime]:
    """Inicio y fin (UTC sin zona) del día local `dia`."""
    tz = ZoneInfo(zona)
    inicio = datetime.combine(dia, time.min, tzinfo=tz)
    fin = inicio + timedelta(days=1)
    utc = ZoneInfo("UTC")
    return (
        inicio.astimezone(utc).replace(tzinfo=None),
        fin.astimezone(utc).replace(tzinfo=None),
    )


# --- Ticket abierto -------------------------------------------------------------------------


def desglose_de(venta: Venta) -> Desglose:
    return desglose([(lin.tasa_iva, lin.importe_centavos) for lin in venta.lineas])


def venta_abierta(sesion: Session, usuario: Usuario) -> Venta:
    """El ticket abierto del usuario; si no hay, lo crea."""
    v = sesion.scalar(
        select(Venta)
        .where(Venta.usuario_id == usuario.id, Venta.estado == "abierta")
        .order_by(Venta.id)
    )
    if v is None:
        v = Venta(usuario_id=usuario.id, estado="abierta")
        sesion.add(v)
        sesion.flush()
    return v


def _exigir_abierta(venta: Venta) -> None:
    if venta.estado != "abierta":
        raise ErrorVenta("Este ticket ya no está abierto.")


def agregar_producto(
    sesion: Session, venta: Venta, producto: Producto, cantidad_texto: str | None = None
) -> VentaLinea:
    _exigir_abierta(venta)
    if not producto.activo:
        raise ErrorVenta(f"«{producto.nombre}» está inactivo.")
    try:
        milesimas = parse_cantidad(cantidad_texto, producto.unidad_venta)
    except ErrorVenta as e:
        raise ErrorVenta(f"{producto.nombre}: {e}") from e

    if producto.unidad_venta == "pieza":
        for lin in venta.lineas:
            if (
                lin.producto_id == producto.id
                and lin.precio_unitario_centavos == producto.precio_centavos
            ):
                nueva = lin.cantidad_milesimas + milesimas
                if nueva > MAX_PIEZAS * 1000:
                    raise ErrorVenta(f"Máximo {MAX_PIEZAS} piezas por renglón.")
                lin.cantidad_milesimas = nueva
                lin.importe_centavos = importe_linea(lin.precio_unitario_centavos, nueva)
                sesion.flush()
                return lin

    lin = VentaLinea(
        producto_id=producto.id,
        descripcion=producto.nombre,
        unidad_venta=producto.unidad_venta,
        cantidad_milesimas=milesimas,
        precio_unitario_centavos=producto.precio_centavos,
        tasa_iva=producto.tasa_iva,
        importe_centavos=importe_linea(producto.precio_centavos, milesimas),
    )
    venta.lineas.append(lin)
    sesion.flush()
    return lin


def agregar_por_entrada(
    sesion: Session, venta: Venta, entrada: str, cantidad_texto: str | None = None
) -> VentaLinea | list[Producto]:
    """Escaneo o texto. Acepta 'N*código'. Si no es un código, busca por nombre:
    con una coincidencia la agrega; con varias devuelve la lista para elegir."""
    cant_prefijo, codigo = separar_entrada(entrada)
    if not codigo:
        raise ErrorVenta("Escanea un código o escribe un nombre.")
    cantidad = cant_prefijo or (cantidad_texto or "").strip() or None
    producto = por_codigo(sesion, codigo)
    if producto is None:
        candidatos = buscar_productos(sesion, codigo, limite=15)
        if not candidatos:
            raise ErrorVenta(f"No se encontró «{codigo}».")
        if len(candidatos) > 1:
            return candidatos
        producto = candidatos[0]
    return agregar_producto(sesion, venta, producto, cantidad)


def linea_de(sesion: Session, usuario: Usuario, linea_id: int) -> VentaLinea:
    lin = sesion.get(VentaLinea, linea_id)
    if lin is None or lin.venta.usuario_id != usuario.id or lin.venta.estado != "abierta":
        raise ErrorVenta("Renglón no encontrado en tu ticket.")
    return lin


def cambiar_cantidad(sesion: Session, linea: VentaLinea, texto: str) -> None:
    _exigir_abierta(linea.venta)
    milesimas = parse_cantidad(texto, linea.unidad_venta)
    linea.cantidad_milesimas = milesimas
    linea.importe_centavos = importe_linea(linea.precio_unitario_centavos, milesimas)
    sesion.flush()


def quitar_linea(sesion: Session, linea: VentaLinea) -> None:
    venta = linea.venta
    _exigir_abierta(venta)
    venta.lineas.remove(linea)
    sesion.flush()


def vaciar(sesion: Session, venta: Venta) -> None:
    _exigir_abierta(venta)
    venta.lineas.clear()
    sesion.flush()


def poner_en_espera(sesion: Session, venta: Venta, etiqueta: str | None) -> None:
    _exigir_abierta(venta)
    if not venta.lineas:
        raise ErrorVenta("El ticket está vacío.")
    venta.estado = "en_espera"
    venta.etiqueta = (etiqueta or "").strip()[:60] or f"Ticket {venta.id}"
    sesion.flush()


def en_espera(sesion: Session) -> list[Venta]:
    return list(sesion.scalars(select(Venta).where(Venta.estado == "en_espera").order_by(Venta.id)))


def recuperar(sesion: Session, usuario: Usuario, venta_id: int) -> Venta:
    """Retoma un ticket en espera. Si el ticket actual tiene renglones, se pone en espera."""
    v = sesion.get(Venta, venta_id)
    if v is None or v.estado != "en_espera":
        raise ErrorVenta("Ese ticket ya no está en espera.")
    actual = venta_abierta(sesion, usuario)
    if actual.lineas:
        poner_en_espera(sesion, actual, None)
    else:
        sesion.delete(actual)
    v.estado = "abierta"
    v.usuario_id = usuario.id
    sesion.flush()
    return v


# --- Cobro y cancelación --------------------------------------------------------------------


def cobrar(
    sesion: Session,
    venta: Venta,
    efectivo_recibido: int = 0,
    tarjeta: int = 0,
    transferencia: int = 0,
    ahora: datetime | None = None,
    cliente: Cliente | None = None,
    fiar: bool = False,
) -> ResultadoCobro:
    """Cobra el ticket. Con ``fiar=True`` se fía completo a ``cliente`` (fase 12)."""
    _exigir_abierta(venta)
    d = desglose_de(venta)
    if fiar:
        if efectivo_recibido or tarjeta or transferencia:
            raise ErrorVenta(
                "Al fiar no se captura dinero: si deja algo a cuenta, regístralo como abono."
            )
        if d.total <= 0:
            raise ErrorVenta("El ticket está vacío.")
        try:
            venta.cliente_id = validar_fiado(sesion, cliente, d.total).id
        except ErrorFiado as e:
            raise ErrorVenta(str(e)) from e
        r = ResultadoCobro([PagoCalculado("fiado", d.total)])
    else:
        r = calcular_pago(d.total, efectivo_recibido, tarjeta, transferencia)
    for p in r.pagos:
        venta.pagos.append(
            Pago(
                forma=p.forma,
                monto_centavos=p.monto,
                recibido_centavos=p.recibido,
                cambio_centavos=p.cambio,
            )
        )
    venta.total_centavos = d.total
    venta.total16_centavos = d.total16
    venta.base16_centavos = d.base16
    venta.iva16_centavos = d.iva16
    venta.total0_centavos = d.total0
    venta.estado = "pagada"
    venta.pagada_en = ahora or ahora_utc()
    venta.turno_id = asegurar_turno(sesion, venta.usuario).id
    for lin in venta.lineas:  # costo congelado: la utilidad no cambia si luego sube el costo
        lin.costo_unitario_centavos = sesion.get(Producto, lin.producto_id).costo_centavos
    sesion.flush()
    salida_por_venta(sesion, venta, venta.usuario)
    return r


def cancelar_venta(
    sesion: Session, venta: Venta, dueno: Usuario, motivo: str, ahora: datetime | None = None
) -> None:
    if not dueno.es_dueno:
        raise ErrorVenta("Solo el dueño autoriza cancelaciones.")
    if venta.estado != "pagada":
        raise ErrorVenta("Solo se pueden cancelar ventas cobradas.")
    motivo = (motivo or "").strip()
    if len(motivo) < 3:
        raise ErrorVenta("Escribe el motivo de la cancelación.")
    if impedimento := puede_cancelarse(venta):
        raise ErrorVenta(impedimento)
    venta.estado = "cancelada"
    venta.cancelada_en = ahora or ahora_utc()
    venta.cancelada_por_id = dueno.id
    venta.motivo_cancelacion = motivo[:300]
    # La devolución sale de la caja del turno abierto ahora (puede no ser el del cobro).
    venta.turno_cancelacion_id = asegurar_turno(sesion, dueno).id
    sesion.flush()
    entrada_por_cancelacion_venta(sesion, venta, dueno)


# --- Consultas ------------------------------------------------------------------------------


def ventas_del_dia(sesion: Session, dia: date, zona: str) -> list[Venta]:
    """Ventas cobradas (incluye canceladas) cuyo cobro cae en el día local."""
    inicio, fin = limites_dia_utc(dia, zona)
    return list(
        sesion.scalars(
            select(Venta)
            .where(
                Venta.estado.in_(("pagada", "cancelada")),
                Venta.pagada_en >= inicio,
                Venta.pagada_en < fin,
            )
            .order_by(Venta.pagada_en.desc())
        )
    )


@dataclass
class Resumen:
    tickets: int = 0
    canceladas: int = 0
    total: int = 0
    total16: int = 0
    iva16: int = 0
    total0: int = 0
    por_forma: dict[str, int] = field(default_factory=lambda: dict.fromkeys(FORMAS_PAGO, 0))


def resumir(ventas: list[Venta]) -> Resumen:
    r = Resumen()
    for v in ventas:
        if v.estado == "cancelada":
            r.canceladas += 1
            continue
        r.tickets += 1
        r.total += v.total_centavos
        r.total16 += v.total16_centavos
        r.iva16 += v.iva16_centavos
        r.total0 += v.total0_centavos
        for p in v.pagos:
            r.por_forma[p.forma] += p.monto_centavos
    return r
