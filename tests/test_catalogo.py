import pytest
from pydantic import ValidationError
from sqlalchemy import select

from pos.catalogo import (
    ErrorCatalogo,
    ProductoEntrada,
    actualizar_producto,
    buscar_productos,
    contar_sin_confirmar,
    crear_producto,
    errores_legibles,
    por_codigo,
)
from pos.modelos import CambioProducto


def entrada(**cambios) -> ProductoEntrada:
    base = {
        "nombre": "Refresco cola 600 ml",
        "codigo_barras": "7500000000001",
        "unidad_venta": "pieza",
        "precio": "18.00",
        "costo": "12.50",
        "tasa_iva": "16",
        "categoria": "Refrescos",
    }
    base.update(cambios)
    return ProductoEntrada.model_validate(base)


def errores_de(**cambios) -> list[str]:
    with pytest.raises(ValidationError) as exc:
        entrada(**cambios)
    return errores_legibles(exc.value)


# --- Validación ---


def test_montos_en_centavos():
    e = entrada()
    assert e.precio == 1800
    assert e.costo == 1250


@pytest.mark.parametrize("tasa", ["", None, "   "])
def test_tasa_obligatoria_sin_default(tasa):
    assert any("Tasa de IVA" in m and "contador" in m for m in errores_de(tasa_iva=tasa))


def test_tasa_faltante_del_todo():
    with pytest.raises(ValidationError):
        ProductoEntrada.model_validate({"nombre": "x", "unidad_venta": "pieza", "precio": "1"})


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [("16", "16"), ("16%", "16"), ("0.16", "16"), (" 0 ", "0"), ("0%", "0"), ("0.00", "0")],
)
def test_tasa_formatos_aceptados(texto, esperado):
    assert entrada(tasa_iva=texto).tasa_iva == esperado


@pytest.mark.parametrize("texto", ["8", "exento", "Exenta", "dieciséis", "15.9"])
def test_tasa_formatos_rechazados(texto):
    assert any("Tasa de IVA" in m for m in errores_de(tasa_iva=texto))


def test_tasa_como_numero_se_rechaza():
    assert errores_de(tasa_iva=16)


def test_precio_float_se_rechaza_con_mensaje():
    assert any("texto en pesos" in m for m in errores_de(precio=18.5))


@pytest.mark.parametrize("precio", ["0", "-1", "", "abc", "1.234"])
def test_precio_invalido(precio):
    assert any(m.startswith("Precio:") for m in errores_de(precio=precio))


def test_clave_unidad_por_defecto_segun_unidad():
    assert entrada(unidad_venta="pieza").clave_unidad == "H87"
    assert entrada(unidad_venta="kg").clave_unidad == "KGM"
    assert entrada(unidad_venta="KG", clave_unidad="xbx").clave_unidad == "XBX"


def test_unidades_sinonimos():
    assert entrada(unidad_venta="Pza").unidad_venta == "pieza"
    assert entrada(unidad_venta="kilo").unidad_venta == "kg"
    assert errores_de(unidad_venta="litro")


def test_claves_sat_y_codigos():
    assert errores_de(clave_prod_serv="1234")
    assert errores_de(codigo_barras="ab")
    assert errores_de(codigo_barras="con espacio")
    assert entrada(clave_prod_serv="50202306").clave_prod_serv == "50202306"


def test_vacios_opcionales_son_none():
    e = entrada(codigo_barras="", costo="  ", categoria="", unidades_por_caja="")
    assert e.codigo_barras is None and e.costo is None and e.categoria is None
    assert e.unidades_por_caja is None


def test_tasa_confirmada_texto():
    assert entrada(tasa_confirmada="sí").tasa_confirmada is True
    assert entrada(tasa_confirmada="no").tasa_confirmada is False
    assert entrada().tasa_confirmada is False


# --- Persistencia ---


def test_crear_y_buscar(sesion):
    p = crear_producto(sesion, entrada())
    sesion.commit()
    assert p.id and p.categoria.nombre == "Refrescos"
    assert buscar_productos(sesion, "cola")[0].id == p.id
    assert buscar_productos(sesion, "7500000000001")[0].id == p.id
    assert por_codigo(sesion, "7500000000001").id == p.id


def test_categoria_se_reutiliza_sin_importar_mayusculas(sesion):
    a = crear_producto(sesion, entrada())
    b = crear_producto(sesion, entrada(codigo_barras="7500000000002", categoria="REFRESCOS"))
    assert a.categoria_id == b.categoria_id


def test_codigo_duplicado(sesion):
    crear_producto(sesion, entrada())
    with pytest.raises(ErrorCatalogo, match="ya pertenece"):
        crear_producto(sesion, entrada(nombre="Otro"))


def test_codigo_interno_insensible_a_mayusculas(sesion):
    p = crear_producto(sesion, entrada(codigo_barras=None, codigo_interno="PAN1"))
    assert por_codigo(sesion, "pan1").id == p.id


def test_inactivo_no_se_encuentra_por_codigo(sesion):
    crear_producto(sesion, entrada(activo="no"))
    assert por_codigo(sesion, "7500000000001") is None
    assert buscar_productos(sesion, "cola") == []
    assert len(buscar_productos(sesion, "cola", incluir_inactivos=True)) == 1


def test_actualizar_registra_bitacora(sesion):
    p = crear_producto(sesion, entrada())
    actualizar_producto(sesion, p, entrada(precio="19.50", tasa_confirmada="sí"))
    cambios = {c.campo: c for c in sesion.scalars(select(CambioProducto))}
    assert set(cambios) == {"precio_centavos", "tasa_confirmada"}
    assert cambios["precio_centavos"].valor_anterior == "1800"
    assert cambios["precio_centavos"].valor_nuevo == "1950"
    assert p.precio_centavos == 1950


def test_actualizar_sin_cambios_no_registra(sesion):
    p = crear_producto(sesion, entrada())
    actualizar_producto(sesion, p, entrada())
    assert sesion.scalars(select(CambioProducto)).all() == []


def test_actualizar_no_choca_consigo_mismo(sesion):
    p = crear_producto(sesion, entrada())
    actualizar_producto(sesion, p, entrada(nombre="Refresco cola 600 ml retornable"))
    assert p.nombre.endswith("retornable")


def test_contar_sin_confirmar(sesion):
    crear_producto(sesion, entrada())
    crear_producto(sesion, entrada(codigo_barras="7500000000002", tasa_confirmada="sí"))
    assert contar_sin_confirmar(sesion) == 1
    assert len(buscar_productos(sesion, solo_sin_confirmar=True)) == 1
