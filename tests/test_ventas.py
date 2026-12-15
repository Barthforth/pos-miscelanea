from datetime import date, datetime
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st
from sqlalchemy import select

from pos.catalogo import ProductoEntrada, crear_producto
from pos.modelos import Venta
from pos.usuarios import crear_usuario
from pos.ventas import (
    ErrorVenta,
    agregar_por_entrada,
    agregar_producto,
    calcular_pago,
    cambiar_cantidad,
    cancelar_venta,
    cobrar,
    desglose,
    en_espera,
    importe_linea,
    limites_dia_utc,
    parse_cantidad,
    poner_en_espera,
    quitar_linea,
    recuperar,
    resumir,
    separar_entrada,
    venta_abierta,
    ventas_del_dia,
)

# --- Funciones puras ---


@pytest.mark.parametrize(
    ("texto", "unidad", "esperado"),
    [
        (None, "pieza", 1000),
        ("", "pieza", 1000),
        ("3", "pieza", 3000),
        ("0.750", "kg", 750),
        ("1.5", "kg", 1500),
        ("2kg", "kg", 2000),
        ("750g", "kg", 750),
        (" 0.5 kg", "kg", 500),
    ],
)
def test_parse_cantidad(texto, unidad, esperado):
    assert parse_cantidad(texto, unidad) == esperado


@pytest.mark.parametrize(
    ("texto", "unidad"),
    [
        ("0", "pieza"),
        ("1.5", "pieza"),
        ("1000", "pieza"),
        ("", "kg"),
        ("0", "kg"),
        ("0,750", "kg"),
        ("1.2345", "kg"),
        ("101", "kg"),
        ("abc", "kg"),
    ],
)
def test_parse_cantidad_invalida(texto, unidad):
    with pytest.raises(ErrorVenta):
        parse_cantidad(texto, unidad)


def test_importe_linea_redondeo():
    assert importe_linea(3200, 750) == 2400  # 0.750 kg × $32.00
    assert importe_linea(2999, 333) == 999  # 998.667 -> 999
    assert importe_linea(1850, 3000) == 5550


def test_separar_entrada():
    assert separar_entrada("3*7500000000001") == ("3", "7500000000001")
    assert separar_entrada(" 0.5 * JIT ") == ("0.5", "JIT")
    assert separar_entrada("coca") == (None, "coca")


def test_desglose_ejemplo():
    d = desglose([("16", 1800), ("16", 2200), ("0", 1900)])
    assert d.total16 == 4000
    assert d.base16 == 3448  # 4000 / 1.16 = 3448.27
    assert d.iva16 == 552
    assert d.total0 == 1900 and d.total == 5900


@given(st.lists(st.tuples(st.sampled_from(["16", "0"]), st.integers(0, 10**7)), max_size=30))
def test_desglose_siempre_cuadra(lineas):
    d = desglose(lineas)
    assert d.base16 + d.iva16 == d.total16
    assert d.total == sum(imp for _, imp in lineas)
    # El IVA queda a menos de un centavo de base × 16 % (tolerancia de CFDI).
    assert abs(Decimal(d.iva16) - Decimal(d.base16) * Decimal("0.16")) <= 1


def test_calcular_pago_efectivo_con_cambio():
    r = calcular_pago(5900, efectivo_recibido=10000)
    assert [(p.forma, p.monto, p.recibido, p.cambio) for p in r.pagos] == [
        ("efectivo", 5900, 10000, 4100)
    ]
    assert r.cambio == 4100


def test_calcular_pago_combinado():
    r = calcular_pago(5900, efectivo_recibido=2000, tarjeta=4000)
    assert [(p.forma, p.monto) for p in r.pagos] == [("tarjeta", 4000), ("efectivo", 1900)]
    assert r.cambio == 100


def test_calcular_pago_solo_tarjeta():
    r = calcular_pago(5900, tarjeta=5900)
    assert r.cambio == 0 and len(r.pagos) == 1


@pytest.mark.parametrize(
    ("kwargs", "mensaje"),
    [
        ({"efectivo_recibido": 5000}, "Falta"),
        ({"tarjeta": 6000}, "exceden"),
        ({"tarjeta": 5900, "efectivo_recibido": 100}, "no captures efectivo"),
        ({"tarjeta": -1}, "negativos"),
    ],
)
def test_calcular_pago_errores(kwargs, mensaje):
    with pytest.raises(ErrorVenta, match=mensaje):
        calcular_pago(5900, **kwargs)


def test_ticket_vacio_no_se_cobra():
    with pytest.raises(ErrorVenta, match="vacío"):
        calcular_pago(0, efectivo_recibido=100)


def test_limites_dia_utc_mexico():
    # Centro de México: UTC-6 sin horario de verano.
    inicio, fin = limites_dia_utc(date(2026, 12, 3), "America/Mexico_City")
    assert inicio == datetime(2026, 12, 3, 6, 0)
    assert fin == datetime(2026, 12, 4, 6, 0)


# --- Con base de datos ---


def producto(sesion, **cambios):
    datos = {
        "nombre": "Refresco",
        "codigo_barras": "7500000000001",
        "unidad_venta": "pieza",
        "precio": "18.00",
        "tasa_iva": "16",
    }
    datos.update(cambios)
    return crear_producto(sesion, ProductoEntrada.model_validate(datos))


@pytest.fixture
def escenario(sesion):
    u = crear_usuario(sesion, "Ana", "cajero", "1111")
    d = crear_usuario(sesion, "Dueño", "dueno", "2222")
    refresco = producto(sesion)
    papas = producto(
        sesion, nombre="Papas", codigo_barras="7500000000002", precio="19.00", tasa_iva="0"
    )
    jitomate = producto(
        sesion,
        nombre="Jitomate",
        codigo_barras=None,
        codigo_interno="JIT",
        unidad_venta="kg",
        precio="32.00",
        tasa_iva="0",
    )
    return {"u": u, "d": d, "refresco": refresco, "papas": papas, "jitomate": jitomate}


def test_flujo_completo(sesion, escenario):
    u = escenario["u"]
    v = venta_abierta(sesion, u)
    agregar_por_entrada(sesion, v, "7500000000001")
    agregar_por_entrada(sesion, v, "7500000000001")  # se suma al mismo renglón
    agregar_por_entrada(sesion, v, "7500000000002")
    agregar_por_entrada(sesion, v, "0.750*jit")
    assert [(lin.descripcion, lin.cantidad_milesimas) for lin in v.lineas] == [
        ("Refresco", 2000),
        ("Papas", 1000),
        ("Jitomate", 750),
    ]
    r = cobrar(sesion, v, efectivo_recibido=10000)
    sesion.commit()
    assert v.estado == "pagada" and v.pagada_en is not None
    assert v.total_centavos == 3600 + 1900 + 2400
    assert (v.total16_centavos, v.base16_centavos, v.iva16_centavos) == (3600, 3103, 497)
    assert v.total0_centavos == 4300
    assert r.cambio == 10000 - 7900
    # El siguiente ticket es nuevo.
    assert venta_abierta(sesion, u).id != v.id


def test_precio_se_congela_al_agregar(sesion, escenario):
    v = venta_abierta(sesion, escenario["u"])
    agregar_producto(sesion, v, escenario["refresco"])
    escenario["refresco"].precio_centavos = 2000
    agregar_producto(sesion, v, escenario["refresco"])
    assert [lin.precio_unitario_centavos for lin in v.lineas] == [1800, 2000]


def test_kg_sin_peso_pide_peso(sesion, escenario):
    v = venta_abierta(sesion, escenario["u"])
    with pytest.raises(ErrorVenta, match="peso"):
        agregar_por_entrada(sesion, v, "JIT")


def test_busqueda_por_nombre(sesion, escenario):
    v = venta_abierta(sesion, escenario["u"])
    lin = agregar_por_entrada(sesion, v, "papas")
    assert lin.descripcion == "Papas"
    producto(sesion, nombre="Papas adobadas", codigo_barras="7500000000004", tasa_iva="0")
    candidatos = agregar_por_entrada(sesion, v, "papas")
    assert isinstance(candidatos, list) and len(candidatos) == 2
    with pytest.raises(ErrorVenta, match="No se encontró"):
        agregar_por_entrada(sesion, v, "zzz")


def test_cambiar_y_quitar(sesion, escenario):
    v = venta_abierta(sesion, escenario["u"])
    lin = agregar_producto(sesion, v, escenario["refresco"])
    cambiar_cantidad(sesion, lin, "5")
    assert lin.importe_centavos == 9000
    quitar_linea(sesion, lin)
    assert v.lineas == []


def test_espera_y_recuperar(sesion, escenario):
    u = escenario["u"]
    v1 = venta_abierta(sesion, u)
    agregar_producto(sesion, v1, escenario["refresco"])
    poner_en_espera(sesion, v1, "Señora Lupe")
    v2 = venta_abierta(sesion, u)
    assert v2.id != v1.id
    agregar_producto(sesion, v2, escenario["papas"])
    recuperar(sesion, u, v1.id)  # v2 pasa a espera automáticamente
    assert v1.estado == "abierta" and v2.estado == "en_espera"
    assert [v.id for v in en_espera(sesion)] == [v2.id]


def test_ticket_vacio_no_va_a_espera(sesion, escenario):
    with pytest.raises(ErrorVenta):
        poner_en_espera(sesion, venta_abierta(sesion, escenario["u"]), "x")


def test_cancelacion(sesion, escenario):
    v = venta_abierta(sesion, escenario["u"])
    agregar_producto(sesion, v, escenario["refresco"])
    cobrar(sesion, v, tarjeta=1800)
    with pytest.raises(ErrorVenta, match="Solo el dueño"):
        cancelar_venta(sesion, v, escenario["u"], "error de captura")
    with pytest.raises(ErrorVenta, match="motivo"):
        cancelar_venta(sesion, v, escenario["d"], "")
    cancelar_venta(sesion, v, escenario["d"], "Cobro duplicado")
    sesion.commit()
    assert v.estado == "cancelada" and v.cancelada_por_id == escenario["d"].id
    with pytest.raises(ErrorVenta):
        cancelar_venta(sesion, v, escenario["d"], "otra vez")


def test_no_se_modifica_ticket_cobrado(sesion, escenario):
    v = venta_abierta(sesion, escenario["u"])
    lin = agregar_producto(sesion, v, escenario["refresco"])
    cobrar(sesion, v, efectivo_recibido=1800)
    with pytest.raises(ErrorVenta):
        agregar_producto(sesion, v, escenario["papas"])
    with pytest.raises(ErrorVenta):
        cambiar_cantidad(sesion, lin, "2")


def test_ventas_del_dia_y_resumen(sesion, escenario):
    u = escenario["u"]
    v1 = venta_abierta(sesion, u)
    agregar_producto(sesion, v1, escenario["refresco"])
    cobrar(sesion, v1, tarjeta=1800, ahora=datetime(2026, 12, 3, 18, 0))  # 12:00 local
    v2 = venta_abierta(sesion, u)
    agregar_producto(sesion, v2, escenario["papas"])
    cobrar(sesion, v2, efectivo_recibido=2000, ahora=datetime(2026, 12, 4, 5, 59))  # 23:59
    v3 = venta_abierta(sesion, u)
    agregar_producto(sesion, v3, escenario["papas"])
    cobrar(sesion, v3, efectivo_recibido=1900, ahora=datetime(2026, 12, 4, 6, 1))  # día sig.
    cancelar_venta(sesion, v1, escenario["d"], "prueba", ahora=datetime(2026, 12, 3, 19, 0))
    sesion.commit()

    ventas = ventas_del_dia(sesion, date(2026, 12, 3), "America/Mexico_City")
    assert {v.id for v in ventas} == {v1.id, v2.id}
    r = resumir(ventas)
    assert (r.tickets, r.canceladas, r.total) == (1, 1, 1900)
    assert r.por_forma == {"efectivo": 1900, "tarjeta": 0, "transferencia": 0, "fiado": 0}


def test_restriccion_de_totales_en_la_base(sesion, escenario):
    from sqlalchemy.exc import IntegrityError

    v = Venta(usuario_id=escenario["u"].id, estado="abierta", total_centavos=100)
    sesion.add(v)
    with pytest.raises(IntegrityError):
        sesion.flush()


def test_sin_ventas_abiertas_huerfanas(sesion, escenario):
    u = escenario["u"]
    venta_abierta(sesion, u)
    venta_abierta(sesion, u)
    abiertas = sesion.scalars(select(Venta).where(Venta.estado == "abierta")).all()
    assert len(abiertas) == 1
