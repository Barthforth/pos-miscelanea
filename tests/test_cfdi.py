from datetime import date

import pytest

from pos.cfdi import ErrorCfdi, leer_cfdi
from tests.cfdi_ejemplo import RFC_NEGOCIO, RFC_PROVEEDOR, UUID, cfdi_xml


def test_lee_encabezado_y_totales():
    c = leer_cfdi(cfdi_xml())
    assert (c.version, c.uuid, c.fecha) == ("4.0", UUID, date(2026, 12, 1))
    assert (c.emisor_rfc, c.receptor_rfc) == (RFC_PROVEEDOR, RFC_NEGOCIO)
    assert (c.serie, c.folio, c.forma_pago, c.metodo_pago) == ("A", "1501", "03", "PUE")
    assert (c.subtotal, c.total) == (96250, 112146)
    assert (c.base16, c.iva16, c.base0, c.ieps) == (69738, 11158, 31250, 4738)
    # Cuadra: subtotal + IEPS + IVA = total
    assert c.subtotal + c.ieps + c.iva16 == c.total


def test_lee_conceptos():
    ref, jit, flete = leer_cfdi(cfdi_xml()).conceptos
    assert (ref.no_identificacion, ref.clave_unidad, ref.cantidad_texto) == (
        "REF600-24",
        "XBX",
        "2",
    )
    assert (ref.importe, ref.ieps, ref.iva, ref.tasa_iva) == (60000, 4738, 10358, "16")
    assert ref.neto == 64738  # el IEPS es costo; el IVA no
    assert (jit.tasa_iva, jit.iva, jit.neto) == ("0", 0, 31250)
    assert flete.no_identificacion is None and flete.tasa_iva == "16"


@pytest.mark.parametrize(
    ("xml", "mensaje"),
    [
        (cfdi_xml(tipo="E"), "egreso"),
        (cfdi_xml(tipo="P"), "pago"),
        (cfdi_xml(moneda="USD"), "Moneda"),
        (cfdi_xml(timbrado=False), "timbrado"),
        (b"<hola/>", "No es un CFDI"),
        (b"esto no es xml", "No es un XML"),
        (
            b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>',
            "DOCTYPE",
        ),
    ],
)
def test_rechazos(xml, mensaje):
    with pytest.raises(ErrorCfdi, match=mensaje):
        leer_cfdi(xml)


def test_entidad_externa_rechazada():
    xml = (
        b'<?xml version="1.0"?><!DOCTYPE c [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
        b'<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4">&x;</cfdi:Comprobante>'
    )
    with pytest.raises(ErrorCfdi):
        leer_cfdi(xml)


def test_cfdi_33():
    xml = cfdi_xml().replace(b"http://www.sat.gob.mx/cfd/4", b"http://www.sat.gob.mx/cfd/3")
    assert leer_cfdi(xml).version == "3.3"
