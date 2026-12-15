"""Fase 15: impresora de tickets ESC/POS."""

import socket
import threading

import pytest

from pos.config import Ajustes
from pos.impresora import (
    ABRIR_CAJON,
    CORTAR,
    INICIAR,
    Documento,
    ErrorImpresora,
    Impresora,
    ImpresoraArchivo,
    ImpresoraRed,
    ImpresoraSimulada,
    SinImpresora,
    codificar,
    crear_destino,
    crear_impresora,
    envolver,
)
from pos.modelos import Bitacora, Venta
from tests.test_rutas_caja import cargar

# --- Formato ---------------------------------------------------------------------------------


def test_envolver_no_corta_palabras_y_parte_las_largas():
    assert envolver("Coca Cola 600 ml retornable", 10) == ["Coca Cola", "600 ml", "retornable"]
    assert envolver("x" * 25, 10) == ["x" * 10, "x" * 10, "x" * 5]
    assert envolver("", 10) == []


def test_codificar_acentos_en_cp850_y_lo_raro_no_truena():
    assert codificar("Año ñ é", "cp850") == "Año ñ é".encode("cp850")
    # Emojis y caracteres que no existen en la tabla: sin acento o «?», nunca error.
    assert codificar("ok 🙂 ő", "cp850") == b"ok ? o"


def test_documento_izq_der_y_anchos():
    d = Documento(ancho=32)
    d.izq_der("TOTAL", "$60.00")
    assert len(d.renglones[0].texto) == 32
    assert d.renglones[0].texto.startswith("TOTAL") and d.renglones[0].texto.endswith("$60.00")
    d.izq_der("TOTAL", "$60.00", grande=True)  # letra doble: la mitad de columnas
    assert len(d.renglones[1].texto) == 16
    d.izq_der("Un producto con un nombre larguísimo de verdad", "$1,234.00")
    assert all(len(r.texto) <= 32 for r in d.renglones)


def test_escpos_inicia_codifica_corta_y_abre_cajon():
    d = Documento(ancho=32)
    d.linea("Miscelánea", alinear="centro", negrita=True, grande=True)
    datos = d.como_escpos("cp850", 2)
    assert datos.startswith(INICIAR + b"\x1bt\x02")
    assert "Miscelánea".encode("cp850") in datos
    assert b"\x1ba\x01" in datos and b"\x1bE\x01" in datos and b"\x1d!\x11" in datos
    assert datos.endswith(CORTAR)
    d.abrir_cajon = True
    assert d.como_escpos().endswith(CORTAR + ABRIR_CAJON)


# --- Destinos --------------------------------------------------------------------------------


def test_crear_destino():
    assert isinstance(crear_destino(""), SinImpresora)
    assert isinstance(crear_destino("simulada"), ImpresoraSimulada)
    assert isinstance(crear_destino("tcp:192.168.1.60:9100"), ImpresoraRed)
    usb = crear_destino("/dev/usb/lp0")
    assert isinstance(usb, ImpresoraArchivo) and not usb.agregar
    assert crear_destino("archivo:/tmp/x.bin").agregar
    for malo, texto in [
        ("tcp:8.8.8.8:9100", "red local"),  # nada fuera de la tienda
        ("tcp:impresora:9100", "por IP"),
        ("tcp:192.168.1.60", "tcp:IP:PUERTO"),
        ("impresora-rara", "no reconocida"),
    ]:
        with pytest.raises(ErrorImpresora, match=texto):
            crear_destino(malo)


def test_configuracion_mala_queda_sin_impresora(tmp_path):
    imp = crear_impresora(Ajustes(data_dir=tmp_path, impresora="tcp:8.8.8.8:9100", _env_file=None))
    assert not imp.configurada and "no es válida" in imp.descripcion
    with pytest.raises(ErrorImpresora):
        Impresora(ImpresoraSimulada(), papel_mm=70)
    imp = crear_impresora(
        Ajustes(data_dir=tmp_path, impresora="simulada", impresora_papel=80, _env_file=None)
    )
    assert imp.configurada and imp.ancho == 48


def test_impresora_archivo_y_errores(tmp_path):
    ruta = tmp_path / "tickets.bin"
    imp = Impresora(ImpresoraArchivo(str(ruta), agregar=True))
    doc = imp.documento()
    doc.linea("hola")
    imp.imprimir(doc)
    imp.imprimir(doc)
    assert ruta.read_bytes().count(b"hola") == 2
    assert imp.vistas[0].startswith("hola")
    falta = Impresora(ImpresoraArchivo(str(tmp_path / "no" / "existe"), agregar=False))
    with pytest.raises(ErrorImpresora, match="conectada"):
        falta.imprimir(doc)


def test_impresora_de_red_manda_los_bytes():
    servidor = socket.create_server(("127.0.0.1", 0))
    puerto = servidor.getsockname()[1]
    recibido = bytearray()

    def atender():
        con, _ = servidor.accept()
        with con:
            while parte := con.recv(4096):
                recibido.extend(parte)

    hilo = threading.Thread(target=atender)
    hilo.start()
    imp = Impresora(crear_destino(f"tcp:127.0.0.1:{puerto}", 2))
    doc = imp.documento()
    doc.linea("ticket por red")
    imp.imprimir(doc)
    hilo.join(5)
    servidor.close()
    assert b"ticket por red" in recibido
    with pytest.raises(ErrorImpresora, match="No se pudo conectar"):
        imp.imprimir(doc)  # el servidor ya no escucha


# --- En la app -------------------------------------------------------------------------------


def _poner(app, **opciones) -> ImpresoraSimulada:
    destino = ImpresoraSimulada()
    app.state.impresora = Impresora(destino, **opciones)
    return destino


def _vender(cliente, efectivo="100", productos=True):
    if productos:
        cargar(cliente)
    cliente.post("/caja/agregar", data={"entrada": "2*7500000000001"})
    cliente.post("/caja/agregar", data={"entrada": "JIT", "cantidad": "750g"})
    return cliente.post("/caja/cobrar", data={"efectivo": efectivo}, follow_redirects=True)


def test_sin_impresora_todo_sigue_igual(app, cliente):
    r = _vender(cliente)
    assert "Siguiente cliente" in r.text and "Imprimir ticket" not in r.text
    assert cliente.post("/ventas/1/imprimir", follow_redirects=True).status_code == 200
    with app.state.sesiones() as s:
        assert s.get(Venta, 1).impresiones == 0


def test_imprimir_automatico_con_cajon_y_reimpresion(app, cliente):
    destino = _poner(app, automatica=True, cajon=True)
    r = _vender(cliente)
    assert "Reimprimir ticket" in r.text
    assert len(destino.enviados) == 1
    ticket = destino.enviados[0]
    assert ticket.endswith(ABRIR_CAJON)  # pagó con efectivo
    texto = app.state.impresora.vistas[0]
    assert "0.750 kg Jitomate" in texto and "2 x Refresco" in texto
    for esperado in ["Ticket 1", "TOTAL", "$60.00", "Efectivo", "Cambio", "$40.00"]:
        assert esperado in texto.replace(" ", "") or esperado in texto, esperado
    assert "IVA incluido" in texto and "REIMPRESIÓN" not in texto

    r = cliente.post("/ventas/1/imprimir", follow_redirects=True)
    assert "Reimpresión del ticket 1" in r.text
    assert "REIMPRESIÓN" in app.state.impresora.vistas[0]
    assert not destino.enviados[1].endswith(ABRIR_CAJON)  # reimprimir no abre el cajón
    with app.state.sesiones() as s:
        assert s.get(Venta, 1).impresiones == 2
        acciones = [b.accion for b in s.query(Bitacora).order_by(Bitacora.id)]
        assert "ticket.imprimir" in acciones


def test_tarjeta_no_abre_cajon(app, cliente):
    destino = _poner(app, cajon=True)  # sin impresión automática
    cargar(cliente)
    cliente.post("/caja/agregar", data={"entrada": "7500000000001"})
    cliente.post("/caja/cobrar", data={"tarjeta": "18"})
    assert destino.enviados == []
    cliente.post("/caja/agregar", data={"entrada": "7500000000001"})
    cliente.post("/caja/cobrar", data={"efectivo": "20"})
    assert destino.enviados == [ABRIR_CAJON]  # solo el pulso, sin ticket


def test_falla_de_impresora_no_detiene_el_cobro(app, cliente, tmp_path):
    app.state.impresora = Impresora(
        ImpresoraArchivo(str(tmp_path / "no" / "hay"), agregar=False), automatica=True
    )
    r = _vender(cliente)
    assert r.status_code == 200 and "Siguiente cliente" in r.text
    assert "la impresora falló" in r.text
    with app.state.sesiones() as s:
        v = s.get(Venta, 1)
        assert v.estado == "pagada" and v.impresiones == 0


def test_encabezado_pie_y_prueba(app, cliente, cajero):
    _poner(app)
    assert cajero.get("/impresora").status_code == 403
    assert cajero.post("/impresora/prueba").status_code == 403
    r = cliente.post(
        "/impresora/textos",
        data={
            "encabezado": "Miscelánea La Esquina\n  Av. Reforma   12  \n\n",
            "pie": "Vuelva pronto",
        },
        follow_redirects=True,
    )
    assert "Miscelánea La Esquina" in r.text and "Av. Reforma 12" in r.text
    r = cliente.post("/impresora/prueba", follow_redirects=True)
    assert "Prueba enviada" in r.text
    vista = app.state.impresora.vistas[0]
    assert "M i s c e l á n e a" in vista  # primer renglón en grande
    assert "áéíóú" in vista and "PRUEBA DE IMPRESIÓN" in vista
    _vender(cliente)
    cliente.post("/ventas/1/imprimir")
    assert "Vuelva pronto" in app.state.impresora.vistas[0]


def test_cajon_manual_solo_dueno(app, cliente, cajero):
    destino = _poner(app, cajon=True)
    assert cajero.post("/impresora/cajon").status_code == 403
    r = cliente.post("/impresora/cajon", follow_redirects=True)
    assert "abrir el cajón" in r.text and destino.enviados == [ABRIR_CAJON]
    with app.state.sesiones() as s:
        res = [b.resultado for b in s.query(Bitacora).filter_by(accion="impresora.cajon")]
        assert sorted(res) == ["ok", "rechazado"]  # el intento del cajero también queda


def test_imprimir_corte_y_permisos(app, cliente, cajero):
    _poner(app)
    cliente.post("/turno/abrir", data={"fondo": "0"})
    cliente.post("/turno/cerrar", data={"efectivo": "0"})
    assert cajero.post("/turnos/1/imprimir").status_code == 403  # no lo cerró él
    cargar(cliente)
    cajero.post("/turno/abrir", data={"fondo": "500"})
    _vender(cajero, productos=False)
    cajero.post("/turno/cerrar", data={"efectivo": "555"})
    r = cajero.post("/turnos/2/imprimir", follow_redirects=True)
    assert "Corte del turno 2" in r.text
    vista = app.state.impresora.vistas[0]
    assert "CORTE DE CAJA" in vista and "Efectivo esperado" in vista and "$560.00" in vista
    assert "Faltante" in vista and "$5.00" in vista
    assert cliente.post("/turnos/99/imprimir").status_code == 404


def test_imprimir_estado_de_cuenta(app, cliente):
    _poner(app)
    cliente.post("/fiado/clientes", data={"nombre": "Doña Lupe", "limite": "500"})
    cargar(cliente)
    cliente.post("/caja/agregar", data={"entrada": "7500000000001"})
    cliente.post("/caja/cobrar", data={"fiar": "1", "cliente_id": "1"})
    r = cliente.post("/fiado/1/imprimir", follow_redirects=True)
    assert "Estado de cuenta de Doña Lupe" in r.text
    vista = app.state.impresora.vistas[0]
    assert "ESTADO DE CUENTA" in vista and "Doña Lupe" in vista and "$18.00" in vista
    assert cliente.post("/fiado/99/imprimir").status_code == 404
