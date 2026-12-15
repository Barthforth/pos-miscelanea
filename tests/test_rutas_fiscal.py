import re

from pos.compras import guardar_rfc_negocio
from pos.fiscal import AVISO
from pos.modelos import DepositoTerminal, NotaCredito, PagoCompra
from tests.cfdi_ejemplo import RFC_NEGOCIO
from tests.fiscal_ejemplo import factura_xml, nota_xml, pago_xml, uuid_n

URLS_DUENO = [
    "/fiscal",
    "/fiscal?anio=2026&mes=12",
    "/fiscal/2026/12/imprimir",
    "/fiscal/2026/12/resumen.csv",
    "/fiscal/2026/12/compras.csv",
    "/fiscal/isr",
    "/fiscal/depositos",
    "/compras/notas",
]


def test_solo_el_dueno(cliente, cajero, anonimo):
    for url in URLS_DUENO:
        assert cliente.get(url).status_code == 200, url
        assert cajero.get(url).status_code == 403, url
    assert anonimo.get("/fiscal", follow_redirects=False).status_code in (303, 401)
    assert cajero.post("/fiscal/2026/12/datos", data={}).status_code == 403
    assert cajero.post("/fiscal/isr", data={"anio": 2026}).status_code == 403


def test_pantalla_del_mes_y_exportables(cliente):
    r = cliente.get("/fiscal?anio=2026&mes=12")
    assert AVISO in r.text and "diciembre 2026" in r.text and "sin confirmar" in r.text
    assert "Fiscal" in r.text  # liga del menú
    assert AVISO in cliente.get("/fiscal/2026/12/imprimir").text
    csv = cliente.get("/fiscal/2026/12/resumen.csv")
    assert csv.headers["content-type"].startswith("text/csv")
    assert "fiscal_2026-12_resumen.csv" in csv.headers["content-disposition"]
    assert cliente.get("/fiscal?anio=2026&mes=13").status_code == 404
    assert cliente.get("/fiscal/1999/1/imprimir").status_code == 404


def test_datos_del_contador(cliente, app):
    r = cliente.post(
        "/fiscal/2026/12/datos", data={"iva_retenido": "12.50", "saldo_favor": "", "notas": "x"}
    )
    assert r.status_code == 200 and "Datos del mes guardados" in r.text
    assert "−$12.50" in r.text  # aparece restando en el cuadro
    r = cliente.post("/fiscal/2026/12/datos", data={"iva_retenido": "abc"})
    assert "error" in r.text


def test_tabla_isr(cliente):
    r = cliente.post(
        "/fiscal/isr", data={"anio": 2027, "texto": "30,000 1%\n60,000 1.2%", "confirmada": "1"}
    )
    assert r.status_code == 200 and "Tabla ISR 2027 guardada" in r.text and "confirmada" in r.text
    r = cliente.post("/fiscal/isr", data={"anio": 2027, "texto": "hola"})
    assert r.status_code == 422 and "Línea 1" in r.text


def test_depositos(cliente, app):
    r = cliente.post(
        "/fiscal/depositos", data={"fecha": "2026-12-03", "monto": "275.00", "comision": "7"}
    )
    assert r.status_code == 200 and "Depósito registrado" in r.text and "$275.00" in r.text
    with app.state.sesiones() as s:
        (d,) = s.query(DepositoTerminal).all()
        assert (d.monto_centavos, d.comision_centavos) == (27_500, 700)
    assert "Fecha inválida" in cliente.post("/fiscal/depositos", data={"monto": "1"}).text
    r = cliente.post(f"/fiscal/depositos/{d.id}/borrar")
    assert "Depósito borrado" in r.text
    assert cliente.post("/fiscal/depositos/999/borrar").status_code == 404


def _subir(cliente, xml: bytes):
    return cliente.post(
        "/compras/xml/subir",
        files={"archivo": ("x.xml", xml, "text/xml")},
        follow_redirects=False,
    )


def _preparar(app):
    with app.state.sesiones() as s:
        guardar_rfc_negocio(s, RFC_NEGOCIO)
        s.commit()


def _importar_factura(cliente, xml: bytes) -> int:
    r = _subir(cliente, xml)
    assert r.status_code == 200, r.text
    token = re.search(r'name="token" value="(\w+)"', r.text).group(1)
    r = cliente.post(
        "/compras/xml/confirmar",
        data={"token": token, "no_inv_0": "1", "producto_0": "", "factor_0": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    return int(r.headers["location"].rsplit("/", 1)[1])


def test_flujo_complemento_de_pago(cliente, app, ajustes):
    _preparar(app)
    compra_id = _importar_factura(cliente, factura_xml(uuid_n(1), 100_000, metodo="PPD"))
    assert "pago pendiente" in cliente.get(f"/compras/{compra_id}").text

    r = _subir(cliente, pago_xml(uuid_n(11), [(uuid_n(1), 116_000, 1, 100_000, 16_000)]))
    assert r.status_code == 303 and r.headers["location"].startswith("/compras/pago/")
    vista = r.headers["location"]
    r = cliente.get(vista)
    assert r.status_code == 200 and "Registrar pago" in r.text and "$160.00" in r.text

    r = cliente.post(vista, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/compras/{compra_id}"
    assert (ajustes.data_dir / "cfdi_recibidos" / "2026" / f"{uuid_n(11)}.xml").exists()
    r = cliente.get(f"/compras/{compra_id}")
    assert "pagada el 10/12/2026" in r.text and uuid_n(11) in r.text
    assert cliente.get(vista, follow_redirects=False).status_code == 303  # ya no hay vista previa

    # Anular desde el detalle de la compra.
    r = cliente.post(
        "/compras/pagos/anular", data={"uuid": uuid_n(11), "compra_id": compra_id, "motivo": "Mal"}
    )
    assert "Complemento anulado" in r.text
    with app.state.sesiones() as s:
        assert s.query(PagoCompra).filter_by(estado="vigente").count() == 0

    # Un complemento de una factura que no existe no avanza.
    r = _subir(cliente, pago_xml(uuid_n(12), [(uuid_n(7), 100, 1, 86, 14)]))
    r = cliente.get(r.headers["location"])
    assert "no está registrada" in r.text and "Registrar pago" not in r.text
    assert cliente.get("/compras/pago/no-valido").status_code == 400


def test_flujo_nota_de_credito(cliente, app):
    _preparar(app)
    _importar_factura(cliente, factura_xml(uuid_n(1), 100_000))
    r = _subir(cliente, nota_xml(uuid_n(5), 10_000, uuid_n(1)))
    assert r.headers["location"].startswith("/compras/nota/")
    vista = r.headers["location"]
    assert "Registrar nota de crédito" in cliente.get(vista).text
    r = cliente.post(vista)
    assert "registrada" in r.text and uuid_n(5) in r.text
    with app.state.sesiones() as s:
        (n,) = s.query(NotaCredito).all()
    r = cliente.post(f"/compras/notas/{n.id}/cancelar", data={"motivo": "Duplicada"})
    assert "cancelada" in r.text
    assert cliente.post("/compras/notas/999/cancelar", data={"motivo": "x"}).status_code == 404
