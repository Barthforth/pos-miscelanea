import pytest
from sqlalchemy import func, select

from pos.catalogo import ErrorCatalogo, importar_csv, plantilla_csv
from pos.modelos import CambioProducto, Producto

ENCABEZADO = "nombre,codigo_barras,codigo_interno,unidad_venta,precio,costo,tasa_iva,categoria\n"


def contar(sesion) -> int:
    return sesion.scalar(select(func.count()).select_from(Producto))


def test_vista_previa_no_escribe(sesion):
    csv = ENCABEZADO + "Cola 600,7500000000001,,pieza,18.00,12.50,16,Refrescos\n"
    r = importar_csv(sesion, csv, aplicar=False)
    assert (r.creados, r.actualizados, r.con_error) == (1, 0, 0)
    assert not r.aplicado
    assert contar(sesion) == 0


def test_aplicar_crea(sesion):
    csv = (
        ENCABEZADO
        + "Cola 600,7500000000001,,pieza,18.00,12.50,16,Refrescos\n"
        + "Jitomate,,JIT,kg,32,,0,Frutas y verduras\n"
    )
    r = importar_csv(sesion, csv, aplicar=True)
    sesion.commit()
    assert r.aplicado and r.creados == 2
    jit = sesion.scalar(select(Producto).where(Producto.codigo_interno == "JIT"))
    assert jit.unidad_venta == "kg" and jit.clave_unidad == "KGM" and jit.tasa_iva == "0"
    assert jit.tasa_confirmada is False


def test_todo_o_nada(sesion):
    csv = (
        ENCABEZADO
        + "Cola 600,7500000000001,,pieza,18.00,12.50,16,Refrescos\n"
        + "Sin tasa,7500000000002,,pieza,10,,,Varios\n"
    )
    r = importar_csv(sesion, csv, aplicar=True)
    assert not r.aplicado
    assert r.con_error == 1
    fila = r.filas[1]
    assert fila.numero == 3
    assert any("Tasa de IVA" in e for e in fila.errores)
    assert contar(sesion) == 0


def test_actualiza_por_codigo_y_solo_columnas_presentes(sesion):
    importar_csv(
        sesion, ENCABEZADO + "Cola 600,7500000000001,,pieza,18,12.50,16,Refrescos\n", aplicar=True
    )
    sesion.commit()
    # Archivo de precios: sin columna costo ni categoría.
    csv = "codigo_barras,nombre,unidad_venta,precio,tasa_iva\n7500000000001,Cola 600,pieza,19,16\n"
    r = importar_csv(sesion, csv, aplicar=True)
    sesion.commit()
    assert r.actualizados == 1
    p = sesion.scalar(select(Producto))
    assert p.precio_centavos == 1900
    assert p.costo_centavos == 1250  # no se tocó
    assert p.categoria.nombre == "Refrescos"  # no se tocó
    cambio = sesion.scalar(select(CambioProducto))
    assert (cambio.campo, cambio.origen) == ("precio_centavos", "csv")


def test_empata_por_nombre_si_no_hay_codigos(sesion):
    importar_csv(sesion, ENCABEZADO + "Bolillo,,,pieza,2.50,,0,Pan\n", aplicar=True)
    r = importar_csv(sesion, ENCABEZADO + "bolillo,,,pieza,3.00,,0,Pan\n", aplicar=True)
    assert r.actualizados == 1 and contar(sesion) == 1


def test_duplicados_dentro_del_archivo(sesion):
    csv = (
        ENCABEZADO
        + "Cola 600,7500000000001,,pieza,18,,16,\n"
        + "Cola 600 bis,7500000000001,,pieza,18,,16,\n"
    )
    r = importar_csv(sesion, csv)
    assert r.con_error == 1
    assert "línea 2" in r.filas[1].errores[0]


def test_codigo_interno_existente_sin_barras_recibe_codigo(sesion):
    importar_csv(sesion, ENCABEZADO + "Bolillo,,PAN1,pieza,2.50,,0,Pan\n", aplicar=True)
    r = importar_csv(sesion, ENCABEZADO + "Bolillo,7500000000009,PAN1,pieza,2.50,,0,Pan\n")
    assert r.actualizados == 1 and r.con_error == 0


def test_no_reemplaza_codigo_de_barras_por_codigo_interno(sesion):
    importar_csv(
        sesion, ENCABEZADO + "Bolillo,7500000000008,PAN1,pieza,2.50,,0,Pan\n", aplicar=True
    )
    r = importar_csv(sesion, ENCABEZADO + "Concha,7500000000009,PAN1,pieza,8,,0,Pan\n")
    assert r.con_error == 1
    assert "no se reemplaza" in r.filas[0].errores[0]


def test_codigo_interno_de_otro_producto(sesion):
    csv = (
        ENCABEZADO + "Bolillo,,PAN1,pieza,2.50,,0,Pan\n" + "Concha,7500000000009,,pieza,8,,0,Pan\n"
    )
    importar_csv(sesion, csv, aplicar=True)
    # La concha (empata por código de barras) intenta quedarse con PAN1, que es del bolillo.
    r = importar_csv(sesion, ENCABEZADO + "Concha,7500000000009,PAN1,pieza,8,,0,Pan\n")
    assert r.con_error == 1
    assert "ya pertenece" in r.filas[0].errores[0]


def test_punto_y_coma_y_excel_cp1252(sesion):
    texto = "nombre;unidad_venta;precio;tasa_iva;categoria\nPiña;kg;28,00;0;Frutas\n"
    # Ojo: "28,00" con coma decimal NO es válido (se pide punto); debe reportarse, no adivinarse.
    r = importar_csv(sesion, texto.encode("cp1252"))
    assert r.filas[0].nombre == "Piña"
    assert r.con_error == 1
    texto_ok = "nombre;unidad_venta;precio;tasa_iva;categoria\nPiña;kg;28.00;0;Frutas\n"
    r = importar_csv(sesion, texto_ok.encode("cp1252"), aplicar=True)
    assert r.aplicado


def test_utf8_con_bom(sesion):
    contenido = ("﻿" + ENCABEZADO + "Café soluble,7500000000003,,pieza,45,,0,\n").encode()
    r = importar_csv(sesion, contenido, aplicar=True)
    assert r.aplicado and sesion.scalar(select(Producto.nombre)) == "Café soluble"


def test_faltan_columnas_obligatorias(sesion):
    with pytest.raises(ErrorCatalogo, match="tasa_iva"):
        importar_csv(sesion, "nombre,unidad_venta,precio\nX,pieza,1\n")


def test_archivo_vacio(sesion):
    with pytest.raises(ErrorCatalogo):
        importar_csv(sesion, "")


def test_columnas_desconocidas_se_ignoran(sesion):
    r = importar_csv(sesion, "nombre,unidad_venta,precio,tasa_iva,marca\nX,pieza,1,16,Acme\n")
    assert r.ignoradas == ["marca"] and r.con_error == 0


def test_lineas_vacias_se_saltan(sesion):
    r = importar_csv(sesion, ENCABEZADO + "\n,,,,,,,\nX,,,pieza,1,,16,\n")
    assert len(r.filas) == 1 and r.filas[0].numero == 4


def test_plantilla_es_importable(sesion):
    r = importar_csv(sesion, plantilla_csv(), aplicar=True)
    assert r.aplicado and r.creados == 2
