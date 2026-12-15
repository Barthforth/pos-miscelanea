import re

from tests.conftest import PIN_CAJERO, PIN_DUENO

PRODUCTOS = [
    {
        "nombre": "Refresco",
        "codigo_barras": "7500000000001",
        "unidad_venta": "pieza",
        "precio": "18.00",
        "tasa_iva": "16",
        "boton_rapido": "no",
    },
    {
        "nombre": "Jitomate",
        "codigo_interno": "JIT",
        "unidad_venta": "kg",
        "precio": "32.00",
        "tasa_iva": "0",
        "boton_rapido": "sí",
    },
]


def cargar(cliente):
    for p in PRODUCTOS:
        assert cliente.post("/api/productos", json=p).status_code == 201


def test_venta_completa_en_pantallas(cliente):
    cargar(cliente)
    cliente.post("/caja/agregar", data={"entrada": "2*7500000000001"})
    cliente.post("/caja/agregar", data={"entrada": "JIT", "cantidad": "750g"})
    r = cliente.get("/caja")
    assert "Refresco" in r.text and "Jitomate" in r.text
    assert "$60.00" in r.text  # 36 + 24
    assert "Jitomate" in r.text and "Botones rápidos" in r.text

    r = cliente.get("/caja/cobrar")
    assert r.status_code == 200 and "$60.00" in r.text
    r = cliente.post("/caja/cobrar", data={"efectivo": "100"}, follow_redirects=True)
    assert r.status_code == 200
    assert "Cambio" in r.text and "$40.00" in r.text
    assert "Siguiente cliente" in r.text

    r = cliente.get("/ventas")
    assert "$60.00" in r.text


def test_error_de_escaneo_se_muestra(cliente):
    r = cliente.post("/caja/agregar", data={"entrada": "999"}, follow_redirects=True)
    assert "No se encontró" in r.text


def test_cobro_insuficiente_muestra_error(cliente):
    cargar(cliente)
    cliente.post("/caja/agregar", data={"entrada": "7500000000001"})
    r = cliente.post("/caja/cobrar", data={"efectivo": "10"})
    assert r.status_code == 422 and "Falta $8.00" in r.text
    r = cliente.post("/caja/cobrar", data={"efectivo": "10,00"})
    assert r.status_code == 422 and "punto decimal" in r.text


def test_cobrar_ticket_vacio_regresa_a_caja(cliente):
    r = cliente.get("/caja/cobrar", follow_redirects=True)
    assert "vacío" in r.text


def test_cancelacion_con_pin_del_dueno(cliente, cajero):
    cargar(cliente)
    cajero.post("/caja/agregar", data={"entrada": "7500000000001"})
    r = cajero.post("/caja/cobrar", data={"tarjeta": "18"}, follow_redirects=False)
    venta = re.search(r"/ventas/(\d+)", r.headers["location"]).group(1)

    r = cajero.post(
        f"/ventas/{venta}/cancelar",
        data={"pin_dueno": PIN_CAJERO, "motivo": "x x"},
        follow_redirects=True,
    )
    assert "PIN de dueño incorrecto" in r.text
    r = cajero.post(
        f"/ventas/{venta}/cancelar",
        data={"pin_dueno": PIN_DUENO, "motivo": "Error de cobro"},
        follow_redirects=True,
    )
    assert "cancelada" in r.text.lower() and "autorizó Dueño" in r.text
    assert "Error de cobro" in r.text


def test_renglon_de_otro_usuario_no_se_toca(cliente, cajero):
    cargar(cliente)
    cliente.post("/caja/agregar", data={"entrada": "7500000000001"})
    linea = re.search(r"/caja/linea/(\d+)/quitar", cliente.get("/caja").text).group(1)
    r = cajero.post(f"/caja/linea/{linea}/quitar", follow_redirects=True)
    assert "no encontrado" in r.text
    assert "Refresco" in cliente.get("/caja").text


def test_espera_y_retomar_en_pantallas(cliente):
    cargar(cliente)
    cliente.post("/caja/agregar", data={"entrada": "7500000000001"})
    r = cliente.post("/caja/espera", data={"etiqueta": "Don Pepe"}, follow_redirects=True)
    assert "Don Pepe" in r.text and "Ticket vacío" in r.text
    venta = re.search(r"/caja/recuperar/(\d+)", r.text).group(1)
    r = cliente.post(f"/caja/recuperar/{venta}", follow_redirects=True)
    assert "Refresco" in r.text


def test_varias_coincidencias_ofrece_elegir(cliente):
    cargar(cliente)
    cliente.post(
        "/api/productos",
        json={
            "nombre": "Refresco naranja",
            "codigo_barras": "7500000000005",
            "unidad_venta": "pieza",
            "precio": "17",
            "tasa_iva": "16",
        },
    )
    r = cliente.post("/caja/agregar", data={"entrada": "refresco"}, follow_redirects=True)
    assert "Elige el producto" in r.text and "Refresco naranja" in r.text
