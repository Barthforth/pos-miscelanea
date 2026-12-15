from datetime import date

import pytest
from sqlalchemy import select

from pos.catalogo import ProductoEntrada, crear_producto
from pos.cfdi import leer_cfdi
from pos.compras import (
    ErrorCompra,
    agregar_linea_manual,
    borrador_de,
    cancelar_compra,
    guardar_rfc_negocio,
    importar,
    proponer,
    registrar_manual,
)
from pos.modelos import CambioProducto, EquivalenciaProveedor, MovimientoInventario
from pos.usuarios import crear_usuario
from tests.cfdi_ejemplo import RFC_NEGOCIO, cfdi_xml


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


# --- Manual ---


def test_compra_manual_por_caja_y_por_kilo(sesion, esc):
    ref, jit, d = esc["ref"], esc["jit"], esc["d"]
    c = borrador_de(sesion, d)
    agregar_linea_manual(sesion, c, ref, "2", "caja", "580.00")
    agregar_linea_manual(sesion, c, jit, "12.5", "suelto", "300")
    registrar_manual(sesion, c, d, "Central de abastos", date(2026, 12, 2), "01", None)
    assert c.estado == "registrada" and not c.con_cfdi and c.total_centavos == 88000
    assert ref.existencia_milesimas == 48000 and jit.existencia_milesimas == 12500
    assert ref.costo_centavos == 1208  # 580 / 48 = 12.083
    assert jit.costo_centavos == 2400  # 300 / 12.5 kg
    bitacora = sesion.scalars(
        select(CambioProducto).where(CambioProducto.producto_id == ref.id)
    ).all()
    assert [(b.campo, b.valor_anterior, b.valor_nuevo, b.origen) for b in bitacora] == [
        ("costo_centavos", "1200", "1208", "compra")
    ]
    assert c.proveedor.nombre == "Central de abastos"


def test_compra_manual_errores(sesion, esc):
    d = esc["d"]
    c = borrador_de(sesion, d)
    assert borrador_de(sesion, d).id == c.id  # un solo borrador por usuario
    with pytest.raises(ErrorCompra, match="unidades por caja"):
        agregar_linea_manual(sesion, c, esc["jit"], "1", "caja", "10")
    with pytest.raises(ErrorCompra, match="pagaste"):
        agregar_linea_manual(sesion, c, esc["ref"], "1", "suelto", "0")
    with pytest.raises(ErrorCompra, match="Importe"):
        agregar_linea_manual(sesion, c, esc["ref"], "1", "suelto", "12,50")
    with pytest.raises(ErrorCompra, match="renglones"):
        registrar_manual(sesion, c, d, None, date(2026, 12, 2), "01", None)
    agregar_linea_manual(sesion, c, esc["ref"], "1", "suelto", "12")
    with pytest.raises(ErrorCompra, match="Solo el dueño"):
        registrar_manual(sesion, c, esc["c"], None, date(2026, 12, 2), "01", None)
    with pytest.raises(ErrorCompra, match="forma de pago"):
        registrar_manual(sesion, c, d, None, date(2026, 12, 2), "99", None)


def test_cancelar_compra_retira_inventario(sesion, esc):
    ref, d = esc["ref"], esc["d"]
    c = borrador_de(sesion, d)
    agregar_linea_manual(sesion, c, ref, "1", "caja", "290")
    registrar_manual(sesion, c, d, None, date(2026, 12, 2), "01", None)
    assert ref.existencia_milesimas == 24000
    with pytest.raises(ErrorCompra, match="motivo"):
        cancelar_compra(sesion, c, d, "")
    cancelar_compra(sesion, c, d, "Me equivoqué de producto")
    assert ref.existencia_milesimas == 0 and c.estado == "cancelada"
    assert ref.costo_centavos == 1208  # el costo no se revierte
    with pytest.raises(ErrorCompra):
        cancelar_compra(sesion, c, d, "otra vez")


# --- XML ---


def test_importar_xml_requiere_rfc_del_negocio(sesion, esc):
    with pytest.raises(ErrorCompra, match="RFC del negocio"):
        proponer(sesion, leer_cfdi(cfdi_xml()))
    with pytest.raises(ErrorCompra, match="RFC inválido"):
        guardar_rfc_negocio(sesion, "ABC")


def test_xml_a_nombre_de_otro_se_rechaza(sesion, esc):
    guardar_rfc_negocio(sesion, RFC_NEGOCIO)
    prop = proponer(sesion, leer_cfdi(cfdi_xml(receptor="OTRO800101AB1")))
    assert not prop.lista and "no del negocio" in prop.errores[0]


def _decisiones(ref_id: int, jit_id: int) -> dict:
    return {
        0: {"producto": f"#{ref_id} Refresco", "factor": "24"},
        1: {"producto": "JIT", "factor": "1"},
        2: {"no_inventariable": True},
    }


def test_importar_xml_completo(sesion, esc):
    ref, jit, d = esc["ref"], esc["jit"], esc["d"]
    guardar_rfc_negocio(sesion, RFC_NEGOCIO.lower())
    cfdi = leer_cfdi(cfdi_xml())

    sugerida = proponer(sesion, cfdi)
    assert not sugerida.lista  # sin equivalencias ni códigos que coincidan: hay que elegir

    prop = proponer(sesion, cfdi, _decisiones(ref.id, jit.id))
    assert prop.lista
    f_ref, f_jit, f_flete = prop.filas
    assert (f_ref.cantidad_milesimas, f_ref.costo) == (48000, 1349)  # (600 + IEPS 47.38) / 48
    assert (f_jit.cantidad_milesimas, f_jit.costo) == (12500, 2500)
    assert f_flete.no_inventariable

    c = importar(sesion, prop, d, "cfdi_recibidos/2026/x.xml")
    assert c.con_cfdi and c.uuid == cfdi.uuid and c.fecha_pago == date(2026, 12, 1)
    assert (c.base16_centavos, c.iva16_centavos, c.base0_centavos) == (69738, 11158, 31250)
    assert ref.existencia_milesimas == 48000 and ref.costo_centavos == 1349
    assert jit.existencia_milesimas == 12500 and jit.costo_centavos == 2500
    assert c.lineas[2].producto_id is None and c.lineas[2].importe_centavos == 5000
    movs = sesion.scalars(
        select(MovimientoInventario).where(MovimientoInventario.compra_id == c.id)
    ).all()
    assert len(movs) == 2

    # Se recuerdan las equivalencias (incluido «no es inventario»).
    eqs = {e.clave: e for e in sesion.scalars(select(EquivalenciaProveedor))}
    assert eqs["REF600-24"].producto_id == ref.id and eqs["REF600-24"].factor_milesimas == 24000
    assert eqs["desc:flete"].producto_id is None

    # La misma factura no entra dos veces.
    dup = proponer(sesion, cfdi)
    assert not dup.lista and "ya está registrada" in dup.errores[0]

    # Otra factura del mismo proveedor: todo sugerido de memoria.
    otra = proponer(sesion, leer_cfdi(cfdi_xml(uuid="1A2B3C4D-0000-4000-8000-00000000A002")))
    assert otra.lista
    assert [f.origen for f in otra.filas] == ["recordado"] * 3
    assert otra.filas[0].factor_texto == "24"


def test_cancelar_compra_xml_permite_reimportar(sesion, esc):
    guardar_rfc_negocio(sesion, RFC_NEGOCIO)
    cfdi = leer_cfdi(cfdi_xml())
    c = importar(
        sesion, proponer(sesion, cfdi, _decisiones(esc["ref"].id, esc["jit"].id)), esc["d"], None
    )
    cancelar_compra(sesion, c, esc["d"], "Factor equivocado")
    assert esc["ref"].existencia_milesimas == 0
    c2 = importar(sesion, proponer(sesion, cfdi), esc["d"], None)
    assert c2.id != c.id and esc["ref"].existencia_milesimas == 48000


def test_factor_que_no_da_piezas_enteras(sesion, esc):
    guardar_rfc_negocio(sesion, RFC_NEGOCIO)
    dec = _decisiones(esc["ref"].id, esc["jit"].id)
    dec[0]["factor"] = "0.3"  # 2 × 0.3 = 0.6 piezas
    prop = proponer(sesion, leer_cfdi(cfdi_xml()), dec)
    assert not prop.lista and "piezas enteras" in prop.filas[0].errores[0]


def test_ppd_queda_sin_fecha_de_pago_y_aviso_de_tasa(sesion, esc):
    guardar_rfc_negocio(sesion, RFC_NEGOCIO)
    dec = _decisiones(esc["ref"].id, esc["jit"].id)
    dec[1] = {"producto": f"#{esc['ref'].id}", "factor": "1"}  # jitomate (0%) -> refresco (16%)
    dec[1]["factor"] = "2"
    prop = proponer(sesion, leer_cfdi(cfdi_xml(metodo="PPD")), dec)
    assert prop.filas[1].avisos and "contador" in prop.filas[1].avisos[0]
    c = importar(sesion, prop, esc["d"], None)
    assert c.metodo_pago == "PPD" and c.fecha_pago is None


def test_sugerencia_por_codigo_de_barras(sesion, esc):
    guardar_rfc_negocio(sesion, RFC_NEGOCIO)
    xml = cfdi_xml().replace(b'NoIdentificacion="REF600-24"', b'NoIdentificacion="7500000000001"')
    prop = proponer(sesion, leer_cfdi(xml))
    f = prop.filas[0]
    assert f.producto.id == esc["ref"].id and f.origen == "código"
    assert f.factor_texto == "24"  # unidad XBX (caja) y el producto dice 24 por caja


def test_solo_el_dueno_importa(sesion, esc):
    guardar_rfc_negocio(sesion, RFC_NEGOCIO)
    prop = proponer(sesion, leer_cfdi(cfdi_xml()), _decisiones(esc["ref"].id, esc["jit"].id))
    with pytest.raises(ErrorCompra, match="Solo el dueño"):
        importar(sesion, prop, esc["c"], None)
