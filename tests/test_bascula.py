"""Fase 11: báscula por puerto serie. Nunca usa un puerto real: el puerto es un objeto falso."""

import pytest
from fastapi.testclient import TestClient

from pos.bascula import (
    BasculaSerial,
    BasculaSimulada,
    ErrorBascula,
    ErrorFormato,
    SinBascula,
    comando_bytes,
    crear_bascula,
    formato_serie,
    interpretar,
)
from tests.conftest import CELULAR


@pytest.mark.parametrize(
    ("texto", "gramos", "estable"),
    [
        ("ST,GS,+  0.750kg", 750, True),
        ("US,GS,+  0.752kg", 752, False),
        ("ST,NT,+001.250 kg", 1250, True),
        ("  1.250 kg", 1250, None),
        ("\x02 0.500\x03", 500, None),
        ("0,750", 750, None),
        ("750 g", 750, None),
        ("750g", 750, None),
        ("ST,01,+0.330kg", 330, True),
        ("W  0.1234 kg", 123, None),  # 4 decimales: se redondea al gramo
        ("ST,GS,+0.000kg", 0, True),
        ("0.420 kg ?", 420, False),
    ],
)
def test_interpretar(texto, gramos, estable):
    lectura = interpretar(texto)
    assert (lectura.gramos, lectura.estable) == (gramos, estable)


def test_interpretar_unidad_por_omision():
    assert interpretar("00750", "g").gramos == 750
    assert interpretar("0.750", "g").gramos == 1  # 0.750 g: no tiene sentido, pero no truena
    with pytest.raises(ErrorBascula, match="fuera de rango"):
        interpretar("00750", "kg")  # 750 kg


@pytest.mark.parametrize(
    ("texto", "mensaje"),
    [
        ("1.5 lb", "libras"),
        ("ST,GS,-0.100kg", "negativo"),
        ("OL", "sobrecarga"),
        ("------", "sobrecarga"),
        ("150.000 kg", "fuera de rango"),
    ],
)
def test_interpretar_errores_definitivos(texto, mensaje):
    with pytest.raises(ErrorBascula, match=mensaje) as e:
        interpretar(texto)
    assert not isinstance(e.value, ErrorFormato)


@pytest.mark.parametrize("texto", ["", "   ", "ABC", "ST,GS", "12 34"])
def test_interpretar_basura(texto):
    with pytest.raises(ErrorFormato):
        interpretar(texto)


def test_comando_y_formato():
    assert comando_bytes("") == b""
    assert comando_bytes("P") == b"P"
    assert comando_bytes("W<CR>") == b"W\r"
    assert comando_bytes("<enq>") == b"\x05"
    assert comando_bytes("P\\r\\n") == b"P\r\n"
    with pytest.raises(ErrorBascula):
        comando_bytes("ñ")
    assert formato_serie("8n1") == (8, "N", 1.0)
    assert formato_serie("7E1") == (7, "E", 1.0)
    with pytest.raises(ErrorBascula):
        formato_serie("9X3")


class PuertoFalso:
    """Imita serial.Serial: ``datos`` llega de a poco; ``respuestas`` contesta cada write."""

    def __init__(self, datos: bytes = b"", respuestas: list[bytes] | None = None):
        self.datos = bytearray(datos)
        self.respuestas = list(respuestas or [])
        self.escrito: list[bytes] = []
        self.cerrado = False
        self.basura_inicial = b""

    @property
    def in_waiting(self) -> int:
        return min(len(self.datos), 7)  # llega en pedazos, como por el cable

    def reset_input_buffer(self) -> None:
        pass

    def read(self, n: int = 1) -> bytes:
        trozo, self.datos = bytes(self.datos[:n]), self.datos[n:]
        return trozo

    def write(self, b: bytes) -> int:
        self.escrito.append(b)
        if self.respuestas:
            self.datos += self.respuestas.pop(0)
        return len(b)

    def close(self) -> None:
        self.cerrado = True


def _serial(puerto: PuertoFalso, comando: str = "", segundos: float = 0.3, **kw) -> BasculaSerial:
    return BasculaSerial("COM9", comando=comando, segundos=segundos, abrir=lambda: puerto, **kw)


def test_continuo_espera_peso_estable():
    # La primera línea llega cortada; luego se mueve y al final se estabiliza.
    p = PuertoFalso(
        b"0kg\r\nUS,GS,+0.400kg\r\nUS,GS,+0.748kg\r\nST,GS,+0.750kg\r\nST,GS,+0.750kg\r\n"
    )
    lectura = _serial(p).leer()
    assert lectura.kg == "0.750" and lectura.estable is True
    assert p.cerrado and p.escrito == []


def test_continuo_sin_indicador_pide_dos_iguales():
    p = PuertoFalso(b"x\r 0.700 kg\r 0.745 kg\r 0.745 kg\r")
    assert _serial(p).leer().gramos == 745


def test_a_peticion_manda_el_comando():
    p = PuertoFalso(respuestas=[b"\x02 1.105\x03", b"\x02 1.105\x03"])
    lectura = _serial(p, comando="P").leer()
    assert lectura.gramos == 1105
    assert p.escrito == [b"P", b"P"]


def test_no_se_estabiliza():
    p = PuertoFalso(b"\r\n" + b"US,GS,+0.400kg\r\n" * 5)
    with pytest.raises(ErrorBascula, match="no se estabiliza"):
        _serial(p).leer()


def test_no_responde_y_basura():
    with pytest.raises(ErrorBascula, match="no respondió"):
        _serial(PuertoFalso(), segundos=0.1).leer()
    with pytest.raises(ErrorBascula, match="no se entiende"):
        _serial(PuertoFalso(b"\r\n\xff\xfe@@\r\n" * 3), segundos=0.1).leer()


def test_error_definitivo_no_espera():
    with pytest.raises(ErrorBascula, match="libras"):
        _serial(PuertoFalso(b"\r\nST,GS,+1.65lb\r\n"), segundos=5).leer()


def test_no_abre_el_puerto():
    def falla():
        raise OSError("could not open port COM9")

    b = BasculaSerial("COM9", abrir=falla)
    with pytest.raises(ErrorBascula, match="No se pudo abrir.*dialout"):
        b.leer()


def test_crear_bascula():
    assert isinstance(crear_bascula(""), SinBascula)
    sim = crear_bascula("simulada:1.250")
    assert isinstance(sim, BasculaSimulada) and sim.leer().gramos == 1250
    serial = crear_bascula("/dev/ttyUSB0", 4800, "7E1", "W<CR>")
    assert isinstance(serial, BasculaSerial)
    assert "4800" in serial.descripcion and "7E1" in serial.descripcion
    with pytest.raises(ErrorBascula):
        crear_bascula("/dev/ttyUSB0", formato="xx")


# --- Pantallas ------------------------------------------------------------------------------


def test_caja_sin_bascula(cliente):
    r = cliente.get("/caja")
    assert "Pesar (F4)" not in r.text
    d = cliente.get("/caja/bascula").json()
    assert d["ok"] is False and "a mano" in d["mensaje"]


def test_caja_con_bascula(app, cliente):
    app.state.bascula = BasculaSimulada(750)
    assert "Pesar (F4)" in cliente.get("/caja").text
    d = cliente.get("/caja/bascula").json()
    assert d == {"ok": True, "kg": "0.750", "mensaje": "Peso leído: 0.750 kg. Revísalo y agrega."}
    # Leer el peso no agrega nada al ticket.
    assert "Ticket vacío" in cliente.get("/caja").text

    app.state.bascula = BasculaSimulada(0)
    assert cliente.get("/caja/bascula").json()["mensaje"] == "Pon el producto en la báscula."


def test_cajero_puede_pesar_pero_no_configurar(app, cajero):
    app.state.bascula = BasculaSimulada(500)
    assert cajero.get("/caja/bascula").json()["kg"] == "0.500"
    assert cajero.get("/bascula", follow_redirects=False).status_code in (303, 403)
    assert cajero.post("/bascula/probar", follow_redirects=False).status_code in (303, 403)


def test_pagina_de_diagnostico(app, cliente):
    r = cliente.get("/bascula")
    assert r.status_code == 200 and "Sin báscula" in r.text and "POS_BASCULA_PUERTO" in r.text

    app.state.bascula = _serial(PuertoFalso(b"\r\nST,GS,+0.333kg\r\n"))
    r = cliente.post("/bascula/probar")
    assert "0.333 kg" in r.text and "ST,GS,+0.333kg" in r.text

    app.state.bascula = _serial(PuertoFalso(), segundos=0.1)
    assert "no respondió" in cliente.post("/bascula/probar").text


def test_configuracion_invalida_no_tumba_el_pos(ajustes, alembic_cfg):
    from alembic import command

    from pos.main import crear_app

    command.upgrade(alembic_cfg, "head")
    ajustes.bascula_puerto = "/dev/ttyUSB0"
    ajustes.bascula_formato = "9Z9"
    app = crear_app(ajustes)
    try:
        assert app.state.bascula.configurada is False
        assert "no es válida" in app.state.bascula.descripcion
    finally:
        app.state.engine.dispose()


def test_bascula_no_desde_el_celular(app, usuarios):
    app.state.bascula = BasculaSimulada(750)
    c = TestClient(app, client=CELULAR)
    assert c.get("/caja/bascula", follow_redirects=False).headers["location"] == "/m"
    assert c.post("/bascula/probar").status_code == 403
