from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from defusedxml import ElementTree as ET

from pos.catalogo import ProductoEntrada, crear_producto
from pos.compras import guardar_rfc_negocio
from pos.dinero import redondear_a_centavos
from pos.factura_global import (
    Concepto,
    ConfigGlobal,
    ErrorFacturaGlobal,
    Periodo,
    Prefactura,
    armar,
    config_global,
    csv_conceptos,
    descartar,
    guardar_config_global,
    limites_iva,
    marcar_facturada_aparte,
    pendientes,
    periodo_de,
    prefactura_de,
    preparar,
    quitar_facturada_aparte,
    xml_sin_timbrar,
)
from pos.facturador import (
    Comprobante,
    ErrorFacturador,
    FacturadorBase,
    FacturadorSinConexion,
    ResultadoTimbrado,
    timbrar_global,
)
from pos.usuarios import crear_usuario
from pos.ventas import agregar_producto, cancelar_venta, cobrar, venta_abierta
from tests.cfdi_ejemplo import RFC_NEGOCIO

ZONA = "America/Mexico_City"
NS = {"cfdi": "http://www.sat.gob.mx/cfd/4"}


# --- Periodos -------------------------------------------------------------------------------


def test_periodos():
    assert periodo_de(date(2026, 12, 5), "01") == Periodo(
        date(2026, 12, 5), date(2026, 12, 5), "01"
    )
    # Semana de lunes a domingo...
    assert periodo_de(date(2026, 12, 9), "02") == Periodo(
        date(2026, 12, 7), date(2026, 12, 13), "02"
    )
    # ...que se corta al cambiar de mes (InformacionGlobal lleva un solo mes).
    assert periodo_de(date(2026, 12, 30), "02") == Periodo(
        date(2026, 12, 28), date(2026, 12, 31), "02"
    )
    assert periodo_de(date(2027, 1, 2), "02") == Periodo(date(2027, 1, 1), date(2027, 1, 3), "02")
    assert periodo_de(date(2027, 2, 20), "03") == Periodo(
        date(2027, 2, 16), date(2027, 2, 28), "03"
    )
    assert periodo_de(date(2027, 2, 15), "03").inicio == date(2027, 2, 1)
    assert periodo_de(date(2028, 2, 10), "04").fin == date(2028, 2, 29)
    with pytest.raises(ErrorFacturaGlobal):
        periodo_de(date(2026, 1, 1), "05")
    p = periodo_de(date(2026, 12, 5), "01")
    assert p.limite(ZONA) == datetime(2026, 12, 7, 0, 0, tzinfo=ZoneInfo(ZONA))
    assert p.nombre == "05/12/2026"
    assert periodo_de(date(2026, 12, 9), "02").nombre == "07/12 al 13/12/2026"


def test_iva_por_ticket_siempre_dentro_del_rango_del_sat():
    """Con el desglose por ticket (D-012) el IVA de cada concepto cae en el rango que valida
    el SAT, para cualquier total de $0.01 a $300.00."""
    for total in range(1, 30_001):
        base = redondear_a_centavos(Decimal(total) / Decimal("1.16"))
        iva = total - base
        bajo, alto = limites_iva(base)
        assert bajo <= iva <= alto, total


def test_forma_de_pago_predominante():
    pf = Prefactura(ConfigGlobal(), Periodo(date(2026, 1, 1), date(2026, 1, 1), "01"))
    assert pf.forma_pago == "01"
    pf.por_forma = {"01": 500, "28": 700}
    assert pf.forma_pago == "28"
    pf.por_forma = {"28": 500, "01": 500}  # empate: gana efectivo
    assert pf.forma_pago == "01"


# --- Con base de datos ----------------------------------------------------------------------


@pytest.fixture
def esc(sesion):
    d = crear_usuario(sesion, "Dueño", "dueno", "1111")
    c = crear_usuario(sesion, "Ana", "cajero", "2222")
    guardar_rfc_negocio(sesion, RFC_NEGOCIO)

    def prod(datos):
        return crear_producto(sesion, ProductoEntrada.model_validate(datos))

    ref = prod(
        {
            "nombre": "Refresco",
            "codigo_interno": "REF",
            "unidad_venta": "pieza",
            "precio": "18.00",
            "tasa_iva": "16",
        }
    )
    hue = prod(
        {
            "nombre": "Huevo",
            "codigo_interno": "HUE",
            "unidad_venta": "pieza",
            "precio": "50.00",
            "tasa_iva": "0",
        }
    )
    return {"d": d, "c": c, "ref": ref, "hue": hue}


def configurar(sesion, periodicidad="01"):
    return guardar_config_global(sesion, "Juana Pérez López", "72000", periodicidad, "g", "28")


def vender(sesion, usuario, renglones, cuando, **pago):
    v = venta_abierta(sesion, usuario)
    for producto, cantidad in renglones:
        agregar_producto(sesion, v, producto, cantidad)
    cobrar(sesion, v, ahora=cuando, **pago)
    return v


def test_configuracion(sesion, esc):
    assert set(config_global(sesion).faltantes) == {
        "nombre del emisor",
        "código postal de expedición",
        "periodicidad",
        "clave SAT de los cobros con tarjeta",
    }
    cfg = configurar(sesion)
    assert (cfg.nombre, cfg.serie, cfg.forma_tarjeta, cfg.rfc) == (
        "JUANA PÉREZ LÓPEZ",
        "G",
        "28",
        RFC_NEGOCIO,
    )
    assert cfg.faltantes == []
    for args, msg in [
        (("x", "72000", "01", "G", "28"), "nombre"),
        (("Juana", "7200", "01", "G", "28"), "postal"),
        (("Juana", "72000", "05", "G", "28"), "periodicidad"),
        (("Juana", "72000", "01", "G-1", "28"), "serie"),
        (("Juana", "72000", "01", "G", "01"), "tarjeta"),
    ]:
        with pytest.raises(ErrorFacturaGlobal, match=msg):
            guardar_config_global(sesion, *args)


def test_preparar_diaria(sesion, esc, tmp_path):
    d, ref, hue = esc["d"], esc["ref"], esc["hue"]
    configurar(sesion)
    dia = date(2026, 12, 2)
    v1 = vender(sesion, d, [(ref, "2"), (hue, "1")], datetime(2026, 12, 2, 16), tarjeta=8_600)
    v2 = vender(sesion, d, [(ref, "1")], datetime(2026, 12, 2, 18), efectivo_recibido=2_000)
    v3 = vender(sesion, d, [(hue, "1")], datetime(2026, 12, 2, 19), efectivo_recibido=5_000)
    cancelada = vender(sesion, d, [(ref, "1")], datetime(2026, 12, 2, 20), efectivo_recibido=1_800)
    cancelar_venta(sesion, cancelada, d, "Error")
    aparte = vender(sesion, d, [(ref, "3")], datetime(2026, 12, 2, 21), efectivo_recibido=5_400)
    marcar_facturada_aparte(sesion, aparte, d, "A-1234")
    otro_dia = vender(sesion, d, [(ref, "1")], datetime(2026, 12, 3, 16), efectivo_recibido=1_800)
    # 2 de diciembre 23:30 hora local = 3 de diciembre 05:30 UTC: es del día 2.
    noche = vender(sesion, d, [(ref, "1")], datetime(2026, 12, 3, 5, 30), efectivo_recibido=1_800)

    with pytest.raises(ErrorFacturaGlobal, match="no termina"):
        preparar(sesion, dia, d, ZONA, hoy=dia)
    with pytest.raises(ErrorFacturaGlobal, match="dueño"):
        preparar(sesion, dia, esc["c"], ZONA, hoy=date(2026, 12, 3))

    fg = preparar(sesion, dia, d, ZONA, hoy=date(2026, 12, 3))
    assert (fg.serie, fg.folio, fg.periodicidad, fg.mes, fg.anio) == ("G", 1, "01", 12, 2026)
    assert [v.id for v in fg.ventas] == [v1.id, v2.id, v3.id, noche.id]
    # 4 refrescos a $18 (uno de $36: base 31.03) + 2 huevos a $50.
    assert (fg.base16_centavos, fg.iva16_centavos, fg.base0_centavos) == (6_207, 993, 10_000)
    assert fg.total_centavos == 17_200 == sum(v.total_centavos for v in fg.ventas)
    assert fg.forma_pago == "01"  # efectivo $86.00 contra tarjeta $86.00: empate, gana 01
    assert otro_dia.factura_global_id is None and aparte.factura_global_id is None

    with pytest.raises(ErrorFacturaGlobal, match="No hay ventas"):
        preparar(sesion, dia, d, ZONA, hoy=date(2026, 12, 3))
    with pytest.raises(ErrorFacturaGlobal, match="ya está en una factura global"):
        marcar_facturada_aparte(sesion, v1, d, "A-99")

    # XML sin timbrar.
    pf = prefactura_de(sesion, fg)
    xml = xml_sin_timbrar(pf, fg.serie, fg.folio, datetime(2026, 12, 3, 9, 0))
    assert "Sin timbrar" in xml
    raiz = ET.fromstring(xml.split("-->", 1)[1])
    assert raiz.get("SubTotal") == "162.07" and raiz.get("Total") == "172.00"
    assert raiz.get("FormaPago") == "01" and raiz.get("MetodoPago") == "PUE"
    assert raiz.get("LugarExpedicion") == "72000" and raiz.get("Serie") == "G"
    ig = raiz.find("cfdi:InformacionGlobal", NS)
    assert (ig.get("Periodicidad"), ig.get("Meses"), ig.get("Año")) == ("01", "12", "2026")
    rec = raiz.find("cfdi:Receptor", NS)
    assert (rec.get("Rfc"), rec.get("RegimenFiscalReceptor"), rec.get("UsoCFDI")) == (
        "XAXX010101000",
        "616",
        "S01",
    )
    assert raiz.find("cfdi:Emisor", NS).get("RegimenFiscal") == "626"
    conceptos = raiz.findall("cfdi:Conceptos/cfdi:Concepto", NS)
    assert [c.get("NoIdentificacion") for c in conceptos] == [
        str(v.id) for v in (v1, v2, v3, noche)
    ]
    mixto = conceptos[0].findall("cfdi:Impuestos/cfdi:Traslados/cfdi:Traslado", NS)
    assert [(t.get("TasaOCuota"), t.get("Base"), t.get("Importe")) for t in mixto] == [
        ("0.160000", "31.03", "4.97"),
        ("0.000000", "50.00", "0.00"),
    ]
    assert all(t.get("TipoFactor") == "Tasa" for t in mixto)
    total_imp = raiz.find("cfdi:Impuestos", NS)
    assert total_imp.get("TotalImpuestosTrasladados") == "9.93"
    assert sum(Decimal(c.get("Importe")) for c in conceptos) == Decimal("162.07")

    csv = csv_conceptos(pf)
    assert csv.startswith("﻿") and csv.count("\n") == 6 and "TOTAL,162.07" in csv

    # Descartar libera las ventas y se puede volver a preparar con el siguiente folio.
    with pytest.raises(ErrorFacturaGlobal, match="motivo"):
        descartar(sesion, fg, d, "")
    descartar(sesion, fg, d, "Prueba")
    assert fg.estado == "descartada" and v1.factura_global_id is None
    fg2 = preparar(sesion, dia, d, ZONA, hoy=date(2026, 12, 3))
    assert fg2.folio == 2 and fg2.tickets == 4
    with pytest.raises(ErrorFacturaGlobal):
        descartar(sesion, fg, d, "otra vez")

    # Quitar la marca de facturada aparte la regresa a lo pendiente.
    quitar_facturada_aparte(sesion, aparte, d)
    fg3 = preparar(sesion, dia, d, ZONA, hoy=date(2026, 12, 3))
    assert [v.id for v in fg3.ventas] == [aparte.id]


def test_marcar_facturada_aparte(sesion, esc):
    v = vender(sesion, esc["d"], [(esc["ref"], "1")], datetime(2026, 12, 2, 16), tarjeta=1_800)
    with pytest.raises(ErrorFacturaGlobal, match="folio"):
        marcar_facturada_aparte(sesion, v, esc["d"], "")
    with pytest.raises(ErrorFacturaGlobal, match="dueño"):
        marcar_facturada_aparte(sesion, v, esc["c"], "A-1")
    cancelar_venta(sesion, v, esc["d"], "Error")
    with pytest.raises(ErrorFacturaGlobal, match="cobrada"):
        marcar_facturada_aparte(sesion, v, esc["d"], "A-1")


def test_pendientes_y_plazos(sesion, esc):
    d, ref = esc["d"], esc["ref"]
    assert pendientes(sesion, config_global(sesion), datetime.now(ZoneInfo(ZONA)), ZONA) == []
    cfg = configurar(sesion, "02")
    vender(sesion, d, [(ref, "1")], datetime(2026, 11, 30, 18), efectivo_recibido=1_800)
    vender(sesion, d, [(ref, "1")], datetime(2026, 12, 1, 18), efectivo_recibido=1_800)
    vender(sesion, d, [(ref, "2")], datetime(2026, 12, 2, 18), efectivo_recibido=3_600)
    vender(sesion, d, [(ref, "1")], datetime(2026, 12, 8, 18), efectivo_recibido=1_800)
    ahora = datetime(2026, 12, 7, 12, 0, tzinfo=ZoneInfo(ZONA))
    ps = pendientes(sesion, cfg, ahora, ZONA)
    assert [(p.periodo.inicio, p.periodo.fin, p.tickets, p.total) for p in ps] == [
        (date(2026, 11, 30), date(2026, 11, 30), 1, 1_800),  # lunes 30: la semana se corta
        (date(2026, 12, 1), date(2026, 12, 6), 2, 5_400),
        (date(2026, 12, 7), date(2026, 12, 13), 1, 1_800),
    ]
    assert [(p.cerrado, p.vencido) for p in ps] == [(True, True), (True, False), (False, False)]
    assert ps[1].limite == datetime(2026, 12, 8, 0, 0, tzinfo=ZoneInfo(ZONA))


class FacturadorFalso(FacturadorBase):
    nombre = "falso"
    conectado = True

    def __init__(self):
        self.recibido = None

    def timbrar(self, c: Comprobante) -> ResultadoTimbrado:
        self.recibido = c
        return ResultadoTimbrado(
            "aaaaaaaa-0000-4000-8000-000000000001", "F1", c.pf.total, b"<timbrado/>"
        )


def test_timbrar_con_la_interfaz(sesion, esc, tmp_path):
    d = esc["d"]
    configurar(sesion)
    v = vender(sesion, d, [(esc["ref"], "1")], datetime(2026, 12, 2, 16), tarjeta=1_800)
    fg = preparar(sesion, date(2026, 12, 2), d, ZONA, hoy=date(2026, 12, 3))
    assert fg.forma_pago == "28"

    with pytest.raises(ErrorFacturador, match="no está configurado"):
        timbrar_global(sesion, fg, FacturadorSinConexion(), d, tmp_path, ZONA)
    assert fg.estado == "preparada"

    falso = FacturadorFalso()
    timbrar_global(sesion, fg, falso, d, tmp_path, ZONA)
    assert falso.recibido.serie == fg.serie and falso.recibido.pf.total == fg.total_centavos
    assert fg.estado == "timbrada" and fg.uuid == "AAAAAAAA-0000-4000-8000-000000000001"
    assert (tmp_path / fg.archivo_xml).read_bytes() == b"<timbrado/>"
    with pytest.raises(ErrorFacturaGlobal, match="preparada"):
        timbrar_global(sesion, fg, falso, d, tmp_path, ZONA)
    with pytest.raises(ErrorFacturaGlobal):
        descartar(sesion, fg, d, "No se puede")

    # Una venta cancelada después de preparar bloquea el timbrado.
    v2 = vender(sesion, d, [(esc["ref"], "1")], datetime(2026, 12, 4, 16), tarjeta=1_800)
    fg2 = preparar(sesion, date(2026, 12, 4), d, ZONA, hoy=date(2026, 12, 5))
    cancelar_venta(sesion, v2, d, "Devolución")
    with pytest.raises(ErrorFacturaGlobal, match="canceladas"):
        timbrar_global(sesion, fg2, falso, d, tmp_path, ZONA)
    assert v.factura_global_id == fg.id


def test_ticket_en_cero_se_omite():
    cfg = ConfigGlobal(RFC_NEGOCIO, "X", "72000", "01", "G", "28")

    class V:
        def __init__(self, i, total):
            self.id, self.total_centavos = i, total
            self.base16_centavos, self.iva16_centavos, self.total0_centavos = 0, 0, total
            self.pagos = []

    pf = armar(cfg, periodo_de(date(2026, 12, 1), "01"), [V(1, 0), V(2, 500)])
    assert pf.omitidas_en_cero == 1 and [c.venta_id for c in pf.conceptos] == [2]
    assert pf.conceptos[0] == Concepto(2, 0, 0, 500)
