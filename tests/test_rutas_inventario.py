import re

from tests.cfdi_ejemplo import RFC_NEGOCIO, UUID, cfdi_xml

PRODUCTOS = [
    {
        "nombre": "Refresco",
        "codigo_barras": "7500000000001",
        "unidad_venta": "pieza",
        "precio": "18.00",
        "tasa_iva": "16",
        "unidades_por_caja": "24",
    },
    {
        "nombre": "Jitomate",
        "codigo_interno": "JIT",
        "unidad_venta": "kg",
        "precio": "32.00",
        "tasa_iva": "0",
    },
]


def cargar(cliente) -> list[int]:
    ids = []
    for p in PRODUCTOS:
        r = cliente.post("/api/productos", json=p)
        assert r.status_code == 201
        ids.append(r.json()["id"])
    return ids


def test_permisos(cajero, cliente):
    ref, _ = cargar(cliente)
    assert cajero.get("/inventario").status_code == 200
    assert cajero.get(f"/inventario/{ref}").status_code == 200
    assert cajero.get("/compras").status_code == 403
    assert cajero.post("/compras/nueva").status_code == 403
    assert (
        cajero.post(
            f"/inventario/{ref}/ajuste", data={"existencia": "5", "motivo": "x"}
        ).status_code
        == 403
    )
    assert cajero.post(f"/inventario/{ref}/minimo", data={"minimo": "5"}).status_code == 403
    # El cajero sí registra mermas (queda su nombre en el kárdex).
    r = cajero.post(
        f"/inventario/{ref}/merma", data={"cantidad": "1", "causa": "danado"}, follow_redirects=True
    )
    assert "Merma registrada" in r.text and "Cajera" in r.text
    assert "Compras" not in cajero.get("/caja").text


def test_ajuste_minimo_y_alerta_en_inicio(cliente):
    ref, _ = cargar(cliente)
    r = cliente.post(
        f"/inventario/{ref}/ajuste",
        data={"existencia": "5", "motivo": "Inventario inicial"},
        follow_redirects=True,
    )
    assert "Existencia ajustada" in r.text and "5 pz" in r.text
    cliente.post(f"/inventario/{ref}/minimo", data={"minimo": "6"})
    assert "en el mínimo o abajo" in cliente.get("/").text
    r = cliente.get("/inventario?filtro=acabarse")
    assert "Refresco" in r.text and "Jitomate" not in r.text


def test_venta_se_ve_en_kardex(cliente):
    ref, _ = cargar(cliente)
    cliente.post("/caja/agregar", data={"entrada": "2*7500000000001"})
    cliente.post("/caja/cobrar", data={"efectivo": "50"})
    r = cliente.get(f"/inventario/{ref}")
    assert "Venta" in r.text and "-2 pz" in r.text
    assert "negativa" in cliente.get("/inventario").text


def test_compra_manual_en_pantallas(cliente):
    cargar(cliente)
    r = cliente.post("/compras/nueva", follow_redirects=True)
    url = str(r.url)
    assert "Compra sin factura" in r.text
    cliente.post(
        f"{url}/linea",
        data={"producto": "7500000000001", "cantidad": "2", "empaque": "caja", "importe": "580"},
    )
    r = cliente.post(
        f"{url}/linea",
        data={"producto": "#999 nada", "cantidad": "1", "importe": "1"},
        follow_redirects=True,
    )
    assert "No se encontró" in r.text
    r = cliente.get(url)
    assert "48 pz" in r.text and "$12.08" in r.text
    r = cliente.post(
        f"{url}/registrar",
        data={"proveedor": "Central", "fecha": "2026-12-01", "forma_pago": "01"},
        follow_redirects=True,
    )
    assert "registrada" in r.text and "Total pagado: $580.00" in r.text
    assert "Central" in cliente.get("/compras").text


def test_importar_xml_en_pantallas(cliente, app):
    ref, jit = cargar(cliente)
    r = cliente.get("/compras/xml/subir", follow_redirects=True)
    assert "RFC del negocio" in r.text  # primero hay que capturarlo
    cliente.post("/compras/rfc", data={"rfc": RFC_NEGOCIO})

    r = cliente.post("/compras/xml/subir", files={"archivo": ("f.xml", cfdi_xml(), "text/xml")})
    assert r.status_code == 200 and "DISTRIBUIDORA DE PRUEBA" in r.text
    token = re.search(r'name="token" value="([0-9a-f]{32})"', r.text).group(1)

    # Sin elegir productos: se vuelve a mostrar con errores y no se guarda nada.
    r = cliente.post("/compras/xml/confirmar", data={"token": token})
    assert r.status_code == 422 and "Elige el producto" in r.text

    datos = {
        "token": token,
        "producto_0": f"#{ref} Refresco",
        "factor_0": "24",
        "producto_1": "JIT",
        "factor_1": "1",
        "no_inv_2": "1",
    }
    r = cliente.post("/compras/xml/confirmar", data=datos, follow_redirects=True)
    assert r.status_code == 200 and UUID in r.text and "registrada como compra" in r.text
    guardado = app.state.ajustes.data_dir / "cfdi_recibidos" / "2026" / f"{UUID}.xml"
    assert guardado.read_bytes() == cfdi_xml()
    assert not list((app.state.ajustes.data_dir / "tmp_xml").iterdir())
    assert "48 pz" in cliente.get(f"/inventario/{ref}").text

    # Subirla otra vez: se avisa que ya está registrada.
    r = cliente.post("/compras/xml/subir", files={"archivo": ("f.xml", cfdi_xml(), "text/xml")})
    assert "ya está registrada" in r.text


def test_xml_invalido_avisa(cliente):
    cliente.post("/compras/rfc", data={"rfc": RFC_NEGOCIO})
    r = cliente.post(
        "/compras/xml/subir",
        files={"archivo": ("f.xml", b"<x/>", "text/xml")},
        follow_redirects=True,
    )
    assert "No es un CFDI" in r.text


def test_token_invalido(cliente):
    assert cliente.post("/compras/xml/confirmar", data={"token": "../../x"}).status_code == 400
