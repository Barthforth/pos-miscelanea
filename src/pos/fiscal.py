"""Cálculo fiscal mensual **informativo**: RESICO persona física con mecánica normal de IVA.

    Cálculo de apoyo. La declaración la valida el contador.

Montos sin IVA, por mes de **cobro** (ventas) y de **pago** (compras):
(un ticket fiado cuenta por sus abonos, en el mes de cada abono: fase 12, D-066)

    V16 = ventas a tasa 16% (base, suma del desglose por ticket)
    V0  = ventas a tasa 0%
    IVA cobrado      = suma del IVA de cada ticket (lo que irá en la factura global)
    IVA acreditable  = IVA de las compras con CFDI a nombre del negocio, pagadas en el mes
                       (PUE en su fecha; PPD con su complemento de pago)
                       − IVA de las notas de crédito del mes
                       (los pagos en efectivo de más de $2,000 no se acreditan)
    IVA resultado    = cobrado − acreditable − retenido − saldo a favor aplicado
                       (positivo: a pagar; negativo: saldo a favor)
    ISR RESICO       = (V16 + V0) × tasa de la tabla del año (configurable; no progresiva)
    Comparativo 7%   = A: 7% × V16   B: 7% × (V16 + V0)   (solo informativo)

Todo en centavos enteros; el único redondeo es `redondear_a_centavos` (mitad hacia arriba).
Las tasas y la tabla ISR viven en la base de datos (configuración), no en el código.
"""

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from pos.dinero import a_decimal, a_texto, aplicar_tasa, de_texto
from pos.fiado import CobrosFiado, cobros_fiado, total_por_cobrar
from pos.modelos import (
    Compra,
    Configuracion,
    DepositoTerminal,
    MesFiscal,
    NotaCredito,
    Pago,
    PagoCompra,
    TramoIsr,
    Venta,
)
from pos.ventas import limites_dia_utc

AVISO = "Cálculo de apoyo. La declaración la valida el contador."
LIMITE_EFECTIVO = 200_000  # pagos de más de $2,000 en efectivo: IVA no acreditable
TASA_IVA = Decimal("0.16")
MESES = (
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
)
CLAVE_TASA_SIMPLIFICADA = "tasa_opcion_simplificada"
CLAVE_LIMITE_RESICO = "limite_ingresos_resico"


class ErrorFiscal(ValueError):
    pass


# --- Tabla ISR ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Tramo:
    hasta: int  # centavos
    tasa: Decimal  # 0.0110 = 1.10 %


@dataclass(frozen=True)
class TablaIsr:
    anio: int  # año de la tabla (puede ser anterior al del cálculo)
    tramos: tuple[Tramo, ...]
    confirmada: bool

    def tasa_para(self, ingresos: int) -> Decimal | None:
        """Tasa del tramo donde caen los ingresos del mes; None si pasan del último."""
        for t in self.tramos:
            if ingresos <= t.hasta:
                return t.tasa
        return None


def tabla_isr(sesion: Session, anio: int) -> TablaIsr | None:
    """La tabla del año o, si no hay, la del año anterior más reciente."""
    anio_tabla = sesion.scalar(select(func.max(TramoIsr.anio)).where(TramoIsr.anio <= anio))
    if anio_tabla is None:
        return None
    filas = sesion.scalars(
        select(TramoIsr).where(TramoIsr.anio == anio_tabla).order_by(TramoIsr.hasta_centavos)
    ).all()
    return TablaIsr(
        anio=anio_tabla,
        tramos=tuple(Tramo(f.hasta_centavos, Decimal(f.tasa)) for f in filas),
        confirmada=all(f.confirmada for f in filas),
    )


RE_SEPARADOR = re.compile(r"[\s;|]+")


def parse_tabla_isr(texto: str) -> list[Tramo]:
    """Una línea por tramo: «hasta  tasa%», p. ej. «25,000.00  1.00%». Hasta en pesos."""
    tramos: list[Tramo] = []
    for n, linea in enumerate((texto or "").splitlines(), start=1):
        linea = re.sub(r"\s+%", "%", linea.strip())  # «1.50 %» = «1.50%»
        if not linea or linea.startswith("#"):
            continue
        partes = [p for p in RE_SEPARADOR.split(linea) if p]
        if len(partes) != 2:
            raise ErrorFiscal(f"Línea {n}: escribe «hasta» y «tasa», p. ej. 25,000.00 1.00%")
        try:
            hasta = de_texto(partes[0])
        except ValueError as e:
            raise ErrorFiscal(f"Línea {n}: monto inválido ({e}).") from e
        try:
            tasa = Decimal(partes[1].rstrip("%")) / 100
        except InvalidOperation as e:
            raise ErrorFiscal(f"Línea {n}: tasa inválida: {partes[1]!r}") from e
        if hasta <= 0 or not Decimal(0) <= tasa <= Decimal("0.35"):
            raise ErrorFiscal(f"Línea {n}: valores fuera de rango.")
        if tramos and hasta <= tramos[-1].hasta:
            raise ErrorFiscal(f"Línea {n}: los montos deben ir de menor a mayor.")
        tramos.append(Tramo(hasta, tasa))
    if not tramos:
        raise ErrorFiscal("Captura al menos un tramo.")
    return tramos


def guardar_tabla_isr(sesion: Session, anio: int, texto: str, confirmada: bool) -> None:
    if not 2020 <= anio <= 2100:
        raise ErrorFiscal("Año inválido.")
    tramos = parse_tabla_isr(texto)
    sesion.execute(delete(TramoIsr).where(TramoIsr.anio == anio))
    for t in tramos:
        sesion.add(
            TramoIsr(anio=anio, hasta_centavos=t.hasta, tasa=str(t.tasa), confirmada=confirmada)
        )
    sesion.flush()


def texto_tabla(tabla: TablaIsr) -> str:
    return "\n".join(
        f"{a_decimal(t.hasta):,}  {(t.tasa * 100).normalize():f}%" for t in tabla.tramos
    )


# --- Cálculo puro ---------------------------------------------------------------------------


@dataclass
class Entradas:
    anio: int
    mes: int
    v16: int = 0
    iva16_tickets: int = 0
    v0: int = 0
    tickets: int = 0
    c16: int = 0  # base de las compras acreditables pagadas en el mes
    iva_compras: int = 0  # IVA acreditable de esas compras
    notas_base16: int = 0
    notas_iva16: int = 0
    iva_retenido: int = 0
    saldo_favor_aplicado: int = 0
    ingresos_previos: int = 0  # ingresos sin IVA de enero al mes anterior
    ventas_tarjeta: int = 0
    depositos_terminal: int = 0  # depositado + comisiones
    tabla: TablaIsr | None = None
    tasa_simplificada: Decimal = Decimal("0.07")
    limite_anual: int = 350_000_000


@dataclass
class Resultado:
    e: Entradas
    avisos: list[str] = field(default_factory=list)

    # IVA
    @property
    def iva_cobrado(self) -> int:
        return self.e.iva16_tickets

    @property
    def iva_cobrado_teorico(self) -> int:
        """0.16 × V16: sirve para ver la diferencia de redondeo contra la suma por ticket."""
        return aplicar_tasa(self.e.v16, TASA_IVA)

    @property
    def iva_acreditable(self) -> int:
        return self.e.iva_compras - self.e.notas_iva16

    @property
    def iva_resultado(self) -> int:
        return (
            self.iva_cobrado
            - self.iva_acreditable
            - self.e.iva_retenido
            - self.e.saldo_favor_aplicado
        )

    @property
    def iva_a_pagar(self) -> int:
        return max(self.iva_resultado, 0)

    @property
    def iva_saldo_a_favor(self) -> int:
        return max(-self.iva_resultado, 0)

    # ISR
    @property
    def ingresos(self) -> int:
        return self.e.v16 + self.e.v0

    @property
    def tasa_isr(self) -> Decimal | None:
        if self.e.tabla is None:
            return None
        return self.e.tabla.tasa_para(self.ingresos)

    @property
    def isr(self) -> int | None:
        t = self.tasa_isr
        return None if t is None else aplicar_tasa(self.ingresos, t)

    @property
    def ingresos_acumulados(self) -> int:
        return self.e.ingresos_previos + self.ingresos

    # Comparativo
    @property
    def opcion_a(self) -> int:
        return aplicar_tasa(self.e.v16, self.e.tasa_simplificada)

    @property
    def opcion_b(self) -> int:
        return aplicar_tasa(self.ingresos, self.e.tasa_simplificada)

    # Tarjeta
    @property
    def diferencia_tarjeta(self) -> int:
        return self.e.depositos_terminal - self.e.ventas_tarjeta

    @property
    def fecha_limite(self) -> date:
        """Día 17 del mes siguiente (fecha usual de los pagos mensuales)."""
        if self.e.mes == 12:
            return date(self.e.anio + 1, 1, 17)
        return date(self.e.anio, self.e.mes + 1, 17)


def calcular(e: Entradas) -> Resultado:
    r = Resultado(e)
    if e.tabla is None:
        r.avisos.append("No hay tabla ISR capturada: no se calcula el ISR.")
    else:
        if e.tabla.anio != e.anio:
            r.avisos.append(
                f"No hay tabla ISR de {e.anio}: se usa la de {e.tabla.anio}. "
                "Pide al contador la tabla vigente."
            )
        if not e.tabla.confirmada:
            r.avisos.append("La tabla ISR no está confirmada por el contador.")
        if r.tasa_isr is None and r.ingresos > 0:
            r.avisos.append(
                "Los ingresos del mes pasan del último tramo de la tabla ISR. Consulta al contador."
            )
    if r.ingresos_acumulados > e.limite_anual:
        r.avisos.append(
            f"Los ingresos del año ({a_texto(r.ingresos_acumulados)}) pasan del límite de RESICO "
            f"({a_texto(e.limite_anual)}). Consulta al contador."
        )
    if e.saldo_favor_aplicado and r.iva_resultado < 0:
        r.avisos.append("Se aplicó más saldo a favor del necesario: revisa el monto.")
    if r.iva_acreditable < 0:
        r.avisos.append("Las notas de crédito superan al IVA de las compras del mes.")
    return r


# --- Datos del mes (de la base de datos) ----------------------------------------------------


@dataclass
class FilaCompraFiscal:
    pago: PagoCompra
    acreditable: bool
    motivo: str | None = None


@dataclass
class DetalleMes:
    pagos: list[FilaCompraFiscal] = field(default_factory=list)
    notas: list[NotaCredito] = field(default_factory=list)
    depositos: list[DepositoTerminal] = field(default_factory=list)
    ppd_pendientes: list[Compra] = field(default_factory=list)  # PPD sin liquidar (hasta el mes)
    canceladas_despues: list[Venta] = field(default_factory=list)
    compras_sin_factura: int = 0
    # Fiado (fase 12): lo cobrado en el mes (ya sumado arriba) y lo que sigue por cobrar.
    fiado: CobrosFiado = field(default_factory=CobrosFiado)
    fiado_por_cobrar: int = 0
    datos: MesFiscal | None = None

    @property
    def no_acreditables(self) -> list[FilaCompraFiscal]:
        return [f for f in self.pagos if not f.acreditable]


def limites_mes(anio: int, mes: int) -> tuple[date, date]:
    """Primer día del mes y primer día del mes siguiente."""
    if not 1 <= mes <= 12:
        raise ErrorFiscal("Mes inválido.")
    inicio = date(anio, mes, 1)
    fin = date(anio + 1, 1, 1) if mes == 12 else date(anio, mes + 1, 1)
    return inicio, fin


def _limites_utc(anio: int, mes: int, zona: str) -> tuple[datetime, datetime]:
    inicio, fin = limites_mes(anio, mes)
    return limites_dia_utc(inicio, zona)[0], limites_dia_utc(fin, zona)[0]


def _config(sesion: Session, clave: str, omision: str) -> str:
    c = sesion.get(Configuracion, clave)
    return c.valor if c else omision


def _ventas_mes(sesion: Session, ini: datetime, fin: datetime) -> tuple[int, int, int, int]:
    """(base16, iva16, total0, tickets) cobrado en el periodo (flujo de efectivo).

    Los tickets fiados no cuentan al venderse: cuentan sus abonos, en el mes del abono, con el
    desglose por tasa congelado al registrarlos (fase 12, D-066).
    """
    b16, i16, t0, n = sesion.execute(
        select(
            func.coalesce(func.sum(Venta.base16_centavos), 0),
            func.coalesce(func.sum(Venta.iva16_centavos), 0),
            func.coalesce(func.sum(Venta.total0_centavos), 0),
            func.count(),
        ).where(
            Venta.estado == "pagada",
            Venta.cliente_id.is_(None),
            Venta.pagada_en >= ini,
            Venta.pagada_en < fin,
        )
    ).one()
    f = cobros_fiado(sesion, ini, fin)
    return b16 + f.base16, i16 + f.iva16, t0 + f.total0, n


def acreditable(pago: PagoCompra) -> tuple[bool, str | None]:
    if pago.forma_pago == "01" and pago.monto_centavos > LIMITE_EFECTIVO:
        return False, "Pago en efectivo de más de $2,000"
    return True, None


def datos_mes(sesion: Session, anio: int, mes: int, zona: str) -> tuple[Entradas, DetalleMes]:
    ini, fin = _limites_utc(anio, mes, zona)
    d_ini, d_fin = limites_mes(anio, mes)
    e = Entradas(anio=anio, mes=mes)
    det = DetalleMes()

    e.v16, e.iva16_tickets, e.v0, e.tickets = _ventas_mes(sesion, ini, fin)
    ini_anio, _ = _limites_utc(anio, 1, zona)
    previos16, _, previos0, _ = _ventas_mes(sesion, ini_anio, ini)
    e.ingresos_previos = previos16 + previos0
    det.fiado = cobros_fiado(sesion, ini, fin)
    det.fiado_por_cobrar = total_por_cobrar(sesion)
    e.ventas_tarjeta = det.fiado.tarjeta + sesion.scalar(
        select(func.coalesce(func.sum(Pago.monto_centavos), 0))
        .join(Venta, Venta.id == Pago.venta_id)
        .where(
            Pago.forma == "tarjeta",
            Venta.estado == "pagada",
            Venta.pagada_en >= ini,
            Venta.pagada_en < fin,
        )
    )
    det.canceladas_despues = list(
        sesion.scalars(
            select(Venta)
            .where(
                Venta.estado == "cancelada",
                Venta.pagada_en >= ini,
                Venta.pagada_en < fin,
                Venta.cancelada_en >= fin,
            )
            .order_by(Venta.id)
        )
    )

    pagos = sesion.scalars(
        select(PagoCompra)
        .join(Compra, Compra.id == PagoCompra.compra_id)
        .where(
            PagoCompra.estado == "vigente",
            Compra.estado == "registrada",
            Compra.con_cfdi.is_(True),
            Compra.a_nombre_del_negocio.is_(True),
            PagoCompra.fecha_pago >= d_ini,
            PagoCompra.fecha_pago < d_fin,
        )
        .order_by(PagoCompra.fecha_pago, PagoCompra.id)
    ).all()
    for p in pagos:
        ok, motivo = acreditable(p)
        det.pagos.append(FilaCompraFiscal(p, ok, motivo))
        if ok:
            e.c16 += p.base16_centavos
            e.iva_compras += p.iva16_centavos

    det.notas = list(
        sesion.scalars(
            select(NotaCredito)
            .where(
                NotaCredito.estado == "registrada",
                NotaCredito.fecha >= d_ini,
                NotaCredito.fecha < d_fin,
            )
            .order_by(NotaCredito.fecha)
        )
    )
    e.notas_base16 = sum(n.base16_centavos for n in det.notas)
    e.notas_iva16 = sum(n.iva16_centavos for n in det.notas)

    det.ppd_pendientes = list(
        sesion.scalars(
            select(Compra).where(
                Compra.estado == "registrada",
                Compra.metodo_pago == "PPD",
                Compra.fecha_pago.is_(None),
                Compra.fecha < d_fin,
            )
        )
    )
    det.compras_sin_factura = sesion.scalar(
        select(func.coalesce(func.sum(Compra.total_centavos), 0)).where(
            Compra.estado == "registrada",
            Compra.con_cfdi.is_(False),
            Compra.fecha >= d_ini,
            Compra.fecha < d_fin,
        )
    )

    det.depositos = list(
        sesion.scalars(
            select(DepositoTerminal)
            .where(DepositoTerminal.fecha >= d_ini, DepositoTerminal.fecha < d_fin)
            .order_by(DepositoTerminal.fecha, DepositoTerminal.id)
        )
    )
    e.depositos_terminal = sum(x.monto_centavos + x.comision_centavos for x in det.depositos)

    det.datos = sesion.get(MesFiscal, (anio, mes))
    if det.datos is not None:
        e.iva_retenido = det.datos.iva_retenido_centavos
        e.saldo_favor_aplicado = det.datos.saldo_favor_aplicado_centavos

    e.tabla = tabla_isr(sesion, anio)
    e.tasa_simplificada = Decimal(_config(sesion, CLAVE_TASA_SIMPLIFICADA, "0.07"))
    e.limite_anual = int(_config(sesion, CLAVE_LIMITE_RESICO, "350000000"))
    return e, det


def calcular_mes(sesion: Session, anio: int, mes: int, zona: str) -> tuple[Resultado, DetalleMes]:
    e, det = datos_mes(sesion, anio, mes, zona)
    r = calcular(e)
    if det.canceladas_despues:
        r.avisos.append(
            f"{len(det.canceladas_despues)} venta(s) de este mes se cancelaron después de "
            "cerrarlo: ya no cuentan aquí. Si el mes ya se declaró, coméntalo con el contador."
        )
    if det.fiado_por_cobrar:
        r.avisos.append(
            f"Hoy hay {a_texto(det.fiado_por_cobrar)} de fiado por cobrar: no es ingreso (ni causa"
            " IVA) hasta que se cobra; cada abono cuenta en el mes en que se recibe."
        )
    if det.ppd_pendientes:
        r.avisos.append(
            f"{len(det.ppd_pendientes)} factura(s) PPD sin pagar por completo: el IVA de lo que "
            "falta se acredita hasta que llegue su complemento de pago."
        )
    if det.no_acreditables:
        r.avisos.append(
            f"{len(det.no_acreditables)} pago(s) en efectivo de más de $2,000: su IVA no se "
            "acredita."
        )
    return r, det


def guardar_datos_mes(
    sesion: Session, anio: int, mes: int, iva_retenido: int, saldo_favor: int, notas: str
) -> MesFiscal:
    limites_mes(anio, mes)
    if iva_retenido < 0 or saldo_favor < 0:
        raise ErrorFiscal("Los montos no pueden ser negativos.")
    m = sesion.get(MesFiscal, (anio, mes))
    if m is None:
        m = MesFiscal(anio=anio, mes=mes)
        sesion.add(m)
    m.iva_retenido_centavos = iva_retenido
    m.saldo_favor_aplicado_centavos = saldo_favor
    m.notas = (notas or "").strip()[:1000] or None
    sesion.flush()
    return m


# --- Depósitos de la terminal ---------------------------------------------------------------


def agregar_deposito(
    sesion: Session, fecha: date, monto: int, comision: int, notas: str, usuario_id: int
) -> DepositoTerminal:
    if monto <= 0:
        raise ErrorFiscal("El depósito debe ser mayor que cero.")
    if comision < 0:
        raise ErrorFiscal("La comisión no puede ser negativa.")
    d = DepositoTerminal(
        fecha=fecha,
        monto_centavos=monto,
        comision_centavos=comision,
        notas=(notas or "").strip()[:300] or None,
        usuario_id=usuario_id,
    )
    sesion.add(d)
    sesion.flush()
    return d


# --- Exportables ----------------------------------------------------------------------------


def nombre_mes(anio: int, mes: int) -> str:
    return f"{MESES[mes - 1]} {anio}"


def csv_resumen(r: Resultado) -> str:
    e = r.e
    filas = [
        ("Periodo", nombre_mes(e.anio, e.mes)),
        ("Aviso", AVISO),
        ("Tickets cobrados", e.tickets),
        ("Ventas tasa 16% sin IVA (V16)", a_decimal(e.v16)),
        ("Ventas tasa 0% (V0)", a_decimal(e.v0)),
        ("IVA cobrado (suma por ticket)", a_decimal(r.iva_cobrado)),
        ("IVA cobrado teórico (0.16 x V16)", a_decimal(r.iva_cobrado_teorico)),
        ("Compras acreditables pagadas sin IVA (C16)", a_decimal(e.c16)),
        ("IVA de compras pagadas", a_decimal(e.iva_compras)),
        ("IVA de notas de crédito", a_decimal(e.notas_iva16)),
        ("IVA acreditable", a_decimal(r.iva_acreditable)),
        ("IVA retenido", a_decimal(e.iva_retenido)),
        ("Saldo a favor aplicado", a_decimal(e.saldo_favor_aplicado)),
        ("IVA a pagar", a_decimal(r.iva_a_pagar)),
        ("IVA saldo a favor", a_decimal(r.iva_saldo_a_favor)),
        ("Ingresos del mes sin IVA (V16 + V0)", a_decimal(r.ingresos)),
        ("Tasa ISR RESICO", "" if r.tasa_isr is None else f"{r.tasa_isr * 100:.2f}%"),
        ("ISR RESICO", "" if r.isr is None else a_decimal(r.isr)),
        ("Tabla ISR usada", "" if e.tabla is None else e.tabla.anio),
        ("Tabla ISR confirmada", "" if e.tabla is None else ("sí" if e.tabla.confirmada else "no")),
        ("Ingresos acumulados del año", a_decimal(r.ingresos_acumulados)),
        ("Comparativo opción A (tasa x V16)", a_decimal(r.opcion_a)),
        ("Comparativo opción B (tasa x (V16+V0))", a_decimal(r.opcion_b)),
        ("Ventas con tarjeta", a_decimal(e.ventas_tarjeta)),
        ("Depósitos de la terminal + comisiones", a_decimal(e.depositos_terminal)),
        ("Diferencia tarjeta", a_decimal(r.diferencia_tarjeta)),
    ]
    filas += [("Aviso", a) for a in r.avisos]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["concepto", "valor"])
    w.writerows(filas)
    return "﻿" + buf.getvalue()


def csv_compras(det: DetalleMes) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(
        [
            "tipo",
            "uuid",
            "proveedor_rfc",
            "proveedor",
            "fecha_documento",
            "fecha_pago",
            "forma_pago",
            "origen",
            "monto_pagado",
            "base16",
            "iva16",
            "acreditable",
            "nota",
        ]
    )
    for f in det.pagos:
        p, c = f.pago, f.pago.compra
        w.writerow(
            [
                "pago",
                c.uuid,
                c.proveedor.rfc if c.proveedor else "",
                c.proveedor.nombre if c.proveedor else "",
                c.fecha.isoformat(),
                p.fecha_pago.isoformat(),
                p.forma_pago or "",
                "complemento " + (p.uuid_complemento or "") if p.origen == "complemento" else "PUE",
                a_decimal(p.monto_centavos),
                a_decimal(p.base16_centavos),
                a_decimal(p.iva16_centavos),
                "sí" if f.acreditable else "no",
                f.motivo or ("IVA proporcional" if p.iva_proporcional else ""),
            ]
        )
    for n in det.notas:
        w.writerow(
            [
                "nota de crédito",
                n.uuid,
                n.proveedor.rfc,
                n.proveedor.nombre,
                n.fecha.isoformat(),
                "",
                n.forma_pago or "",
                n.uuids_relacionados or "",
                a_decimal(n.total_centavos),
                a_decimal(-n.base16_centavos),
                a_decimal(-n.iva16_centavos),
                "resta",
                "",
            ]
        )
    return "﻿" + buf.getvalue()
