import re

from tests.test_rutas_caja import cargar


def test_flujo_de_turno_del_cajero_es_a_ciegas(cajero, cliente):
    cargar(cliente)
    r = cajero.get("/caja")
    assert "No hay turno abierto" in r.text
    r = cajero.post("/turno/abrir", data={"fondo": "500"}, follow_redirects=True)
    assert "Turno abierto" in r.text and "No hay turno abierto" not in r.text

    cajero.post("/caja/agregar", data={"entrada": "2*7500000000001"})
    cajero.post("/caja/cobrar", data={"efectivo": "50"})
    r = cajero.post(
        "/turno/movimiento",
        data={"tipo": "retiro", "monto": "100", "motivo": "Pago al del pan"},
        follow_redirects=True,
    )
    assert "Retiro de efectivo registrado" in r.text and "Pago al del pan" in r.text

    r = cajero.get("/turno")
    assert "Efectivo esperado" not in r.text and "Esperado:" not in r.text  # corte a ciegas
    r = cliente.get("/turno")
    assert "Efectivo esperado" in r.text and "$436.00" in r.text  # 500 + 36 − 100

    r = cajero.post(
        "/turno/cerrar", data={"efectivo": "430", "terminal": ""}, follow_redirects=True
    )
    assert r.status_code == 200
    assert "Faltan $6.00" in r.text and "Turno cerrado" in r.text
    assert "Tickets del turno" not in r.text  # el detalle de tickets es para el dueño

    r = cliente.get("/turnos")
    assert "-$6.00" in r.text
    r = cliente.get("/turnos/1")
    assert "Tickets del turno" in r.text and "Faltan $6.00" in r.text


def test_errores_del_turno_se_muestran(cajero):
    r = cajero.post(
        "/turno/movimiento",
        data={"tipo": "retiro", "monto": "10", "motivo": "x"},
        follow_redirects=True,
    )
    assert "No hay turno abierto" in r.text
    cajero.post("/turno/abrir", data={"fondo": "100"})
    r = cajero.post("/turno/abrir", data={"fondo": "100"}, follow_redirects=True)
    assert "Ya hay un turno" in r.text
    r = cajero.post("/turno/cerrar", data={"efectivo": "10,5"}, follow_redirects=True)
    assert "punto decimal" in r.text
    r = cajero.post("/turno/cerrar", data={"efectivo": ""}, follow_redirects=True)
    assert "Captura el monto" in r.text


def test_permisos_de_cortes_y_reportes(cajero, cliente):
    cliente.post("/turno/abrir", data={"fondo": "0"})
    cliente.post("/turno/cerrar", data={"efectivo": "0"})
    assert cajero.get("/turnos").status_code == 403
    assert cajero.get("/turnos/1").status_code == 403  # no lo cerró él
    for url in [
        "/reportes/ventas",
        "/reportes/productos",
        "/reportes/productos.csv",
        "/reportes/sin-movimiento",
        "/reportes/mermas",
    ]:
        assert cajero.get(url).status_code == 403, url
    assert cliente.get("/turnos/99").status_code == 404


def test_reportes_del_dueno(cliente):
    cargar(cliente)
    cliente.post("/caja/agregar", data={"entrada": "3*7500000000001"})
    cliente.post("/caja/cobrar", data={"efectivo": "100"})
    r = cliente.get("/reportes", follow_redirects=True)
    assert r.status_code == 200 and "$54.00" in r.text and "Ticket promedio" in r.text
    assert re.search(r"(lun|mar|mié|jue|vie|sáb|dom) \d\d/\d\d/\d{4}", r.text)
    r = cliente.get("/reportes/productos?orden=cantidad")
    assert r.status_code == 200 and "Refresco" in r.text
    r = cliente.get("/reportes/productos?vista=categoria")
    assert r.status_code == 200 and "Sin categoría" in r.text
    r = cliente.get("/reportes/productos.csv")
    assert r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"] and "Refresco" in r.text
    r = cliente.get("/reportes/sin-movimiento?dias=30")
    assert r.status_code == 200 and "Jitomate" in r.text
    r = cliente.get("/reportes/sin-movimiento?dias=0")
    assert "fuera de rango" in r.text
    r = cliente.get("/reportes/mermas")
    assert r.status_code == 200 and "Sin mermas" in r.text
    r = cliente.get("/reportes/ventas?desde=2026-12-10&hasta=2026-12-01")
    assert "anterior a la inicial" in r.text
    r = cliente.get("/reportes/ventas?desde=xx")
    assert "Fecha inválida" in r.text
