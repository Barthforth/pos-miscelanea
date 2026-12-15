"""Inventario: existencias, kárdex, mermas, ajustes y mínimos.

Reglas:
- Toda variación de existencia pasa por `registrar_movimiento`, que deja el saldo resultante
  en el kárdex. Nunca se escribe `existencia_milesimas` a mano en otro lado.
- La existencia puede quedar negativa (se vendió algo que no se dio de entrada). La caja no
  se bloquea; el inventario lo señala.
- Cantidades en milésimas: piezas × 1000, o gramos para productos por kg.
"""

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from pos.dinero import redondear_a_centavos
from pos.modelos import (
    CAUSAS_MERMA,
    Compra,
    MovimientoInventario,
    Producto,
    Usuario,
    Venta,
)

MAX_PIEZAS_INVENTARIO = 99_999
MAX_GRAMOS_INVENTARIO = 10_000_000  # 10 toneladas: cota contra dedazos
RE_DECIMAL3 = re.compile(r"^\d+(\.\d{1,3})?$")

NOMBRES_TIPO = {
    "venta": "Venta",
    "cancelacion_venta": "Cancelación de venta",
    "compra": "Compra",
    "cancelacion_compra": "Cancelación de compra",
    "merma": "Merma",
    "ajuste": "Ajuste",
}


class ErrorInventario(ValueError):
    pass


# --- Funciones puras ------------------------------------------------------------------------


def parse_cantidad_inventario(texto: str | None, unidad: str, permitir_cero: bool = False) -> int:
    """Texto -> milésimas. Pieza: entero ("24"). Kg: "12.5", "12.5kg" o "750g"."""
    t = (texto or "").strip().lower().replace(" ", "")
    if not t:
        raise ErrorInventario("Captura la cantidad.")
    minimo = 0 if permitir_cero else 1
    if unidad == "pieza":
        if not t.isdigit():
            raise ErrorInventario(f"Cantidad inválida: {texto!r} (piezas enteras)")
        n = int(t)
        if not minimo <= n <= MAX_PIEZAS_INVENTARIO:
            raise ErrorInventario(f"Cantidad fuera de rango: {texto!r}")
        return n * 1000
    if unidad != "kg":
        raise ErrorInventario(f"Unidad desconocida: {unidad}")
    if t.endswith("kg"):
        t = t[:-2]
    if t.endswith("g"):
        if not t[:-1].isdigit():
            raise ErrorInventario(f"Peso inválido: {texto!r}")
        gramos = int(t[:-1])
    elif RE_DECIMAL3.match(t):
        gramos = int(Decimal(t) * 1000)
    else:
        raise ErrorInventario(f"Peso inválido: {texto!r} (usa punto decimal, máximo 3 decimales)")
    if not minimo <= gramos <= MAX_GRAMOS_INVENTARIO:
        raise ErrorInventario(f"Peso fuera de rango: {texto!r}")
    return gramos


def parse_factor(texto: str | None) -> int:
    """Unidades de venta por cada unidad del proveedor -> milésimas. "24" -> 24000."""
    t = (texto or "").strip()
    if not RE_DECIMAL3.match(t):
        raise ErrorInventario(f"Factor inválido: {texto!r} (número con punto decimal)")
    try:
        f = int(Decimal(t) * 1000)
    except InvalidOperation as e:
        raise ErrorInventario(f"Factor inválido: {texto!r}") from e
    if not 1 <= f <= 100_000_000:
        raise ErrorInventario(f"Factor fuera de rango: {texto!r}")
    return f


def texto_cantidad(milesimas: int | None, unidad: str) -> str:
    """Para mostrar y para prellenar formularios: 24000 -> '24'; 12500 (kg) -> '12.500'."""
    if milesimas is None:
        return ""
    if unidad == "pieza" and milesimas % 1000 == 0:
        return str(milesimas // 1000)
    return f"{Decimal(milesimas) / 1000:.3f}"


def costo_unitario(importe_centavos: int, cantidad_milesimas: int) -> int:
    """Costo por pieza o por kg: importe / cantidad, redondeado a centavos."""
    if cantidad_milesimas <= 0:
        raise ErrorInventario("Cantidad debe ser mayor que cero.")
    return redondear_a_centavos(Decimal(importe_centavos) * 1000 / cantidad_milesimas)


def valor_existencia(existencia_milesimas: int, costo_centavos: int | None) -> int:
    """Valor a costo de lo que hay (las existencias negativas valen 0)."""
    if not costo_centavos or existencia_milesimas <= 0:
        return 0
    return redondear_a_centavos(Decimal(existencia_milesimas) * costo_centavos / 1000)


# --- Movimientos ----------------------------------------------------------------------------


def registrar_movimiento(
    sesion: Session,
    producto: Producto,
    tipo: str,
    cantidad_milesimas: int,
    *,
    usuario: Usuario | None = None,
    venta: Venta | None = None,
    compra: Compra | None = None,
    costo_unitario_centavos: int | None = None,
    causa: str | None = None,
    motivo: str | None = None,
) -> MovimientoInventario:
    if cantidad_milesimas == 0:
        raise ErrorInventario("Movimiento sin cantidad.")
    producto.existencia_milesimas = (producto.existencia_milesimas or 0) + cantidad_milesimas
    mov = MovimientoInventario(
        producto_id=producto.id,
        tipo=tipo,
        cantidad_milesimas=cantidad_milesimas,
        existencia_resultante_milesimas=producto.existencia_milesimas,
        costo_unitario_centavos=costo_unitario_centavos,
        causa=causa,
        motivo=motivo,
        venta_id=venta.id if venta else None,
        compra_id=compra.id if compra else None,
        usuario_id=usuario.id if usuario else None,
    )
    sesion.add(mov)
    sesion.flush()
    return mov


def salida_por_venta(sesion: Session, venta: Venta, usuario: Usuario | None) -> None:
    for lin in venta.lineas:
        p = sesion.get(Producto, lin.producto_id)
        registrar_movimiento(
            sesion,
            p,
            "venta",
            -lin.cantidad_milesimas,
            usuario=usuario,
            venta=venta,
            costo_unitario_centavos=lin.costo_unitario_centavos,
        )


def entrada_por_cancelacion_venta(sesion: Session, venta: Venta, usuario: Usuario) -> None:
    """Regresa la mercancía. Solo si la venta sí descontó (ventas anteriores a la fase 5 no)."""
    salidas = sesion.scalars(
        select(MovimientoInventario).where(
            MovimientoInventario.venta_id == venta.id, MovimientoInventario.tipo == "venta"
        )
    ).all()
    for mov in salidas:
        registrar_movimiento(
            sesion,
            sesion.get(Producto, mov.producto_id),
            "cancelacion_venta",
            -mov.cantidad_milesimas,
            usuario=usuario,
            venta=venta,
        )


def registrar_merma(
    sesion: Session,
    producto: Producto,
    cantidad_texto: str,
    causa: str,
    motivo: str | None,
    usuario: Usuario,
) -> MovimientoInventario:
    if causa not in CAUSAS_MERMA:
        raise ErrorInventario("Elige la causa de la merma.")
    cantidad = parse_cantidad_inventario(cantidad_texto, producto.unidad_venta)
    motivo = (motivo or "").strip()[:300] or None
    return registrar_movimiento(
        sesion,
        producto,
        "merma",
        -cantidad,
        usuario=usuario,
        causa=causa,
        motivo=motivo,
        costo_unitario_centavos=producto.costo_centavos,
    )


def ajustar_existencia(
    sesion: Session, producto: Producto, contada_texto: str, motivo: str, usuario: Usuario
) -> MovimientoInventario:
    """Fija la existencia a lo contado; el kárdex guarda la diferencia."""
    if not usuario.es_dueno:
        raise ErrorInventario("Solo el dueño hace ajustes de inventario.")
    motivo = (motivo or "").strip()
    if len(motivo) < 3:
        raise ErrorInventario("Escribe el motivo del ajuste (p. ej. «Inventario inicial»).")
    contada = parse_cantidad_inventario(contada_texto, producto.unidad_venta, permitir_cero=True)
    diferencia = contada - producto.existencia_milesimas
    if diferencia == 0:
        raise ErrorInventario("La existencia ya es esa; no hay nada que ajustar.")
    return registrar_movimiento(
        sesion,
        producto,
        "ajuste",
        diferencia,
        usuario=usuario,
        motivo=motivo[:300],
        costo_unitario_centavos=producto.costo_centavos,
    )


def fijar_minimo(sesion: Session, producto: Producto, texto: str) -> None:
    t = (texto or "").strip()
    producto.minimo_milesimas = (
        None if not t else parse_cantidad_inventario(t, producto.unidad_venta, permitir_cero=True)
    )
    sesion.flush()


# --- Consultas ------------------------------------------------------------------------------


def kardex(sesion: Session, producto: Producto, limite: int = 200) -> list[MovimientoInventario]:
    return list(
        sesion.scalars(
            select(MovimientoInventario)
            .where(MovimientoInventario.producto_id == producto.id)
            .order_by(MovimientoInventario.id.desc())
            .limit(limite)
        )
    )


@dataclass
class ResumenInventario:
    productos: int
    por_acabarse: int
    negativos: int
    valor_centavos: int
    sin_costo: int


def listar(sesion: Session, q: str = "", filtro: str = "") -> list[Producto]:
    stmt = select(Producto).where(Producto.activo.is_(True))
    q = q.strip()
    if q:
        stmt = stmt.where(
            or_(
                Producto.nombre.ilike(f"%{q}%"),
                Producto.codigo_barras == q,
                func.lower(Producto.codigo_interno) == q.lower(),
            )
        )
    if filtro == "acabarse":
        stmt = stmt.where(
            Producto.minimo_milesimas.is_not(None),
            Producto.existencia_milesimas <= Producto.minimo_milesimas,
        )
    elif filtro == "negativos":
        stmt = stmt.where(Producto.existencia_milesimas < 0)
    return list(sesion.scalars(stmt.order_by(Producto.nombre)).unique())


def contar_por_acabarse(sesion: Session) -> int:
    return sesion.scalar(
        select(func.count())
        .select_from(Producto)
        .where(
            Producto.activo.is_(True),
            Producto.minimo_milesimas.is_not(None),
            Producto.existencia_milesimas <= Producto.minimo_milesimas,
        )
    )


def resumen(sesion: Session) -> ResumenInventario:
    productos = list(sesion.scalars(select(Producto).where(Producto.activo.is_(True))).unique())
    return ResumenInventario(
        productos=len(productos),
        por_acabarse=sum(p.por_acabarse for p in productos),
        negativos=sum(p.existencia_milesimas < 0 for p in productos),
        valor_centavos=sum(
            valor_existencia(p.existencia_milesimas, p.costo_centavos) for p in productos
        ),
        sin_costo=sum(p.costo_centavos is None for p in productos),
    )
