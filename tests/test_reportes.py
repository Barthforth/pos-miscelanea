from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from pos.catalogo import ProductoEntrada, crear_producto
from pos.inventario import registrar_merma
from pos.reportes import (
    ErrorReporte,
    Periodo,
    base_sin_iva,
    costo_de,
    margen,
    mermas,
    periodo,
    periodos_rapidos,
    por_categoria,
    sin_movimiento,
    total_utilidad,
    utilidad_csv,
    utilidad_por_producto,
    ventas_por_dia,
)
from pos.usuarios import crear_usuario
from pos.ventas import agregar_producto, cancelar_venta, cobrar, venta_abierta

ZONA = "America/Mexico_City"
DIC = Periodo(date(2026, 12, 1), date(2026, 12, 31))


# --- Funciones puras ---


def test_funciones_puras():
    assert base_sin_iva(1800, "16") == 1552  # 15.517
    assert base_sin_iva(2400, "0") == 2400
    assert costo_de(1200, 3000) == 3600
    assert costo_de(2500, 750) == 1875  # 0.750 kg a $25.00/kg
    assert margen(1055, 4655) == Decimal("22.7")
    assert margen(0, 0) is None


def test_periodos():
    assert periodo(date(2026, 12, 1), date(2026, 12, 4)).dias == 4
    with pytest.raises(ErrorReporte, match="anterior"):
        periodo(date(2026, 12, 4), date(2026, 12, 1))
    with pytest.raises(ErrorReporte, match="400"):
        periodo(date(2025, 1, 1), date(2026, 12, 1))
    r = periodos_rapidos(date(2026, 3, 15))
    assert r["Este mes"] == Periodo(date(2026, 3, 1), date(2026, 3, 15))
    assert r["Mes pasado"] == Periodo(date(2026, 2, 1), date(2026, 2, 28))
    assert r["Últimos 7 días"].dias == 7


# --- Con base de datos ---


@pytest.fixture
def esc(sesion):
    d = crear_usuario(sesion, "Dueño", "dueno", "1111")

    def prod(datos):
        return crear_producto(sesion, ProductoEntrada.model_validate(datos))

    ref = prod(
        {
            "nombre": "Refresco",
            "codigo_barras": "7500000000001",
            "categoria": "Bebidas",
            "unidad_venta": "pieza",
            "precio": "18.00",
            "costo": "12.00",
            "tasa_iva": "16",
        }
    )
    jit = prod(
        {
            "nombre": "Jitomate",
            "codigo_interno": "JIT",
            "categoria": "Verdura",
            "unidad_venta": "kg",
            "precio": "32.00",
            "tasa_iva": "0",
        }
    )
    chicle = prod(
        {
            "nombre": "Chicle",
            "codigo_interno": "CHI",
            "unidad_venta": "pieza",
            "precio": "2.00",
            "costo": "1.00",
            "tasa_iva": "16",
        }
    )
    return {"d": d, "ref": ref, "jit": jit, "chicle": chicle}


def vender(sesion, usuario, renglones, cuando, **pago):
    v = venta_abierta(sesion, usuario)
    for producto, cantidad in renglones:
        agregar_producto(sesion, v, producto, cantidad)
    cobrar(sesion, v, ahora=cuando, **pago)
    return v


def test_utilidad_por_producto_y_categoria(sesion, esc):
    d, ref, jit = esc["d"], esc["ref"], esc["jit"]
    vender(
        sesion, d, [(ref, "3"), (jit, "0.750")], datetime(2026, 12, 2, 18), efectivo_recibido=7800
    )
    v = vender(sesion, d, [(ref, "10")], datetime(2026, 12, 2, 19), efectivo_recibido=18000)
    cancelar_venta(sesion, v, d, "Prueba")  # las canceladas no cuentan
    vender(sesion, d, [(ref, "5")], datetime(2026, 11, 30, 18), efectivo_recibido=9000)  # fuera
    ref.costo_centavos = 2000  # subir el costo después no cambia la utilidad ya vendida
    sesion.flush()

    filas = utilidad_por_producto(sesion, DIC, ZONA)
    assert [f.nombre for f in filas] == ["Refresco", "Jitomate"]
    r, j = filas
    assert (r.cantidad_milesimas, r.venta, r.venta_sin_iva, r.costo) == (3000, 5400, 4655, 3600)
    assert r.utilidad == 1055 and r.margen == Decimal("22.7")
    assert (j.venta, j.venta_sin_costo, j.costo, j.utilidad, j.margen) == (2400, 2400, 0, 0, None)

    t = total_utilidad(filas)
    assert (t.venta, t.venta_sin_iva, t.utilidad, t.venta_sin_costo) == (7800, 7055, 1055, 2400)
    assert [c.nombre for c in por_categoria(filas)] == ["Bebidas", "Verdura"]

    por_cantidad = utilidad_por_producto(sesion, DIC, ZONA, orden="cantidad")
    assert por_cantidad[0].nombre == "Refresco"

    csv = utilidad_csv(filas)
    assert csv.startswith("﻿producto,categoria")
    assert "Refresco,Bebidas,pieza,3.000,54.00,46.55,36.00,10.55,22.7,0.00" in csv


def test_ventas_por_dia_usa_el_dia_local(sesion, esc):
    d, ref = esc["d"], esc["ref"]
    # 05:00 UTC del 4 de diciembre = 23:00 del 3 en el centro de México.
    vender(sesion, d, [(ref, "1")], datetime(2026, 12, 4, 5), efectivo_recibido=1800)
    vender(sesion, d, [(ref, "2")], datetime(2026, 12, 4, 15), tarjeta=3600)
    dias, total = ventas_por_dia(sesion, DIC, ZONA)
    assert [(f.fecha, f.tickets, f.total) for f in dias] == [
        (date(2026, 12, 3), 1, 1800),
        (date(2026, 12, 4), 1, 3600),
    ]
    assert total.total == 5400 and total.por_forma["tarjeta"] == 3600
    assert total.ticket_promedio == 2700
    assert total.iva16 == 5400 - 4655


def test_sin_movimiento(sesion, esc):
    d, ref = esc["d"], esc["ref"]
    vender(sesion, d, [(ref, "1")], datetime(2026, 12, 1, 18), efectivo_recibido=1800)
    nombres = [f.producto.nombre for f in sin_movimiento(sesion, 30, ahora=datetime(2026, 12, 4))]
    assert "Refresco" not in nombres and {"Jitomate", "Chicle"} <= set(nombres)
    fila = next(
        f for f in sin_movimiento(sesion, 30, ahora=datetime(2027, 2, 1)) if f.producto == ref
    )
    assert fila.ultima_venta == datetime(2026, 12, 1, 18)
    with pytest.raises(ErrorReporte):
        sin_movimiento(sesion, 0)


def test_mermas_valuadas_por_causa(sesion, esc):
    d = esc["d"]
    registrar_merma(sesion, esc["ref"], "2", "danado", "Se cayeron", d)
    registrar_merma(sesion, esc["chicle"], "5", "caducado", None, d)
    registrar_merma(sesion, esc["jit"], "1", "caducado", None, d)  # sin costo
    hoy = datetime.now(ZoneInfo(ZONA)).date()
    r = mermas(sesion, Periodo(hoy.replace(day=1), hoy), ZONA)
    assert len(r.movimientos) == 3
    assert r.por_causa["danado"] == 2400 and r.por_causa["caducado"] == 500
    assert r.total == 2900 and r.sin_costo == 1
