from datetime import date, datetime
from decimal import Decimal

import pytest
from alembic import command
from sqlalchemy import select

from pos.catalogo import ProductoEntrada, crear_producto
from pos.cfdi import ErrorCfdi, leer_cfdi, leer_complemento_pago
from pos.compras import ErrorCompra, guardar_rfc_negocio, importar, proponer
from pos.db import crear_engine, crear_fabrica_sesiones
from pos.fiscal import (
    AVISO,
    Entradas,
    ErrorFiscal,
    TablaIsr,
    Tramo,
    agregar_deposito,
    calcular,
    calcular_mes,
    csv_compras,
    csv_resumen,
    guardar_datos_mes,
    guardar_tabla_isr,
    parse_tabla_isr,
    tabla_isr,
    texto_tabla,
)
from pos.modelos import Compra, PagoCompra
from pos.pagos_compras import (
    anular_complemento,
    cancelar_nota,
    importar_nota,
    importar_pago,
    pagado,
    proponer_nota,
    proponer_pago,
    proporcion,
)
from pos.usuarios import crear_usuario
from pos.ventas import agregar_producto, cancelar_venta, cobrar, venta_abierta
from tests.cfdi_ejemplo import RFC_NEGOCIO
from tests.fiscal_ejemplo import factura_xml, nota_xml, pago_xml, uuid_n

ZONA = "America/Mexico_City"
TABLA = TablaIsr(
    2026,
    (
        Tramo(2_500_000, Decimal("0.0100")),
        Tramo(5_000_000, Decimal("0.0110")),
        Tramo(8_333_333, Decimal("0.0150")),
    ),
    confirmada=True,
)


# --- Cálculo puro ---


def test_calculo_basico():
    e = Entradas(
        anio=2026,
        mes=12,
        v16=100_000,
        iva16_tickets=16_003,  # suma por ticket: puede diferir del 16% por redondeo
        v0=50_000,
        tickets=40,
        c16=40_000,
        iva_compras=6_400,
        notas_base16=4_000,
        notas_iva16=640,
        tabla=TABLA,
    )
    r = calcular(e)
    assert r.iva_cobrado == 16_003 and r.iva_cobrado_teorico == 16_000
    assert r.iva_acreditable == 5_760
    assert (r.iva_resultado, r.iva_a_pagar, r.iva_saldo_a_favor) == (10_243, 10_243, 0)
    assert r.ingresos == 150_000 and r.tasa_isr == Decimal("0.0100") and r.isr == 1_500
    assert (r.opcion_a, r.opcion_b) == (7_000, 10_500)
    assert r.fecha_limite == date(2027, 1, 17)
    assert r.avisos == []


def test_calculo_saldo_a_favor_y_retenciones():
    e = Entradas(
        anio=2026,
        mes=3,
        v16=10_000,
        iva16_tickets=1_600,
        iva_compras=3_000,
        iva_retenido=100,
        tabla=TABLA,
    )
    r = calcular(e)
    assert (r.iva_resultado, r.iva_a_pagar, r.iva_saldo_a_favor) == (-1_500, 0, 1_500)
    assert r.fecha_limite == date(2026, 4, 17)


def test_tramos_isr():
    assert TABLA.tasa_para(2_500_000) == Decimal("0.0100")  # el límite es inclusivo
    assert TABLA.tasa_para(2_500_001) == Decimal("0.0110")
    assert TABLA.tasa_para(9_000_000) is None
    r = calcular(Entradas(anio=2026, mes=1, v16=9_000_000, tabla=TABLA))
    assert r.isr is None and any("último tramo" in a for a in r.avisos)


def test_avisos_de_calculo():
    sin_confirmar = TablaIsr(2025, TABLA.tramos, confirmada=False)
    r = calcular(
        Entradas(
            anio=2026,
            mes=5,
            v16=1_000,
            ingresos_previos=350_000_000,
            notas_iva16=500,
            tabla=sin_confirmar,
        )
    )
    texto = " ".join(r.avisos)
    assert "se usa la de 2025" in texto
    assert "no está confirmada" in texto
    assert "límite de RESICO" in texto
    sobra = calcular(Entradas(anio=2026, mes=1, iva_compras=100, saldo_favor_aplicado=50))
    assert any("saldo a favor" in a for a in sobra.avisos)
    assert "notas de crédito superan" in texto
    assert "No hay tabla ISR" in " ".join(calcular(Entradas(anio=2026, mes=1)).avisos)


def test_parse_tabla_isr():
    t = parse_tabla_isr("# comentario\n25,000.00  1.00%\n50000 1.1\n\n83,333.33\t1.50 %")
    assert t == [
        Tramo(2_500_000, Decimal("0.01")),
        Tramo(5_000_000, Decimal("0.011")),
        Tramo(8_333_333, Decimal("0.015")),
    ]
    assert texto_tabla(TablaIsr(2026, tuple(t), True)).splitlines()[0] == "25,000.00  1%"
    for malo, msg in [
        ("", "al menos"),
        ("25000", "hasta"),
        ("abc 1%", "monto"),
        ("25000 x%", "tasa"),
        ("25000 50%", "rango"),
        ("50000 1%\n25000 2%", "menor a mayor"),
    ]:
        with pytest.raises(ErrorFiscal, match=msg):
            parse_tabla_isr(malo)


# --- Lectura de XML ---


def test_leer_complemento_pago_20_y_10():
    u = uuid_n(1)
    c = leer_complemento_pago(pago_xml(uuid_n(9), [(u, 58_000, 1, 50_000, 8_000)]))
    assert c.version_pagos == "2.0" and c.cfdi.tipo == "P"
    (d,) = c.documentos
    assert (d.uuid_factura, d.importe_pagado, d.num_parcialidad) == (u, 58_000, 1)
    assert d.trae_impuestos and (d.base16, d.iva16) == (50_000, 8_000)
    assert d.fecha_pago == date(2026, 12, 10) and d.forma_pago == "03"

    c1 = leer_complemento_pago(pago_xml(uuid_n(9), [(u, 58_000, 2)], version="1.0"))
    assert c1.version_pagos == "1.0" and not c1.documentos[0].trae_impuestos

    with pytest.raises(ErrorCfdi):
        leer_complemento_pago(factura_xml(u, 10_000))  # una factura no es complemento


def test_leer_nota_de_credito():
    n = leer_cfdi(nota_xml(uuid_n(5), 10_000, uuid_n(1)), ("E",))
    assert n.tipo == "E" and n.relacionados == [uuid_n(1)] and n.tipo_relacion == "01"
    assert (n.base16, n.iva16, n.total) == (10_000, 1_600, 11_600)


# --- Con base de datos ---


@pytest.fixture
def esc(sesion):
    d = crear_usuario(sesion, "Dueño", "dueno", "1111")
    c = crear_usuario(sesion, "Ana", "cajero", "2222")
    guardar_rfc_negocio(sesion, RFC_NEGOCIO)
    return {"d": d, "c": c}


def importar_factura(sesion, usuario, xml: bytes) -> Compra:
    cfdi = leer_cfdi(xml)
    prop = proponer(sesion, cfdi, {0: {"no_inventariable": True}})
    assert prop.lista, prop.errores
    return importar(sesion, prop, usuario, None)


def test_factura_pue_crea_su_pago(sesion, esc):
    c = importar_factura(sesion, esc["d"], factura_xml(uuid_n(1), 100_000, forma="01"))
    (p,) = sesion.scalars(select(PagoCompra).where(PagoCompra.compra_id == c.id)).all()
    assert (p.origen, p.fecha_pago, p.forma_pago) == ("pue", date(2026, 12, 1), "01")
    assert (p.monto_centavos, p.base16_centavos, p.iva16_centavos) == (116_000, 100_000, 16_000)


def test_ppd_con_complementos_parciales(sesion, esc):
    d = esc["d"]
    c = importar_factura(sesion, d, factura_xml(uuid_n(1), 100_000, metodo="PPD"))
    assert c.fecha_pago is None and pagado(sesion, c) == 0

    # Primer pago (Pagos 2.0 trae el IVA desglosado).
    prop = proponer_pago(
        sesion, leer_complemento_pago(pago_xml(uuid_n(11), [(uuid_n(1), 58_000, 1, 50_000, 8_000)]))
    )
    assert prop.lista and prop.filas[0].saldo_anterior == 116_000
    importar_pago(sesion, prop, d, None)
    assert pagado(sesion, c) == 58_000 and c.fecha_pago is None

    # El mismo complemento otra vez: rechazado.
    otra = proponer_pago(
        sesion, leer_complemento_pago(pago_xml(uuid_n(11), [(uuid_n(1), 58_000, 1, 50_000, 8_000)]))
    )
    assert not otra.lista and "ya está registrado" in otra.errores[0]

    # Más de lo que se debe: rechazado.
    excede = proponer_pago(
        sesion,
        leer_complemento_pago(pago_xml(uuid_n(12), [(uuid_n(1), 60_000, 2)], version="1.0")),
    )
    assert "excede" in excede.filas[0].errores[0]

    # Segundo pago (Pagos 1.0, sin desglose: IVA proporcional) liquida la factura.
    prop2 = proponer_pago(
        sesion,
        leer_complemento_pago(
            pago_xml(uuid_n(12), [(uuid_n(1), 58_000, 2)], fecha_pago="2027-01-05", version="1.0")
        ),
    )
    f = prop2.filas[0]
    assert f.proporcional and (f.base16, f.iva16) == (50_000, 8_000)
    importar_pago(sesion, prop2, d, None)
    assert pagado(sesion, c) == 116_000 and c.fecha_pago == date(2027, 1, 5)

    # Anular el segundo complemento la deja otra vez pendiente.
    with pytest.raises(ErrorCompra, match="motivo"):
        anular_complemento(sesion, uuid_n(12), d, "")
    assert anular_complemento(sesion, uuid_n(12), d, "Se importó por error") == 1
    assert pagado(sesion, c) == 58_000 and c.fecha_pago is None
    with pytest.raises(ErrorCompra, match="Solo el dueño"):
        anular_complemento(sesion, uuid_n(11), esc["c"], "xxx")


def test_complemento_con_errores(sesion, esc):
    importar_factura(sesion, esc["d"], factura_xml(uuid_n(1), 10_000))  # PUE
    prop = proponer_pago(
        sesion,
        leer_complemento_pago(
            pago_xml(uuid_n(20), [(uuid_n(1), 1_000, 1, 862, 138), (uuid_n(2), 1_000, 1, 862, 138)])
        ),
    )
    assert "PUE" in prop.filas[0].errores[0]
    assert "no está registrada" in prop.filas[1].errores[0]
    with pytest.raises(ErrorCompra):
        importar_pago(sesion, prop, esc["d"], None)
    ajeno = proponer_pago(
        sesion,
        leer_complemento_pago(
            pago_xml(uuid_n(21), [(uuid_n(1), 1, 1, 1, 0)], receptor="XAXX010101000")
        ),
    )
    assert "a nombre de" in ajeno.errores[0]


def test_proporcion():
    assert proporcion(16_000, 58_000, 116_000) == 8_000
    assert proporcion(1_000, 1, 3) == 333
    assert proporcion(1_000, 5, 0) == 0


def test_notas_de_credito(sesion, esc):
    d = esc["d"]
    c = importar_factura(sesion, d, factura_xml(uuid_n(1), 100_000))
    prop = proponer_nota(sesion, leer_cfdi(nota_xml(uuid_n(5), 10_000, uuid_n(1)), ("E",)))
    assert prop.lista and prop.compras == [c]
    assert any("inventario" in a for a in prop.avisos)
    nota = importar_nota(sesion, prop, d, "cfdi_recibidos/2026/n.xml")
    assert (nota.compra_id, nota.iva16_centavos, nota.estado) == (c.id, 1_600, "registrada")

    dup = proponer_nota(sesion, leer_cfdi(nota_xml(uuid_n(5), 10_000, uuid_n(1)), ("E",)))
    assert "ya está registrada" in dup.errores[0]

    sin_factura = proponer_nota(sesion, leer_cfdi(nota_xml(uuid_n(6), 1_000, uuid_n(99)), ("E",)))
    assert sin_factura.lista and any("No se encontró" in a for a in sin_factura.avisos)

    cancelar_nota(sesion, nota, d, "Duplicada")
    assert nota.estado == "cancelada"
    with pytest.raises(ErrorCompra, match="ya está cancelada"):
        cancelar_nota(sesion, nota, d, "otra vez")
    # Cancelada, se puede volver a registrar.
    assert proponer_nota(sesion, leer_cfdi(nota_xml(uuid_n(5), 10_000, None), ("E",))).lista


def _productos(sesion):
    def prod(datos):
        return crear_producto(sesion, ProductoEntrada.model_validate(datos))

    ref = prod(
        {
            "nombre": "Refresco",
            "codigo_interno": "REF",
            "unidad_venta": "pieza",
            "precio": "116.00",
            "tasa_iva": "16",
        }
    )
    jit = prod(
        {
            "nombre": "Jitomate",
            "codigo_interno": "JIT",
            "unidad_venta": "pieza",
            "precio": "50.00",
            "tasa_iva": "0",
        }
    )
    return ref, jit


def _vender(sesion, usuario, renglones, cuando, **pago):
    v = venta_abierta(sesion, usuario)
    for producto, cantidad in renglones:
        agregar_producto(sesion, v, producto, cantidad)
    cobrar(sesion, v, ahora=cuando, **pago)
    return v


def test_datos_del_mes(sesion, esc):
    d = esc["d"]
    ref, jit = _productos(sesion)
    # Diciembre: 2 refrescos con tarjeta + 1 jitomate en efectivo; noviembre cuenta como previo.
    _vender(sesion, d, [(ref, "2"), (jit, "1")], datetime(2026, 12, 2, 18), tarjeta=28_200)
    _vender(sesion, d, [(ref, "1")], datetime(2026, 11, 20, 18), efectivo_recibido=11_600)
    # Vendida el 31 de diciembre (hora local) y cancelada en enero: ya no cuenta.
    v = _vender(sesion, d, [(ref, "1")], datetime(2027, 1, 1, 5), efectivo_recibido=11_600)
    cancelar_venta(sesion, v, d, "Error", ahora=datetime(2027, 1, 3, 18))

    importar_factura(sesion, d, factura_xml(uuid_n(1), 50_000))  # PUE con tarjeta
    importar_factura(sesion, d, factura_xml(uuid_n(2), 300_000, forma="01"))  # efectivo > $2,000
    importar_factura(sesion, d, factura_xml(uuid_n(3), 1_000, fecha="2026-11-30"))  # otro mes
    ppd = importar_factura(sesion, d, factura_xml(uuid_n(4), 20_000, metodo="PPD"))
    nota = proponer_nota(sesion, leer_cfdi(nota_xml(uuid_n(5), 10_000, uuid_n(1)), ("E",)))
    importar_nota(sesion, nota, d, None)
    agregar_deposito(sesion, date(2026, 12, 3), 27_500, 700, "", d.id)
    guardar_datos_mes(sesion, 2026, 12, 100, 0, "  retención de prueba ")

    r, det = calcular_mes(sesion, 2026, 12, ZONA)
    e = r.e
    assert (e.v16, e.iva16_tickets, e.v0, e.tickets) == (20_000, 3_200, 5_000, 1)
    assert e.ingresos_previos == 10_000
    assert (e.c16, e.iva_compras) == (50_000, 8_000)
    assert e.notas_iva16 == 1_600 and r.iva_acreditable == 6_400
    assert e.iva_retenido == 100 and det.datos.notas == "retención de prueba"
    assert r.iva_resultado == 3_200 - 6_400 - 100 and r.iva_saldo_a_favor == 3_300
    assert (e.ventas_tarjeta, e.depositos_terminal, r.diferencia_tarjeta) == (28_200, 28_200, 0)
    assert [f.acreditable for f in det.pagos] == [True, False]
    assert det.ppd_pendientes == [ppd]
    assert [x.id for x in det.canceladas_despues] == [v.id]
    assert e.tabla.anio == 2026 and not e.tabla.confirmada
    assert r.tasa_isr == Decimal("0.0100") and r.isr == 250
    avisos = " ".join(r.avisos)
    assert "cancelaron después" in avisos and "PPD" in avisos and "efectivo" in avisos

    resumen = csv_resumen(r)
    assert resumen.startswith("﻿") and AVISO in resumen and "diciembre 2026" in resumen
    compras = csv_compras(det)
    assert compras.count("\n") == 4  # encabezado + 2 pagos + 1 nota
    assert "nota de crédito" in compras and "-1600.00" not in compras and "-16.00" in compras


def test_guardar_tabla_isr(sesion):
    assert tabla_isr(sesion, 2027).anio == 2026  # la sembrada, como respaldo
    guardar_tabla_isr(sesion, 2027, "30,000 1%\n60,000 1.2%", confirmada=True)
    t = tabla_isr(sesion, 2027)
    assert t.anio == 2027 and t.confirmada and t.tasa_para(3_000_001) == Decimal("0.012")
    assert tabla_isr(sesion, 2026).anio == 2026
    assert tabla_isr(sesion, 2019) is None
    with pytest.raises(ErrorFiscal):
        guardar_tabla_isr(sesion, 1999, "1 1%", True)


def test_validaciones_de_captura(sesion, esc):
    with pytest.raises(ErrorFiscal):
        agregar_deposito(sesion, date(2026, 12, 1), 0, 0, "", esc["d"].id)
    with pytest.raises(ErrorFiscal):
        agregar_deposito(sesion, date(2026, 12, 1), 100, -1, "", esc["d"].id)
    with pytest.raises(ErrorFiscal):
        guardar_datos_mes(sesion, 2026, 13, 0, 0, "")
    with pytest.raises(ErrorFiscal):
        guardar_datos_mes(sesion, 2026, 12, -1, 0, "")


def test_migracion_crea_pagos_de_compras_pue(ajustes, alembic_cfg):
    command.upgrade(alembic_cfg, "head")
    engine = crear_engine(ajustes.url_db)
    with crear_fabrica_sesiones(engine)() as s:
        d = crear_usuario(s, "Dueño", "dueno", "1111")
        guardar_rfc_negocio(s, RFC_NEGOCIO)
        importar_factura(s, d, factura_xml(uuid_n(1), 10_000))
        importar_factura(s, d, factura_xml(uuid_n(2), 10_000, metodo="PPD"))
        s.commit()
    engine.dispose()

    command.downgrade(alembic_cfg, "0005")
    command.upgrade(alembic_cfg, "head")

    engine = crear_engine(ajustes.url_db)
    with crear_fabrica_sesiones(engine)() as s:
        pagos = s.scalars(select(PagoCompra)).all()
        assert [(p.origen, p.monto_centavos, p.iva16_centavos) for p in pagos] == [
            ("pue", 11_600, 1_600)
        ]
    engine.dispose()
