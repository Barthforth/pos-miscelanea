"""Factura global a público en general (CFDI 4.0), **preparada sin timbrar**.

Reglas (PLAN.md §4.1; guía de llenado del SAT para la factura global):
- Receptor: XAXX010101000, PUBLICO EN GENERAL, régimen 616, uso S01, CP = lugar de expedición.
- Nodo InformacionGlobal: periodicidad (01 diaria, 02 semanal, 03 quincenal, 04 mensual),
  mes y año.
- Un concepto por ticket: ClaveProdServ 01010101, ClaveUnidad ACT, cantidad 1, descripción
  «Venta», NoIdentificacion = número de ticket, ValorUnitario = importe sin IVA.
- IVA por tasa: 16% y 0% siempre como TipoFactor «Tasa» (nunca «Exento»).
- Se excluyen las ventas canceladas, las que ya están en otra factura global y las que se
  facturaron aparte.
- Un ticket fiado entra hasta que se liquida, en el periodo del último abono y con la forma
  de pago de sus abonos (fase 12, D-067; propuesta para el contador).
- Plazo: a más tardar 24 horas después del cierre del periodo (regla 2.7.1.21 RMF).

Los montos salen del desglose congelado de cada ticket (D-012), así que la suma de la global
cuadra exacto con lo cobrado. Aquí no se timbra: eso lo hace un `FacturadorBase` (fase 16).
"""

import csv
import io
import math
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from pos.dinero import a_decimal
from pos.fiado import formas_de_cobro
from pos.modelos import Configuracion, FacturaGlobal, Usuario, Venta, ahora_utc
from pos.ventas import limites_dia_utc

AVISO = "Sin timbrar: no es un comprobante fiscal hasta que se timbre."
PERIODICIDADES = {"01": "Diaria", "02": "Semanal", "03": "Quincenal", "04": "Mensual"}
FORMAS_TARJETA = {"04": "Tarjeta de crédito", "28": "Tarjeta de débito"}
RFC_PUBLICO = "XAXX010101000"
NOMBRE_PUBLICO = "PUBLICO EN GENERAL"
REGIMEN_RESICO = "626"
TASA_16 = Decimal("0.16")
NS_CFDI = "http://www.sat.gob.mx/cfd/4"

CLAVE_NOMBRE = "emisor_nombre"
CLAVE_CP = "cp_expedicion"
CLAVE_PERIODICIDAD = "periodicidad_factura_global"
CLAVE_SERIE = "serie_factura_global"
CLAVE_FORMA_TARJETA = "forma_sat_tarjeta"
CLAVE_RFC = "rfc_negocio"
DESCRIPCIONES = {
    CLAVE_NOMBRE: "Nombre del emisor tal como aparece en la constancia de situación fiscal",
    CLAVE_CP: "Código postal del lugar de expedición (domicilio fiscal)",
    CLAVE_PERIODICIDAD: "Periodicidad de la factura global (01 diaria, 02 semanal, ...)",
    CLAVE_SERIE: "Serie de las facturas globales",
    CLAVE_FORMA_TARJETA: "Clave SAT con que se reportan los cobros con tarjeta (04 o 28)",
}


class ErrorFacturaGlobal(ValueError):
    pass


# --- Configuración --------------------------------------------------------------------------


@dataclass
class ConfigGlobal:
    rfc: str = ""
    nombre: str = ""
    cp: str = ""
    periodicidad: str = ""
    serie: str = "G"
    forma_tarjeta: str = ""

    @property
    def faltantes(self) -> list[str]:
        f = []
        if not self.rfc:
            f.append("RFC del negocio (en Compras)")
        if not self.nombre:
            f.append("nombre del emisor")
        if not self.cp:
            f.append("código postal de expedición")
        if not self.periodicidad:
            f.append("periodicidad")
        if not self.forma_tarjeta:
            f.append("clave SAT de los cobros con tarjeta")
        return f


def _valor(sesion: Session, clave: str) -> str:
    c = sesion.get(Configuracion, clave)
    return c.valor if c else ""


def config_global(sesion: Session) -> ConfigGlobal:
    return ConfigGlobal(
        rfc=_valor(sesion, CLAVE_RFC),
        nombre=_valor(sesion, CLAVE_NOMBRE),
        cp=_valor(sesion, CLAVE_CP),
        periodicidad=_valor(sesion, CLAVE_PERIODICIDAD),
        serie=_valor(sesion, CLAVE_SERIE) or "G",
        forma_tarjeta=_valor(sesion, CLAVE_FORMA_TARJETA),
    )


def guardar_config_global(
    sesion: Session, nombre: str, cp: str, periodicidad: str, serie: str, forma_tarjeta: str
) -> ConfigGlobal:
    nombre = " ".join((nombre or "").upper().split())
    cp = (cp or "").strip()
    serie = (serie or "").strip().upper()
    if not 3 <= len(nombre) <= 254:
        raise ErrorFacturaGlobal("Escribe el nombre del emisor como en tu constancia fiscal.")
    if not (len(cp) == 5 and cp.isdigit()):
        raise ErrorFacturaGlobal("El código postal debe tener 5 dígitos.")
    if periodicidad not in PERIODICIDADES:
        raise ErrorFacturaGlobal("Elige la periodicidad.")
    if not (1 <= len(serie) <= 10 and serie.isalnum()):
        raise ErrorFacturaGlobal("La serie lleva de 1 a 10 letras o números.")
    if forma_tarjeta not in FORMAS_TARJETA:
        raise ErrorFacturaGlobal("Elige si la terminal cobra con tarjeta de crédito o débito.")
    for clave, valor in (
        (CLAVE_NOMBRE, nombre),
        (CLAVE_CP, cp),
        (CLAVE_PERIODICIDAD, periodicidad),
        (CLAVE_SERIE, serie),
        (CLAVE_FORMA_TARJETA, forma_tarjeta),
    ):
        c = sesion.get(Configuracion, clave)
        if c is None:
            sesion.add(Configuracion(clave=clave, valor=valor, descripcion=DESCRIPCIONES[clave]))
        else:
            c.valor = valor
    sesion.flush()
    return config_global(sesion)


# --- Periodos -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Periodo:
    inicio: date
    fin: date  # inclusivo
    periodicidad: str

    @property
    def mes(self) -> int:
        return self.inicio.month

    @property
    def anio(self) -> int:
        return self.inicio.year

    @property
    def nombre(self) -> str:
        if self.inicio == self.fin:
            return self.inicio.strftime("%d/%m/%Y")
        return f"{self.inicio.strftime('%d/%m')} al {self.fin.strftime('%d/%m/%Y')}"

    def limite(self, zona: str) -> datetime:
        """Fin del plazo (hora local, con zona): 24 h después de cerrar el periodo."""
        cierre = datetime.combine(self.fin + timedelta(days=1), time.min, tzinfo=ZoneInfo(zona))
        return cierre + timedelta(hours=24)


def _fin_de_mes(d: date) -> date:
    siguiente = date(d.year + 1, 1, 1) if d.month == 12 else date(d.year, d.month + 1, 1)
    return siguiente - timedelta(days=1)


def periodo_de(dia: date, periodicidad: str) -> Periodo:
    """Periodo que contiene `dia`. Nunca cruza de un mes a otro: el nodo InformacionGlobal
    lleva un solo mes, así que una semana partida por el cambio de mes son dos periodos."""
    if periodicidad == "01":
        return Periodo(dia, dia, periodicidad)
    if periodicidad == "02":
        lunes = dia - timedelta(days=dia.weekday())
        inicio = max(lunes, dia.replace(day=1))
        fin = min(lunes + timedelta(days=6), _fin_de_mes(dia))
        return Periodo(inicio, fin, periodicidad)
    if periodicidad == "03":
        if dia.day <= 15:
            return Periodo(dia.replace(day=1), dia.replace(day=15), periodicidad)
        return Periodo(dia.replace(day=16), _fin_de_mes(dia), periodicidad)
    if periodicidad == "04":
        return Periodo(dia.replace(day=1), _fin_de_mes(dia), periodicidad)
    raise ErrorFacturaGlobal("Periodicidad inválida.")


def _limites_utc(p: Periodo, zona: str) -> tuple[datetime, datetime]:
    return limites_dia_utc(p.inicio, zona)[0], limites_dia_utc(p.fin + timedelta(days=1), zona)[0]


def _local(dt: datetime, zona: str) -> date:
    return dt.replace(tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(zona)).date()


# --- Ventas por facturar --------------------------------------------------------------------


def _fecha_cobro():
    """Cuándo se cobró: al pagar; si se fió, cuando se terminó de pagar (fase 12, D-067)."""
    return func.coalesce(Venta.liquidada_en, Venta.pagada_en)


def _por_facturar():
    return (
        Venta.estado == "pagada",
        Venta.factura_global_id.is_(None),
        Venta.facturada_aparte.is_(False),
        # Un ticket fiado entra a la global hasta que se liquida.
        or_(Venta.cliente_id.is_(None), Venta.liquidada_en.is_not(None)),
    )


def ventas_por_facturar(sesion: Session, p: Periodo, zona: str) -> list[Venta]:
    ini, fin = _limites_utc(p, zona)
    return list(
        sesion.scalars(
            select(Venta)
            .where(*_por_facturar(), _fecha_cobro() >= ini, _fecha_cobro() < fin)
            .order_by(_fecha_cobro(), Venta.id)
        )
    )


@dataclass
class Pendiente:
    periodo: Periodo
    tickets: int
    total: int
    limite: datetime  # local, con zona
    vencido: bool
    cerrado: bool


def pendientes(sesion: Session, cfg: ConfigGlobal, ahora: datetime, zona: str) -> list[Pendiente]:
    """Periodos con ventas sin factura global, del más antiguo al más reciente.

    `ahora` es la hora local (con zona). Incluye el periodo en curso (no cerrado) al final.
    """
    if not cfg.periodicidad:
        return []
    filas = sesion.execute(
        select(_fecha_cobro(), Venta.total_centavos).where(*_por_facturar())
    ).all()
    grupos: dict[Periodo, list[int]] = defaultdict(lambda: [0, 0])
    for pagada_en, total in filas:
        p = periodo_de(_local(pagada_en, zona), cfg.periodicidad)
        grupos[p][0] += 1
        grupos[p][1] += total
    hoy = ahora.date()
    salida = []
    for p in sorted(grupos, key=lambda x: x.inicio):
        tickets, total = grupos[p]
        limite = p.limite(zona)
        salida.append(Pendiente(p, tickets, total, limite, ahora > limite, p.fin < hoy))
    return salida


# --- Prefactura -----------------------------------------------------------------------------


@dataclass
class Concepto:
    venta_id: int
    base16: int
    iva16: int
    base0: int

    @property
    def importe(self) -> int:
        return self.base16 + self.base0


def limites_iva(base16: int) -> tuple[int, int]:
    """Rango que acepta el SAT para el IVA de un traslado (Anexo 20): de
    (Base − 0.005) × tasa truncado a (Base + 0.005) × tasa redondeado hacia arriba, en
    centavos."""
    bajo = (Decimal(base16) - Decimal("0.5")) * TASA_16
    alto = (Decimal(base16) + Decimal("0.5")) * TASA_16
    return max(math.floor(bajo), 0), math.ceil(alto)


@dataclass
class Prefactura:
    cfg: ConfigGlobal
    periodo: Periodo
    conceptos: list[Concepto] = field(default_factory=list)
    por_forma: dict[str, int] = field(default_factory=dict)  # clave SAT -> monto
    omitidas_en_cero: int = 0
    errores: list[str] = field(default_factory=list)

    @property
    def base16(self) -> int:
        return sum(c.base16 for c in self.conceptos)

    @property
    def iva16(self) -> int:
        return sum(c.iva16 for c in self.conceptos)

    @property
    def base0(self) -> int:
        return sum(c.base0 for c in self.conceptos)

    @property
    def subtotal(self) -> int:
        return self.base16 + self.base0

    @property
    def total(self) -> int:
        return self.subtotal + self.iva16

    @property
    def forma_pago(self) -> str:
        """Forma de pago con la que se recibió el mayor importe (guía de llenado)."""
        if not self.por_forma:
            return "01"
        orden = ["01", "03", "04", "28"]  # desempate estable
        return max(sorted(self.por_forma, key=orden.index), key=lambda k: self.por_forma[k])

    @property
    def lista(self) -> bool:
        return not self.errores and bool(self.conceptos)


def _clave_sat(forma: str, cfg: ConfigGlobal) -> str:
    return {"efectivo": "01", "transferencia": "03", "tarjeta": cfg.forma_tarjeta or "04"}[forma]


def armar(cfg: ConfigGlobal, periodo: Periodo, ventas: list[Venta]) -> Prefactura:
    pf = Prefactura(cfg=cfg, periodo=periodo)
    for f in cfg.faltantes:
        pf.errores.append(f"Falta configurar: {f}.")
    for v in ventas:
        if v.total_centavos <= 0:
            pf.omitidas_en_cero += 1  # el SAT no acepta conceptos con valor cero
            continue
        c = Concepto(v.id, v.base16_centavos, v.iva16_centavos, v.total0_centavos)
        bajo, alto = limites_iva(c.base16)
        if c.base16 and not bajo <= c.iva16 <= alto:
            pf.errores.append(f"Ticket {v.id}: el IVA no cuadra con su base (revísalo).")
        pf.conceptos.append(c)
        # Un ticket fiado se cobró con sus abonos, no con la forma «fiado».
        pares = (
            formas_de_cobro(v).items()
            if getattr(v, "cliente_id", None)
            else [(p.forma, p.monto_centavos) for p in v.pagos]
        )
        for forma, monto in pares:
            clave = _clave_sat(forma, cfg)
            pf.por_forma[clave] = pf.por_forma.get(clave, 0) + monto
    if not pf.conceptos:
        pf.errores.append("No hay ventas por facturar en el periodo.")
    return pf


def prefactura_de(sesion: Session, fg: FacturaGlobal) -> Prefactura:
    """Rearma la prefactura de una global ya preparada a partir de sus ventas."""
    p = Periodo(fg.fecha_inicio, fg.fecha_fin, fg.periodicidad)
    pf = armar(config_global(sesion), p, [v for v in fg.ventas if v.estado == "pagada"])
    return pf


# --- Preparar y descartar -------------------------------------------------------------------


def _exigir_dueno(u: Usuario) -> None:
    if not u.es_dueno:
        raise ErrorFacturaGlobal("Solo el dueño maneja la factura global.")


def preparar(sesion: Session, dia: date, usuario: Usuario, zona: str, hoy: date) -> FacturaGlobal:
    """Aparta las ventas por facturar del periodo que contiene `dia` y congela sus totales."""
    _exigir_dueno(usuario)
    cfg = config_global(sesion)
    if not cfg.periodicidad:
        raise ErrorFacturaGlobal("Primero configura la factura global.")
    periodo = periodo_de(dia, cfg.periodicidad)
    if periodo.fin >= hoy:
        raise ErrorFacturaGlobal(
            "El periodo aún no termina: la factura global se prepara cuando cierra."
        )
    ventas = ventas_por_facturar(sesion, periodo, zona)
    pf = armar(cfg, periodo, ventas)
    if not pf.lista:
        raise ErrorFacturaGlobal(" ".join(pf.errores))
    folio = (
        sesion.scalar(select(func.max(FacturaGlobal.folio)).where(FacturaGlobal.serie == cfg.serie))
        or 0
    ) + 1
    fg = FacturaGlobal(
        estado="preparada",
        periodicidad=cfg.periodicidad,
        fecha_inicio=periodo.inicio,
        fecha_fin=periodo.fin,
        mes=periodo.mes,
        anio=periodo.anio,
        serie=cfg.serie,
        folio=folio,
        forma_pago=pf.forma_pago,
        tickets=len(pf.conceptos),
        base16_centavos=pf.base16,
        iva16_centavos=pf.iva16,
        base0_centavos=pf.base0,
        total_centavos=pf.total,
        creada_por_id=usuario.id,
    )
    sesion.add(fg)
    sesion.flush()
    incluidas = {c.venta_id for c in pf.conceptos}
    for v in ventas:
        if v.id in incluidas:
            v.factura_global_id = fg.id
    sesion.flush()
    return fg


def descartar(sesion: Session, fg: FacturaGlobal, usuario: Usuario, motivo: str) -> None:
    _exigir_dueno(usuario)
    if fg.estado != "preparada":
        raise ErrorFacturaGlobal("Solo se descarta una factura global preparada (sin timbrar).")
    motivo = (motivo or "").strip()
    if len(motivo) < 3:
        raise ErrorFacturaGlobal("Escribe el motivo.")
    for v in list(fg.ventas):
        v.factura_global_id = None
    fg.estado = "descartada"
    fg.descartada_en = ahora_utc()
    fg.descartada_por_id = usuario.id
    fg.motivo_descarte = motivo[:300]
    sesion.flush()


def canceladas_despues(fg: FacturaGlobal) -> list[Venta]:
    """Ventas de la global que se cancelaron después de prepararla."""
    return [v for v in fg.ventas if v.estado == "cancelada"]


def listar(sesion: Session, limite: int = 100) -> list[FacturaGlobal]:
    return list(
        sesion.scalars(
            select(FacturaGlobal)
            .order_by(FacturaGlobal.fecha_inicio.desc(), FacturaGlobal.id.desc())
            .limit(limite)
        )
    )


# --- Facturada aparte -----------------------------------------------------------------------


def marcar_facturada_aparte(
    sesion: Session, venta: Venta, usuario: Usuario, referencia: str
) -> None:
    _exigir_dueno(usuario)
    if venta.estado != "pagada":
        raise ErrorFacturaGlobal("Solo una venta cobrada se puede facturar aparte.")
    if venta.factura_global_id is not None:
        raise ErrorFacturaGlobal(
            "La venta ya está en una factura global; descártala primero si fue un error."
        )
    referencia = (referencia or "").strip()
    if len(referencia) < 3:
        raise ErrorFacturaGlobal("Anota el folio o UUID de la factura individual.")
    venta.facturada_aparte = True
    venta.referencia_factura = referencia[:120]
    sesion.flush()


def quitar_facturada_aparte(sesion: Session, venta: Venta, usuario: Usuario) -> None:
    _exigir_dueno(usuario)
    venta.facturada_aparte = False
    venta.referencia_factura = None
    sesion.flush()


# --- Exportables ----------------------------------------------------------------------------


def _m(centavos: int) -> str:
    return str(a_decimal(centavos))


def _traslado(padre: ET.Element, etiqueta: str, base: int, tasa: str, importe: int) -> None:
    ET.SubElement(
        padre,
        etiqueta,
        Base=_m(base),
        Impuesto="002",
        TipoFactor="Tasa",
        TasaOCuota=tasa,
        Importe=_m(importe),
    )


def xml_sin_timbrar(pf: Prefactura, serie: str, folio: int, fecha: datetime) -> str:
    """CFDI 4.0 de la factura global **sin sello ni timbre** (para revisión del contador y
    para el facturador). `fecha` es la hora local de emisión."""
    ET.register_namespace("cfdi", NS_CFDI)
    q = f"{{{NS_CFDI}}}"
    cfg, p = pf.cfg, pf.periodo
    raiz = ET.Element(
        q + "Comprobante",
        {
            "Version": "4.0",
            "Serie": serie,
            "Folio": str(folio),
            "Fecha": fecha.strftime("%Y-%m-%dT%H:%M:%S"),
            "FormaPago": pf.forma_pago,
            "SubTotal": _m(pf.subtotal),
            "Moneda": "MXN",
            "Total": _m(pf.total),
            "TipoDeComprobante": "I",
            "Exportacion": "01",
            "MetodoPago": "PUE",
            "LugarExpedicion": cfg.cp,
        },
    )
    ET.SubElement(
        raiz,
        q + "InformacionGlobal",
        Periodicidad=p.periodicidad,
        Meses=f"{p.mes:02d}",
        Año=str(p.anio),
    )
    ET.SubElement(raiz, q + "Emisor", Rfc=cfg.rfc, Nombre=cfg.nombre, RegimenFiscal=REGIMEN_RESICO)
    ET.SubElement(
        raiz,
        q + "Receptor",
        Rfc=RFC_PUBLICO,
        Nombre=NOMBRE_PUBLICO,
        DomicilioFiscalReceptor=cfg.cp,
        RegimenFiscalReceptor="616",
        UsoCFDI="S01",
    )
    conceptos = ET.SubElement(raiz, q + "Conceptos")
    for c in pf.conceptos:
        nodo = ET.SubElement(
            conceptos,
            q + "Concepto",
            ClaveProdServ="01010101",
            NoIdentificacion=str(c.venta_id),
            Cantidad="1",
            ClaveUnidad="ACT",
            Descripcion="Venta",
            ValorUnitario=_m(c.importe),
            Importe=_m(c.importe),
            ObjetoImp="02",
        )
        tras = ET.SubElement(ET.SubElement(nodo, q + "Impuestos"), q + "Traslados")
        if c.base16:
            _traslado(tras, q + "Traslado", c.base16, "0.160000", c.iva16)
        if c.base0:
            _traslado(tras, q + "Traslado", c.base0, "0.000000", 0)
    imp = ET.SubElement(raiz, q + "Impuestos", TotalImpuestosTrasladados=_m(pf.iva16))
    tras = ET.SubElement(imp, q + "Traslados")
    if pf.base16:
        _traslado(tras, q + "Traslado", pf.base16, "0.160000", pf.iva16)
    if pf.base0:
        _traslado(tras, q + "Traslado", pf.base0, "0.000000", 0)
    ET.indent(raiz)
    cuerpo = ET.tostring(raiz, encoding="unicode")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f"<!-- {AVISO} Falta sello, certificado y timbre fiscal digital. -->\n" + cuerpo + "\n"
    )


def csv_conceptos(pf: Prefactura) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["ticket", "importe_sin_iva", "base16", "iva16", "base0", "total"])
    for c in pf.conceptos:
        w.writerow(
            [
                c.venta_id,
                a_decimal(c.importe),
                a_decimal(c.base16),
                a_decimal(c.iva16),
                a_decimal(c.base0),
                a_decimal(c.importe + c.iva16),
            ]
        )
    w.writerow(
        [
            "TOTAL",
            a_decimal(pf.subtotal),
            a_decimal(pf.base16),
            a_decimal(pf.iva16),
            a_decimal(pf.base0),
            a_decimal(pf.total),
        ]
    )
    return "﻿" + buf.getvalue()
