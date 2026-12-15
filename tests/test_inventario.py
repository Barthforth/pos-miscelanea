import pytest
from sqlalchemy import select

from pos.catalogo import ProductoEntrada, crear_producto
from pos.inventario import (
    ErrorInventario,
    ajustar_existencia,
    contar_por_acabarse,
    costo_unitario,
    fijar_minimo,
    kardex,
    parse_cantidad_inventario,
    parse_factor,
    registrar_merma,
    resumen,
    texto_cantidad,
    valor_existencia,
)
from pos.modelos import MovimientoInventario
from pos.usuarios import crear_usuario
from pos.ventas import agregar_producto, cancelar_venta, cobrar, venta_abierta

# --- Funciones puras ---


@pytest.mark.parametrize(
    ("texto", "unidad", "esperado"),
    [
        ("24", "pieza", 24000),
        ("0", "pieza", 0),
        ("12.5", "kg", 12500),
        ("12.5kg", "kg", 12500),
        ("750g", "kg", 750),
        ("0.001", "kg", 1),
    ],
)
def test_parse_cantidad_inventario(texto, unidad, esperado):
    assert parse_cantidad_inventario(texto, unidad, permitir_cero=True) == esperado


@pytest.mark.parametrize(
    ("texto", "unidad"),
    [
        ("", "pieza"),
        ("1.5", "pieza"),
        ("-3", "pieza"),
        ("0", "pieza"),
        ("12,5", "kg"),
        ("1.2345", "kg"),
        ("abc", "kg"),
        ("100000", "pieza"),
    ],
)
def test_parse_cantidad_inventario_invalida(texto, unidad):
    with pytest.raises(ErrorInventario):
        parse_cantidad_inventario(texto, unidad)


def test_factor_y_textos():
    assert parse_factor("24") == 24000
    assert parse_factor("0.5") == 500
    with pytest.raises(ErrorInventario):
        parse_factor("0")
    with pytest.raises(ErrorInventario):
        parse_factor("2,4")
    assert texto_cantidad(24000, "pieza") == "24"
    assert texto_cantidad(12500, "kg") == "12.500"
    assert texto_cantidad(-3000, "pieza") == "-3"


def test_costos():
    assert costo_unitario(64738, 48000) == 1349  # 647.38 / 48 = 13.487
    assert costo_unitario(31250, 12500) == 2500  # por kg
    assert valor_existencia(24000, 1349) == 32376
    assert valor_existencia(-5000, 1349) == 0
    assert valor_existencia(10000, None) == 0


# --- Con base de datos ---


@pytest.fixture
def esc(sesion):
    d = crear_usuario(sesion, "Dueño", "dueno", "1111")
    c = crear_usuario(sesion, "Ana", "cajero", "2222")
    ref = crear_producto(
        sesion,
        ProductoEntrada.model_validate(
            {
                "nombre": "Refresco",
                "codigo_barras": "7500000000001",
                "unidad_venta": "pieza",
                "precio": "18.00",
                "costo": "12.00",
                "tasa_iva": "16",
                "unidades_por_caja": "24",
            }
        ),
    )
    jit = crear_producto(
        sesion,
        ProductoEntrada.model_validate(
            {
                "nombre": "Jitomate",
                "codigo_interno": "JIT",
                "unidad_venta": "kg",
                "precio": "32.00",
                "tasa_iva": "0",
            }
        ),
    )
    return {"d": d, "c": c, "ref": ref, "jit": jit}


def test_venta_descuenta_y_cancelacion_regresa(sesion, esc):
    ref, jit = esc["ref"], esc["jit"]
    ajustar_existencia(sesion, ref, "10", "Inventario inicial", esc["d"])
    v = venta_abierta(sesion, esc["c"])
    agregar_producto(sesion, v, ref, "3")
    agregar_producto(sesion, v, jit, "0.750")
    cobrar(sesion, v, efectivo_recibido=10000)
    assert ref.existencia_milesimas == 7000
    assert jit.existencia_milesimas == -750  # sin entrada previa: queda negativa, no bloquea
    cancelar_venta(sesion, v, esc["d"], "Error de cobro")
    assert (ref.existencia_milesimas, jit.existencia_milesimas) == (10000, 0)
    tipos = [m.tipo for m in reversed(kardex(sesion, ref))]
    assert tipos == ["ajuste", "venta", "cancelacion_venta"]
    assert [m.existencia_resultante_milesimas for m in reversed(kardex(sesion, ref))] == [
        10000,
        7000,
        10000,
    ]


def test_cancelar_venta_sin_movimientos_no_inventa_existencia(sesion, esc):
    """Ventas cobradas antes de la fase 5 no descontaron; al cancelarlas no se suma nada."""
    v = venta_abierta(sesion, esc["c"])
    agregar_producto(sesion, v, esc["ref"], "2")
    cobrar(sesion, v, tarjeta=3600)
    for m in sesion.scalars(select(MovimientoInventario)).all():
        sesion.delete(m)
    esc["ref"].existencia_milesimas = 0
    sesion.flush()
    cancelar_venta(sesion, v, esc["d"], "prueba")
    assert esc["ref"].existencia_milesimas == 0


def test_merma(sesion, esc):
    ref = esc["ref"]
    ajustar_existencia(sesion, ref, "10", "Inventario inicial", esc["d"])
    m = registrar_merma(sesion, ref, "2", "danado", "Se cayeron", esc["c"])
    assert ref.existencia_milesimas == 8000
    assert (m.cantidad_milesimas, m.causa, m.costo_unitario_centavos) == (-2000, "danado", 1200)
    with pytest.raises(ErrorInventario, match="causa"):
        registrar_merma(sesion, ref, "1", "", None, esc["c"])
    with pytest.raises(ErrorInventario):
        registrar_merma(sesion, ref, "0", "otro", None, esc["c"])


def test_ajuste(sesion, esc):
    ref = esc["ref"]
    m = ajustar_existencia(sesion, ref, "24", "Inventario inicial", esc["d"])
    assert m.cantidad_milesimas == 24000
    m = ajustar_existencia(sesion, ref, "20", "Conteo", esc["d"])
    assert m.cantidad_milesimas == -4000 and ref.existencia_milesimas == 20000
    with pytest.raises(ErrorInventario, match="nada que ajustar"):
        ajustar_existencia(sesion, ref, "20", "Conteo", esc["d"])
    with pytest.raises(ErrorInventario, match="motivo"):
        ajustar_existencia(sesion, ref, "5", "", esc["d"])
    with pytest.raises(ErrorInventario, match="Solo el dueño"):
        ajustar_existencia(sesion, ref, "5", "Conteo", esc["c"])
    ajustar_existencia(sesion, ref, "0", "Se acabó", esc["d"])
    assert ref.existencia_milesimas == 0


def test_minimos(sesion, esc):
    ref, jit = esc["ref"], esc["jit"]
    fijar_minimo(sesion, ref, "6")
    fijar_minimo(sesion, jit, "2.5")
    assert ref.por_acabarse  # 0 <= 6
    ajustar_existencia(sesion, ref, "7", "Inicial", esc["d"])
    ajustar_existencia(sesion, jit, "10", "Inicial", esc["d"])
    assert not ref.por_acabarse and contar_por_acabarse(sesion) == 0
    registrar_merma(sesion, ref, "1", "caducado", None, esc["d"])
    assert ref.por_acabarse and contar_por_acabarse(sesion) == 1
    fijar_minimo(sesion, ref, "")
    assert ref.minimo_milesimas is None and not ref.por_acabarse


def test_resumen(sesion, esc):
    ajustar_existencia(sesion, esc["ref"], "10", "Inicial", esc["d"])
    r = resumen(sesion)
    assert r.productos == 2 and r.valor_centavos == 12000 and r.sin_costo == 1
