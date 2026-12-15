"""Reportes de gestión: ventas por día, utilidad por producto y categoría, productos sin
movimiento y mermas.

Son reportes para decidir (qué conviene vender, qué está parado), **no** reportes fiscales:
- La venta sin IVA se calcula por renglón (importe / 1.16 en tasa 16%). Puede diferir por
  centavos del desglose por ticket que se usa para el IVA (D-012); el fiscal es la fase 7.
- El costo es el que tenía el producto al cobrar (se congela en el renglón). Los renglones sin
  costo no entran a la utilidad: se reportan aparte para no inflar el margen.
- Los periodos son días locales completos (de 00:00 del primer día a 23:59 del último).
"""

import csv
import io
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pos.dinero import a_decimal, redondear_a_centavos
from pos.inventario import valor_existencia
from pos.modelos import (
    CAUSAS_MERMA,
    Categoria,
    MovimientoInventario,
    Producto,
    Venta,
    VentaLinea,
)
from pos.ventas import DIVISOR_16, FORMAS_PAGO, limites_dia_utc

MAX_DIAS_PERIODO = 400
SIN_CATEGORIA = "Sin categoría"


class ErrorReporte(ValueError):
    pass


# --- Periodos -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Periodo:
    desde: date
    hasta: date  # inclusive

    @property
    def dias(self) -> int:
        return (self.hasta - self.desde).days + 1


def periodo(desde: date, hasta: date) -> Periodo:
    if hasta < desde:
        raise ErrorReporte("La fecha final es anterior a la inicial.")
    p = Periodo(desde, hasta)
    if p.dias > MAX_DIAS_PERIODO:
        raise ErrorReporte(f"El periodo no puede pasar de {MAX_DIAS_PERIODO} días.")
    return p


def periodos_rapidos(hoy: date) -> dict[str, Periodo]:
    inicio_mes = hoy.replace(day=1)
    fin_mes_pasado = inicio_mes - timedelta(days=1)
    return {
        "Hoy": Periodo(hoy, hoy),
        "Ayer": Periodo(hoy - timedelta(days=1), hoy - timedelta(days=1)),
        "Últimos 7 días": Periodo(hoy - timedelta(days=6), hoy),
        "Este mes": Periodo(inicio_mes, hoy),
        "Mes pasado": Periodo(fin_mes_pasado.replace(day=1), fin_mes_pasado),
    }


def _limites(p: Periodo, zona: str) -> tuple[datetime, datetime]:
    inicio, _ = limites_dia_utc(p.desde, zona)
    _, fin = limites_dia_utc(p.hasta, zona)
    return inicio, fin


def _dia_local(dt: datetime, zona: str) -> date:
    return dt.replace(tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(zona)).date()


# --- Funciones puras ------------------------------------------------------------------------


def base_sin_iva(importe_centavos: int, tasa: str) -> int:
    """Importe con IVA incluido -> importe sin IVA (por renglón)."""
    if tasa == "16":
        return redondear_a_centavos(Decimal(importe_centavos) / DIVISOR_16)
    return importe_centavos


def costo_de(costo_unitario_centavos: int, cantidad_milesimas: int) -> int:
    return redondear_a_centavos(Decimal(costo_unitario_centavos) * cantidad_milesimas / 1000)


def margen(utilidad: int, venta: int) -> Decimal | None:
    """Utilidad / venta sin IVA, en % con un decimal. None si no hay venta con costo."""
    if venta <= 0:
        return None
    return (Decimal(utilidad) * 100 / venta).quantize(Decimal("0.1"))


# --- Ventas por día -------------------------------------------------------------------------


@dataclass
class FilaDia:
    fecha: date
    tickets: int = 0
    canceladas: int = 0
    total: int = 0
    iva16: int = 0
    total0: int = 0
    por_forma: dict[str, int] = field(default_factory=lambda: dict.fromkeys(FORMAS_PAGO, 0))

    def sumar(self, v: Venta) -> None:
        if v.estado == "cancelada":
            self.canceladas += 1
            return
        self.tickets += 1
        self.total += v.total_centavos
        self.iva16 += v.iva16_centavos
        self.total0 += v.total0_centavos
        for pago in v.pagos:
            self.por_forma[pago.forma] += pago.monto_centavos

    @property
    def ticket_promedio(self) -> int:
        return self.total // self.tickets if self.tickets else 0


def ventas_por_dia(sesion: Session, p: Periodo, zona: str) -> tuple[list[FilaDia], FilaDia]:
    """Filas por día (solo días con movimiento) y el total del periodo."""
    inicio, fin = _limites(p, zona)
    ventas = sesion.scalars(
        select(Venta).where(
            Venta.estado.in_(("pagada", "cancelada")),
            Venta.pagada_en >= inicio,
            Venta.pagada_en < fin,
        )
    ).all()
    dias: dict[date, FilaDia] = {}
    total = FilaDia(p.desde)
    for v in ventas:
        d = _dia_local(v.pagada_en, zona)
        dias.setdefault(d, FilaDia(d)).sumar(v)
        total.sumar(v)
    return sorted(dias.values(), key=lambda f: f.fecha), total


# --- Utilidad por producto y categoría ------------------------------------------------------


@dataclass
class FilaUtilidad:
    clave: int | str
    nombre: str
    categoria: str = SIN_CATEGORIA
    unidad: str = "pieza"
    cantidad_milesimas: int = 0
    venta: int = 0  # con IVA, lo cobrado
    venta_sin_iva: int = 0
    venta_con_costo: int = 0  # sin IVA, solo renglones con costo
    costo: int = 0
    venta_sin_costo: int = 0  # sin IVA, renglones sin costo (no entran a la utilidad)

    @property
    def utilidad(self) -> int:
        return self.venta_con_costo - self.costo

    @property
    def margen(self) -> Decimal | None:
        return margen(self.utilidad, self.venta_con_costo)

    def sumar(self, otra: "FilaUtilidad") -> None:
        self.cantidad_milesimas += otra.cantidad_milesimas
        self.venta += otra.venta
        self.venta_sin_iva += otra.venta_sin_iva
        self.venta_con_costo += otra.venta_con_costo
        self.costo += otra.costo
        self.venta_sin_costo += otra.venta_sin_costo


ORDENES = {
    "venta": ("Venta", lambda f: f.venta),
    "utilidad": ("Utilidad", lambda f: f.utilidad),
    "cantidad": ("Cantidad", lambda f: f.cantidad_milesimas),
    "margen": ("Margen", lambda f: f.margen if f.margen is not None else Decimal("-1000")),
}


def utilidad_por_producto(
    sesion: Session, p: Periodo, zona: str, orden: str = "venta"
) -> list[FilaUtilidad]:
    inicio, fin = _limites(p, zona)
    filas = sesion.execute(
        select(
            VentaLinea.producto_id,
            VentaLinea.cantidad_milesimas,
            VentaLinea.importe_centavos,
            VentaLinea.tasa_iva,
            VentaLinea.costo_unitario_centavos,
            Producto.nombre,
            Producto.unidad_venta,
            Categoria.nombre,
        )
        .join(Venta, Venta.id == VentaLinea.venta_id)
        .join(Producto, Producto.id == VentaLinea.producto_id)
        .outerjoin(Categoria, Categoria.id == Producto.categoria_id)
        .where(Venta.estado == "pagada", Venta.pagada_en >= inicio, Venta.pagada_en < fin)
    ).all()
    por_producto: dict[int, FilaUtilidad] = {}
    for pid, cant, importe, tasa, costo_u, nombre, unidad, categoria in filas:
        f = por_producto.setdefault(
            pid, FilaUtilidad(pid, nombre, categoria or SIN_CATEGORIA, unidad)
        )
        base = base_sin_iva(importe, tasa)
        f.cantidad_milesimas += cant
        f.venta += importe
        f.venta_sin_iva += base
        if costo_u is None:
            f.venta_sin_costo += base
        else:
            f.venta_con_costo += base
            f.costo += costo_de(costo_u, cant)
    clave = ORDENES.get(orden, ORDENES["venta"])[1]
    return sorted(por_producto.values(), key=clave, reverse=True)


def por_categoria(filas: list[FilaUtilidad]) -> list[FilaUtilidad]:
    cats: dict[str, FilaUtilidad] = {}
    for f in filas:
        cats.setdefault(f.categoria, FilaUtilidad(f.categoria, f.categoria, f.categoria)).sumar(f)
    for c in cats.values():
        c.cantidad_milesimas = 0  # piezas y kg no se suman entre sí
    return sorted(cats.values(), key=lambda c: c.venta, reverse=True)


def total_utilidad(filas: list[FilaUtilidad]) -> FilaUtilidad:
    t = FilaUtilidad("total", "Total")
    for f in filas:
        t.sumar(f)
    t.cantidad_milesimas = 0
    return t


def utilidad_csv(filas: list[FilaUtilidad]) -> str:
    """CSV para Excel (UTF-8 con BOM, montos en pesos con punto decimal)."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(
        [
            "producto",
            "categoria",
            "unidad",
            "cantidad",
            "venta_con_iva",
            "venta_sin_iva",
            "costo",
            "utilidad",
            "margen_pct",
            "venta_sin_costo",
        ]
    )
    for f in filas:
        w.writerow(
            [
                f.nombre,
                f.categoria,
                f.unidad,
                f"{Decimal(f.cantidad_milesimas) / 1000:.3f}",
                a_decimal(f.venta),
                a_decimal(f.venta_sin_iva),
                a_decimal(f.costo),
                a_decimal(f.utilidad),
                "" if f.margen is None else f.margen,
                a_decimal(f.venta_sin_costo),
            ]
        )
    return "﻿" + buf.getvalue()


# --- Productos sin movimiento ---------------------------------------------------------------


@dataclass
class FilaSinMovimiento:
    producto: Producto
    ultima_venta: datetime | None
    valor: int


def sin_movimiento(
    sesion: Session, dias: int, ahora: datetime | None = None
) -> list[FilaSinMovimiento]:
    """Productos activos sin ventas en los últimos `dias` días, ordenados por dinero parado."""
    if not 1 <= dias <= 3650:
        raise ErrorReporte("Días fuera de rango.")
    corte = (ahora or datetime.now(ZoneInfo("UTC")).replace(tzinfo=None)) - timedelta(days=dias)
    ultimas = dict(
        sesion.execute(
            select(VentaLinea.producto_id, func.max(Venta.pagada_en))
            .join(Venta, Venta.id == VentaLinea.venta_id)
            .where(Venta.estado == "pagada")
            .group_by(VentaLinea.producto_id)
        ).all()
    )
    filas = []
    for prod in sesion.scalars(select(Producto).where(Producto.activo.is_(True))).unique():
        ultima = ultimas.get(prod.id)
        if ultima is None or ultima < corte:
            filas.append(
                FilaSinMovimiento(
                    prod, ultima, valor_existencia(prod.existencia_milesimas, prod.costo_centavos)
                )
            )
    return sorted(filas, key=lambda f: (-f.valor, f.producto.nombre))


# --- Mermas ---------------------------------------------------------------------------------


@dataclass
class ResumenMermas:
    movimientos: list[MovimientoInventario]
    por_causa: dict[str, int]  # valor a costo por causa
    total: int
    sin_costo: int  # movimientos que no se pudieron valuar


def valor_merma(m: MovimientoInventario) -> int | None:
    if m.costo_unitario_centavos is None:
        return None
    return costo_de(m.costo_unitario_centavos, -m.cantidad_milesimas)


def mermas(sesion: Session, p: Periodo, zona: str) -> ResumenMermas:
    inicio, fin = _limites(p, zona)
    movs = list(
        sesion.scalars(
            select(MovimientoInventario)
            .where(
                MovimientoInventario.tipo == "merma",
                MovimientoInventario.creado_en >= inicio,
                MovimientoInventario.creado_en < fin,
            )
            .order_by(MovimientoInventario.creado_en.desc())
        )
    )
    por_causa = dict.fromkeys(CAUSAS_MERMA, 0)
    sin_costo = 0
    for m in movs:
        v = valor_merma(m)
        if v is None:
            sin_costo += 1
        else:
            por_causa[m.causa] += v
    return ResumenMermas(movs, por_causa, sum(por_causa.values()), sin_costo)
