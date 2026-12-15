import pytest

from pos.usuarios import (
    INTENTOS_MAXIMOS,
    Bloqueos,
    ErrorUsuario,
    autenticar,
    cambiar_activo,
    crear_usuario,
    dueno_por_pin,
    hash_pin,
    verificar_pin,
)
from tests.conftest import PIN_CAJERO, PIN_DUENO

# --- Servicio ---


def test_hash_no_guarda_el_pin_y_usa_sal():
    a, b = hash_pin("1234"), hash_pin("1234")
    assert "1234" not in a and a != b
    assert verificar_pin("1234", a) and not verificar_pin("1235", a)
    assert not verificar_pin("1234", "basura")


@pytest.mark.parametrize("pin", ["123", "123456789", "12a4", ""])
def test_pin_invalido(sesion, pin):
    with pytest.raises(ErrorUsuario):
        crear_usuario(sesion, "Ana", "cajero", pin)


def test_nombre_repetido(sesion):
    crear_usuario(sesion, "Ana", "cajero", "1111")
    with pytest.raises(ErrorUsuario, match="Ya existe"):
        crear_usuario(sesion, "ana", "dueno", "2222")


def test_no_desactivar_unico_dueno(sesion):
    d = crear_usuario(sesion, "Dueño", "dueno", "1111")
    with pytest.raises(ErrorUsuario, match="único dueño"):
        cambiar_activo(sesion, d, False)
    d2 = crear_usuario(sesion, "Socia", "dueno", "2222")
    cambiar_activo(sesion, d, False)
    assert not d.activo and d2.activo


def test_bloqueo_tras_intentos_fallidos(sesion):
    reloj = [0.0]
    bloqueos = Bloqueos(reloj=lambda: reloj[0])
    u = crear_usuario(sesion, "Ana", "cajero", "1111")
    for _ in range(INTENTOS_MAXIMOS):
        with pytest.raises(ErrorUsuario, match="incorrecto"):
            autenticar(sesion, u.id, "0000", bloqueos)
    with pytest.raises(ErrorUsuario, match="Espera"):
        autenticar(sesion, u.id, "1111", bloqueos)  # ni con el PIN correcto
    reloj[0] += 301
    assert autenticar(sesion, u.id, "1111", bloqueos).id == u.id


def test_dueno_por_pin(sesion):
    b = Bloqueos()
    crear_usuario(sesion, "Ana", "cajero", "1111")
    d = crear_usuario(sesion, "Dueño", "dueno", "2222")
    assert dueno_por_pin(sesion, "2222", b).id == d.id
    with pytest.raises(ErrorUsuario):
        dueno_por_pin(sesion, "1111", b)  # el PIN del cajero no autoriza


# --- Rutas ---


def test_sin_usuarios_lleva_a_configuracion_inicial(anonimo):
    r = anonimo.get("/caja", follow_redirects=True)
    assert "Configuración inicial" in r.text
    r = anonimo.post(
        "/configuracion-inicial",
        data={"nombre": "Dueño", "pin": "4321", "pin2": "4321"},
        follow_redirects=True,
    )
    assert "Bienvenido" in r.text
    # Ya no se puede volver a usar.
    r = anonimo.get("/configuracion-inicial", follow_redirects=False)
    assert r.status_code == 303


def test_paginas_protegidas_redirigen_a_entrar(anonimo, usuarios):
    for ruta in ("/caja", "/ventas", "/catalogo", "/usuarios", "/"):
        r = anonimo.get(ruta, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/entrar"), ruta
    assert anonimo.get("/api/productos").status_code == 401


def test_entrar_pin_incorrecto(anonimo, usuarios):
    r = anonimo.post("/entrar", data={"usuario_id": usuarios["dueno"], "pin": "0000"})
    assert r.status_code == 401 and "PIN incorrecto" in r.text


def test_entrar_redirige_solo_a_rutas_locales(anonimo, usuarios):
    datos = {"usuario_id": usuarios["dueno"], "pin": PIN_DUENO}
    r = anonimo.post(
        "/entrar", data={**datos, "siguiente": "https://otro.sitio/"}, follow_redirects=False
    )
    assert r.headers["location"] == "/caja"
    r = anonimo.post("/entrar", data={**datos, "siguiente": "/ventas"}, follow_redirects=False)
    assert r.headers["location"] == "/ventas"


def test_salir(cliente):
    cliente.post("/salir")
    assert cliente.get("/caja", follow_redirects=False).status_code == 303


def test_cajero_no_edita_catalogo_ni_usuarios(cajero):
    assert cajero.get("/catalogo").status_code == 200
    assert cajero.get("/catalogo/nuevo").status_code == 403
    assert cajero.get("/catalogo/importar").status_code == 403
    assert cajero.get("/usuarios").status_code == 403
    r = cajero.post("/api/productos", json={})
    assert r.status_code == 403
    assert "Editar" not in cajero.get("/catalogo").text


def test_dueno_administra_usuarios(cliente):
    r = cliente.post(
        "/usuarios", data={"nombre": "Beto", "rol": "cajero", "pin": "9999"}, follow_redirects=True
    )
    assert "Beto" in r.text and "creado" in r.text


def test_usuario_desactivado_pierde_la_sesion(app, cliente, cajero, usuarios):
    cliente.post(f"/usuarios/{usuarios['cajero']}/activo", data={"activo": "0"})
    assert cajero.get("/caja", follow_redirects=False).status_code == 303


def test_cajero_entra_con_su_pin(anonimo, usuarios):
    r = anonimo.post(
        "/entrar", data={"usuario_id": usuarios["cajero"], "pin": PIN_CAJERO}, follow_redirects=True
    )
    assert "Cajera" in r.text and "Cajero" in r.text
