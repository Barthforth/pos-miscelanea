from datetime import date, datetime, timedelta

from pos.catalogo import ProductoEntrada, crear_producto
from pos.compras import guardar_rfc_negocio
from pos.factura_global import guardar_config_global
from pos.modelos import FacturaGlobal, Usuario, Venta
from pos.ventas import agregar_producto, cobrar, venta_abierta
from tests.cfdi_ejemplo import RFC_NEGOCIO

AYER = date.today() - timedelta(days=3)


def _preparar_datos(app, usuarios, configurar=True) -> int:
    """Una venta de hace 3 días (periodo diario cerrado). Devuelve su id."""
    with app.state.sesiones() as s:
        guardar_rfc_negocio(s, RFC_NEGOCIO)
        if configurar:
            guardar_config_global(s, "Juana Pérez", "72000", "01", "G", "04")
        p = crear_producto(
            s,
            ProductoEntrada.model_validate(
                {
                    "nombre": "Refresco",
                    "codigo_interno": "REF",
                    "unidad_venta": "pieza",
                    "precio": "18.00",
                    "tasa_iva": "16",
                }
            ),
        )
        v = venta_abierta(s, s.get(Usuario, usuarios["dueno"]))
        agregar_producto(s, v, p, "1")
        cobrar(s, v, ahora=datetime.combine(AYER, datetime.min.time()) + timedelta(hours=18),
               efectivo_recibido=2_000)  # fmt: skip
        s.commit()
        return v.id


def test_solo_el_dueno(cliente, cajero):
    for url in [
        "/fiscal/global",
        "/fiscal/global/configuracion",
        "/fiscal/global/vista?dia=2026-12-01",
    ]:
        assert cajero.get(url).status_code == 403, url
    assert cliente.get("/fiscal/global").status_code == 200
    assert cajero.post("/fiscal/global/preparar", data={"dia": "2026-12-01"}).status_code == 403
    assert cajero.post("/ventas/1/facturada-aparte", data={}).status_code == 403


def test_configuracion(cliente, app, usuarios):
    with app.state.sesiones() as s:
        guardar_rfc_negocio(s, RFC_NEGOCIO)
        s.commit()
    r = cliente.get("/fiscal/global")
    assert "Falta configurar" in r.text
    r = cliente.get("/fiscal/global/vista?dia=2026-12-01")
    assert "Primero configura" in r.text
    r = cliente.post(
        "/fiscal/global/configuracion",
        data={
            "nombre": "Juana",
            "cp": "720",
            "periodicidad": "01",
            "serie": "G",
            "forma_tarjeta": "04",
        },
    )
    assert r.status_code == 422 and "5 dígitos" in r.text and 'value="720"' in r.text
    r = cliente.post(
        "/fiscal/global/configuracion",
        data={
            "nombre": "Juana Pérez",
            "cp": "72000",
            "periodicidad": "02",
            "serie": "G",
            "forma_tarjeta": "28",
        },
    )
    assert "guardada" in r.text and "Semanal" in r.text


def test_flujo_completo(cliente, app, usuarios):
    venta_id = _preparar_datos(app, usuarios)
    dia = AYER.isoformat()

    # Inicio avisa del periodo cerrado sin factura global.
    r = cliente.get("/")
    assert "Factura global pendiente" in r.text and f"/fiscal/global/vista?dia={dia}" in r.text
    r = cliente.get("/fiscal/global")
    assert "Preparar" in r.text and "$18.00" in r.text

    r = cliente.get(f"/fiscal/global/vista?dia={dia}")
    assert "Preparar factura global" in r.text and "$15.52" in r.text and "Efectivo" in r.text

    r = cliente.post("/fiscal/global/preparar", data={"dia": dia}, follow_redirects=False)
    assert r.status_code == 303
    url = r.headers["location"]
    r = cliente.get(url)
    assert "G-1" in r.text and "preparada" in r.text and "Sin timbrar" in r.text
    assert "Factura global pendiente" not in cliente.get("/").text

    xml = cliente.get(f"{url}/xml")
    assert xml.headers["content-type"].startswith("application/xml")
    assert "SIN_TIMBRAR" in xml.headers["content-disposition"]
    assert b"XAXX010101000" in xml.content and b"InformacionGlobal" in xml.content
    assert "TOTAL,15.52" in cliente.get(f"{url}/csv").text

    # El ticket muestra en qué global quedó.
    assert "G-1" in cliente.get(f"/ventas/{venta_id}").text

    # Timbrar no está conectado: se explica y no cambia nada.
    r = cliente.post(f"{url}/timbrar")
    assert "no está configurado" in r.text
    with app.state.sesiones() as s:
        fg = s.query(FacturaGlobal).one()
        assert fg.estado == "preparada" and not fg.en_cola

    # Preparar otra vez el mismo periodo: ya no hay ventas.
    r = cliente.post("/fiscal/global/preparar", data={"dia": dia})
    assert "No hay ventas" in r.text

    r = cliente.post(f"{url}/descartar", data={"motivo": "Prueba"})
    assert "descartada" in r.text
    assert "Factura global pendiente" in cliente.get("/").text
    assert cliente.get("/fiscal/global/999").status_code == 404
    assert cliente.get("/fiscal/global/vista?dia=mal").status_code == 400


def test_periodo_abierto_no_se_prepara(cliente, app, usuarios):
    _preparar_datos(app, usuarios)
    hoy = date.today().isoformat()
    r = cliente.get(f"/fiscal/global/vista?dia={hoy}")
    assert "aún no termina" in r.text and "Preparar factura global" not in r.text
    r = cliente.post("/fiscal/global/preparar", data={"dia": hoy})
    assert "aún no termina" in r.text


def test_facturada_aparte(cliente, app, usuarios):
    venta_id = _preparar_datos(app, usuarios)
    r = cliente.get(f"/ventas/{venta_id}")
    assert "Pendiente de factura global" in r.text
    r = cliente.post(f"/ventas/{venta_id}/facturada-aparte", data={"referencia": "A-77"})
    assert "facturada aparte" in r.text and "A-77" in r.text
    assert "Factura global pendiente" not in cliente.get("/").text
    r = cliente.post(f"/ventas/{venta_id}/facturada-aparte", data={"quitar": "1"})
    assert "vuelve a entrar" in r.text
    with app.state.sesiones() as s:
        assert s.get(Venta, venta_id).facturada_aparte is False
    assert cliente.post("/ventas/999/facturada-aparte", data={}).status_code == 404


def test_cajero_no_ve_la_seccion_de_facturacion(cajero, app, usuarios):
    venta_id = _preparar_datos(app, usuarios)
    r = cajero.get(f"/ventas/{venta_id}")
    assert r.status_code == 200 and "Facturación" not in r.text
    assert "Factura global pendiente" not in cajero.get("/").text
