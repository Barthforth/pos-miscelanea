"""Fase 16: timbrado de la factura global (Facturama, simulado), cola y cancelación."""

import base64
import io
import json
import urllib.error
from datetime import date, datetime

import pytest

from pos.config import Ajustes
from pos.factura_global import Concepto, ConfigGlobal, Periodo, Prefactura
from pos.facturador import (
    Comprobante,
    ErrorConexion,
    ErrorFacturador,
    ErrorVerificacion,
    FacturadorFacturama,
    FacturadorSimulado,
    FacturadorSinConexion,
    crear_facturador,
    json_global,
)
from pos.modelos import Bitacora, FacturaGlobal, Venta
from pos.respaldo import respaldar
from tests.cfdi_ejemplo import RFC_NEGOCIO
from tests.conftest import PIN_DUENO
from tests.test_rutas_factura_global import AYER, _preparar_datos

# --- Configuración ---------------------------------------------------------------------------


def test_crear_facturador(tmp_path):
    def con(**kw):
        return crear_facturador(Ajustes(data_dir=tmp_path, _env_file=None, **kw))

    assert isinstance(con(), FacturadorSinConexion)
    assert isinstance(con(facturador="simulado"), FacturadorSimulado)
    assert con(facturador="simulado-sin-internet").falla == "sin_internet"
    sin = con(facturador="facturama-pruebas")  # sin credenciales
    assert not sin.conectado and "POS_FACTURAMA_USUARIO" in sin.descripcion
    raro = con(facturador="otro")
    assert not raro.conectado and "no se reconoce" in raro.descripcion
    f = con(facturador="facturama-pruebas", facturama_usuario="u", facturama_contrasena="c")
    assert isinstance(f, FacturadorFacturama) and f.pruebas and "apisandbox" in f.url
    f = con(facturador="facturama", facturama_usuario="u", facturama_contrasena="c")
    assert not f.pruebas and f.url == "https://api.facturama.mx"
    # La contraseña nunca se muestra al imprimir los ajustes.
    a = Ajustes(data_dir=tmp_path, _env_file=None, facturama_contrasena="secreta")
    assert "secreta" not in repr(a) and "secreta" not in str(a.model_dump())


# --- JSON para Facturama -----------------------------------------------------------------------


def _comprobante() -> Comprobante:
    cfg = ConfigGlobal(RFC_NEGOCIO, "JUANA PEREZ", "72000", "01", "G", "04")
    pf = Prefactura(cfg, Periodo(date(2026, 12, 2), date(2026, 12, 2), "01"))
    pf.conceptos = [Concepto(7, 1_552, 248, 0), Concepto(8, 862, 138, 2_500)]
    pf.por_forma = {"01": 6_300}
    return Comprobante(pf, "G", 3, datetime(2026, 12, 3, 10, 30))


def test_json_global_usa_los_montos_congelados():
    j = json_global(_comprobante())
    assert j["Serie"] == "G" and j["Folio"] == "3" and j["Date"] == "2026-12-03T10:30:00"
    assert j["GlobalInformation"] == {"Periodicity": "01", "Months": "12", "Year": "2026"}
    assert j["Receiver"] == {
        "Rfc": "XAXX010101000",
        "Name": "PUBLICO EN GENERAL",
        "CfdiUse": "S01",
        "FiscalRegime": "616",
        "TaxZipCode": "72000",
    }
    assert j["PaymentForm"] == "01" and j["PaymentMethod"] == "PUE"
    a, b = j["Items"]
    assert a["IdentificationNumber"] == "7" and a["ProductCode"] == "01010101"
    assert a["Subtotal"] == 15.52 and a["Total"] == 18.0
    assert a["Taxes"] == [
        {"Name": "IVA", "Base": 15.52, "Rate": 0.16, "Total": 2.48, "IsRetention": False}
    ]
    # Ticket con 16% y 0%: dos traslados; el de 0% como tasa, nunca exento.
    assert b["Subtotal"] == 33.62 and b["Total"] == 35.0
    assert [t["Rate"] for t in b["Taxes"]] == [0.16, 0.0]
    assert b["Taxes"][1]["Base"] == 25.0 and b["Taxes"][1]["Total"] == 0.0
    assert json.loads(json.dumps(j)) == j  # se puede mandar tal cual


# --- Cliente de Facturama con respuestas falsas ------------------------------------------------


class Respuesta(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class Red:
    """Sustituye a urlopen: registra cada petición y responde lo que se le programe."""

    def __init__(self, *respuestas):
        self.respuestas = list(respuestas)
        self.peticiones = []

    def __call__(self, req, timeout):
        self.peticiones.append(req)
        r = self.respuestas.pop(0)
        if isinstance(r, Exception):
            raise r
        return Respuesta(json.dumps(r).encode())


def _http(codigo, cuerpo):
    return urllib.error.HTTPError("u", codigo, "x", {}, io.BytesIO(json.dumps(cuerpo).encode()))


XML_B64 = base64.b64encode(b"<cfdi timbrado/>").decode()
CREADO = {"Id": "abc_1", "Total": 53.0, "Complement": {"TaxStamp": {"Uuid": "uuid-1"}}}


def test_facturama_timbra_y_baja_el_xml():
    red = Red(CREADO, {"Content": XML_B64})
    f = FacturadorFacturama("usuario", "clave", pruebas=True, abrir=red)
    r = f.timbrar(_comprobante())
    assert (r.uuid, r.pac_id, r.total_centavos, r.xml) == (
        "UUID-1",
        "abc_1",
        5_300,
        b"<cfdi timbrado/>",
    )
    alta, xml = red.peticiones
    assert (
        alta.get_method() == "POST" and alta.full_url == "https://apisandbox.facturama.mx/3/cfdis"
    )
    assert (
        alta.get_header("Authorization") == "Basic " + base64.b64encode(b"usuario:clave").decode()
    )
    assert json.loads(alta.data)["Folio"] == "3"
    assert xml.get_method() == "GET" and xml.full_url.endswith("/cfdi/xml/issued/abc_1")


def test_facturama_timbrado_sin_xml_todavia():
    f = FacturadorFacturama("u", "c", abrir=Red(CREADO, _http(500, {"Message": "luego"})))
    r = f.timbrar(_comprobante())
    assert r.uuid == "UUID-1" and r.xml is None  # timbrado sí; el XML se baja después


def test_facturama_errores():
    def timbrar(*resp):
        return FacturadorFacturama("u", "c", abrir=Red(*resp)).timbrar(_comprobante())

    # Rechazo: no se timbró, y el mensaje de Facturama llega al dueño.
    rechazo = {
        "Message": "La solicitud no es válida.",
        "ModelState": {"cfdi.Receiver": ["RFC mal"]},
    }
    with pytest.raises(ErrorFacturador, match="RFC mal") as e:
        timbrar(_http(400, rechazo))
    assert not isinstance(e.value, ErrorConexion)
    with pytest.raises(ErrorFacturador, match="usuario o la contraseña"):
        timbrar(_http(401, {}))
    # Sin internet: no llegó nada.
    with pytest.raises(ErrorConexion) as e:
        timbrar(urllib.error.URLError("sin red"))
    assert not e.value.incierto
    # Se cortó esperando respuesta, o el servidor tronó: pudo haberse timbrado.
    for falla in (TimeoutError("lento"), _http(502, {"Message": "x"})):
        with pytest.raises(ErrorConexion) as e:
            timbrar(falla)
        assert e.value.incierto
    with pytest.raises(ErrorConexion) as e:
        timbrar({"Id": "x"})  # respondió sin UUID
    assert e.value.incierto


def test_facturama_buscar_y_cancelar():
    lista = [
        {"Id": "otro", "Serie": "X", "Folio": "3", "Uuid": "u-x", "Status": "active"},
        {"Id": "viejo", "Serie": "G", "Folio": "3", "Uuid": "u-0", "Status": "canceled"},
        {"Id": "abc_1", "Serie": "G", "Folio": "3", "Uuid": "u-1", "Status": "active", "Total": 53},
    ]
    red = Red(lista, {"Content": XML_B64})
    r = FacturadorFacturama("u", "c", abrir=red).buscar("G", 3)
    assert r.pac_id == "abc_1" and r.uuid == "U-1" and r.xml == b"<cfdi timbrado/>"
    assert (
        "folioStart=3" in red.peticiones[0].full_url and "type=issued" in red.peticiones[0].full_url
    )
    assert FacturadorFacturama("u", "c", abrir=Red([])).buscar("G", 3) is None
    with pytest.raises(ErrorVerificacion):
        FacturadorFacturama("u", "c", abrir=Red({"raro": 1})).buscar("G", 3)

    acuse = base64.b64encode(b"<acuse/>").decode()
    red = Red({"Status": "canceled", "AcuseXmlBase64": acuse})
    c = FacturadorFacturama("u", "c", pruebas=False, abrir=red).cancelar("abc_1", "U-1", "02")
    assert c.cancelada and c.acuse == b"<acuse/>"
    p = red.peticiones[0]
    assert p.get_method() == "DELETE" and p.full_url.startswith(
        "https://api.facturama.mx/cfdi/abc_1?"
    )
    assert "motive=02" in p.full_url and "type=issued" in p.full_url
    c = FacturadorFacturama("u", "c", abrir=Red({"Status": "pending"})).cancelar("a", "u", "02")
    assert not c.cancelada and c.estado == "pending"


# --- En la app ---------------------------------------------------------------------------------


def _preparada(app, cliente, usuarios) -> str:
    _preparar_datos(app, usuarios)
    r = cliente.post(
        "/fiscal/global/preparar", data={"dia": AYER.isoformat()}, follow_redirects=False
    )
    return r.headers["location"]


def _fg(app) -> FacturaGlobal:
    s = app.state.sesiones()
    return s.query(FacturaGlobal).order_by(FacturaGlobal.id.desc()).first()


def test_timbrar_simulado_y_cancelar(app, cliente, cajero, usuarios, ajustes):
    app.state.facturador = FacturadorSimulado()
    url = _preparada(app, cliente, usuarios)
    assert "Timbrado <strong>de prueba</strong>" in cliente.get("/fiscal/global").text
    assert cajero.post(f"{url}/timbrar").status_code == 403

    r = cliente.post(f"{url}/timbrar", follow_redirects=True)
    assert "timbrada DE PRUEBA" in r.text and "TIMBRADO DE PRUEBA" in r.text
    fg = _fg(app)
    assert fg.estado == "timbrada" and fg.timbrado_pruebas and fg.intentos_timbrado == 1
    assert fg.archivo_xml.startswith("cfdi_pruebas/")  # nunca junto a los reales
    xml = cliente.get(f"{url}/xml")
    assert b"SIMULADO" in xml.content and "_PRUEBA.xml" in xml.headers["content-disposition"]
    assert cliente.post(f"{url}/timbrar", follow_redirects=True).text.count("preparada") >= 1

    # Cancelar pide el PIN del dueño y libera los tickets.
    datos = {"motivo": "02", "nota": "Error de prueba", "pin_dueno": "0000"}
    r = cliente.post(f"{url}/cancelar", data=datos, follow_redirects=True)
    assert "PIN de dueño incorrecto" in r.text and _fg(app).cancelada_en is None
    assert cajero.post(f"{url}/cancelar", data=datos).status_code == 403
    r = cliente.post(
        f"{url}/cancelar", data={**datos, "pin_dueno": PIN_DUENO}, follow_redirects=True
    )
    assert "cancelada solo en el POS" in r.text and "Su ticket quedó libre" in r.text
    fg = _fg(app)
    assert fg.situacion == "cancelada" and fg.ventas_liberadas == "1"
    with app.state.sesiones() as s:
        assert s.get(Venta, 1).factura_global_id is None
    # El periodo vuelve a estar pendiente y se prepara otra global (folio nuevo).
    r = cliente.post(
        "/fiscal/global/preparar", data={"dia": AYER.isoformat()}, follow_redirects=True
    )
    assert "G-2" in r.text
    with app.state.sesiones() as s:
        acciones = [(b.accion, b.resultado) for b in s.query(Bitacora).order_by(Bitacora.id)]
    assert ("global.timbrar", "ok") in acciones and ("global.cancelar", "ok") in acciones
    assert ("global.cancelar", "rechazado") in acciones  # el PIN equivocado


def test_sin_internet_queda_en_cola(app, cliente, usuarios):
    app.state.facturador = FacturadorSimulado(falla="sin_internet")
    url = _preparada(app, cliente, usuarios)
    r = cliente.post(f"{url}/timbrar", follow_redirects=True)
    assert "No se timbró" in r.text and "En cola" in r.text
    fg = _fg(app)
    assert fg.estado == "preparada" and fg.en_cola and not fg.por_verificar
    assert "En cola para timbrar (1)" in cliente.get("/fiscal/global").text
    with app.state.sesiones() as s:
        b = s.query(Bitacora).filter_by(accion="global.timbrar").one()
        assert b.resultado == "error" and "no se timbró" in b.detalle

    # Regresa el internet: se reintenta y se timbra.
    app.state.facturador = FacturadorSimulado()
    r = cliente.post(f"{url}/timbrar", follow_redirects=True)
    fg = _fg(app)
    assert fg.estado == "timbrada" and fg.intentos_timbrado == 2 and fg.error_timbrado is None


def test_corte_despues_de_enviar_no_timbra_dos_veces(app, cliente, usuarios):
    sim = FacturadorSimulado(falla="incierto")
    app.state.facturador = sim
    url = _preparada(app, cliente, usuarios)
    r = cliente.post(f"{url}/timbrar", follow_redirects=True)
    assert "Por verificar" in r.text
    assert _fg(app).por_verificar and len(sim.emitidos) == 1  # el proveedor sí lo timbró

    sim.falla = None
    timbrados = []
    original = sim.timbrar
    sim.timbrar = lambda c: timbrados.append(c) or original(c)
    cliente.post(f"{url}/timbrar")
    fg = _fg(app)
    assert fg.estado == "timbrada" and timbrados == []  # lo encontró: no volvió a enviar
    assert fg.uuid == next(iter(sim.emitidos.values())).uuid


def test_sin_poder_verificar_no_reenvia_salvo_que_el_dueno_lo_confirme(app, cliente, usuarios):
    sim = FacturadorSimulado(falla="incierto")
    app.state.facturador = sim
    url = _preparada(app, cliente, usuarios)
    cliente.post(f"{url}/timbrar")
    sim.emitidos.clear()  # (en la realidad: el panel del proveedor no lo tiene)
    sim.falla = "sin_internet"
    r = cliente.post(f"{url}/timbrar", follow_redirects=True)
    assert "No se pudo verificar" in r.text and "Timbrar de todos modos" in r.text
    assert _fg(app).estado == "preparada"

    sim.falla = None
    sim.buscar = lambda serie, folio: (_ for _ in ()).throw(ErrorVerificacion("sin búsqueda"))
    r = cliente.post(f"{url}/timbrar", follow_redirects=True)
    assert _fg(app).estado == "preparada"
    r = cliente.post(f"{url}/timbrar", data={"forzar": "1"}, follow_redirects=True)
    assert "timbrada DE PRUEBA" in r.text and _fg(app).estado == "timbrada"


def test_rechazo_y_total_distinto(app, cliente, usuarios):
    class Rechaza(FacturadorSimulado):
        def timbrar(self, c):
            raise ErrorFacturador("El código postal de expedición no existe")

    app.state.facturador = Rechaza()
    url = _preparada(app, cliente, usuarios)
    r = cliente.post(f"{url}/timbrar", follow_redirects=True)
    assert "código postal de expedición no existe" in r.text
    fg = _fg(app)
    assert fg.en_cola and not fg.por_verificar

    class OtroTotal(FacturadorSimulado):
        def timbrar(self, c):
            r = super().timbrar(c)
            return r.__class__(r.uuid, r.pac_id, r.total_centavos + 1, None)

    app.state.facturador = OtroTotal()
    r = cliente.post(f"{url}/timbrar", follow_redirects=True)
    assert "no coincide con el preparado" in r.text and "Falta bajar el XML" in r.text
    assert cliente.get(f"{url}/xml").status_code == 404
    fg = _fg(app)
    assert fg.estado == "timbrada" and fg.archivo_xml is None
    # El botón «Bajar XML» lo trae después.
    r = cliente.post(f"{url}/bajar-xml", follow_redirects=True)
    assert "XML timbrado guardado" in r.text
    fg = _fg(app)
    assert fg.archivo_xml and "Falta bajar" not in (fg.error_timbrado or "")


def test_cancelar_real_necesita_produccion(app, cliente, usuarios):
    url = _preparada(app, cliente, usuarios)
    with app.state.sesiones() as s:  # una global timbrada «de verdad»
        fg = s.query(FacturaGlobal).one()
        fg.estado, fg.uuid, fg.pac_id, fg.timbrado_pruebas = "timbrada", "U-REAL", "id-real", False
        fg.timbrada_en = datetime(2026, 12, 3)
        s.commit()
    datos = {"motivo": "02", "nota": "Error en el periodo", "pin_dueno": PIN_DUENO}
    app.state.facturador = FacturadorSimulado()  # de prueba: no puede cancelar una real
    r = cliente.post(f"{url}/cancelar", data=datos, follow_redirects=True)
    assert "se cancela con Facturama en producción" in r.text and _fg(app).cancelada_en is None

    red = Red({"Status": "pending"})
    app.state.facturador = FacturadorFacturama("u", "c", pruebas=False, abrir=red)
    r = cliente.post(f"{url}/cancelar", data=datos, follow_redirects=True)
    assert "aún no confirma" in r.text and _fg(app).cancelada_en is None
    acuse = base64.b64encode(b"<acuse/>").decode()
    app.state.facturador = FacturadorFacturama(
        "u", "c", pruebas=False, abrir=Red({"Status": "canceled", "AcuseXmlBase64": acuse})
    )
    r = cliente.post(f"{url}/cancelar", data={**datos, "motivo": "99"}, follow_redirects=True)
    assert "Elige el motivo" in r.text
    r = cliente.post(f"{url}/cancelar", data=datos, follow_redirects=True)
    assert "cancelada ante el SAT" in r.text
    fg = _fg(app)
    assert fg.acuse_cancelacion == "cfdi_emitidos/2026/U-REAL_cancelacion.xml"
    assert (app.state.ajustes.data_dir / fg.acuse_cancelacion).read_bytes() == b"<acuse/>"


def test_respaldo_copia_los_cfdi(ajustes, tmp_path, sesion):
    xml = ajustes.data_dir / "cfdi_emitidos" / "2026" / "U-1.xml"
    xml.parent.mkdir(parents=True)
    xml.write_bytes(b"<cfdi/>")
    prueba = ajustes.data_dir / "cfdi_pruebas" / "2026" / "P.xml"
    prueba.parent.mkdir(parents=True)
    prueba.write_bytes(b"<prueba/>")
    extra = tmp_path / "usb"
    a = ajustes.model_copy(update={"respaldo_extra": extra})
    respaldar(a, datetime(2026, 12, 5, 23))
    for carpeta in (a.carpeta_respaldos, extra):
        assert (carpeta / "cfdi_emitidos" / "2026" / "U-1.xml").read_bytes() == b"<cfdi/>"
        assert not (carpeta / "cfdi_pruebas").exists()
