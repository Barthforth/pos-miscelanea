"""Fase 13: bitácora de acciones (de solo agregar)."""

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DatabaseError

from pos.bitacora import ACCIONES, registrar
from pos.modelos import Bitacora
from tests.conftest import PIN_CAJERO
from tests.test_seguridad import rutas


def _renglones(app) -> list[Bitacora]:
    with app.state.sesiones() as s:
        res = list(s.scalars(select(Bitacora).order_by(Bitacora.id)))
        for b in res:
            s.expunge(b)
        return res


def test_toda_ruta_post_esta_descrita(app):
    """Cada acción nueva debe decidir si se registra y cómo se llama."""
    post = {(m, r) for m, r in rutas(app) if m == "POST"}
    faltan = post - set(ACCIONES)
    assert not faltan, f"Agrega a pos.bitacora.ACCIONES: {sorted(faltan)}"
    declaradas = {(m, r) for m, r in rutas(app)}
    sobran = set(ACCIONES) - declaradas
    assert not sobran, f"Rutas que ya no existen en ACCIONES: {sorted(sobran)}"


def test_no_se_puede_modificar_ni_borrar(sesion):
    registrar(sesion, "prueba", "Prueba", detalle="original")
    sesion.commit()
    with pytest.raises(DatabaseError, match="no se puede modificar"):
        sesion.execute(text("UPDATE bitacora SET detalle = 'cambiado'"))
    sesion.rollback()
    with pytest.raises(DatabaseError, match="no se puede borrar"):
        sesion.execute(text("DELETE FROM bitacora"))
    sesion.rollback()
    assert sesion.scalar(select(Bitacora.detalle)) == "original"


def test_entradas_y_fallos_sin_guardar_el_pin(app, usuarios, anonimo):
    r = anonimo.post("/entrar", data={"usuario_id": usuarios["cajero"], "pin": "9999"})
    assert r.status_code == 401
    anonimo.post("/entrar", data={"usuario_id": usuarios["cajero"], "pin": PIN_CAJERO})
    fallo, ok = _renglones(app)[-2:]
    assert (fallo.accion, fallo.resultado, fallo.usuario_id) == (
        "acceso.entrar",
        "rechazado",
        usuarios["cajero"],
    )
    assert "PIN incorrecto" in fallo.detalle
    assert (ok.accion, ok.resultado, ok.usuario_id) == ("acceso.entrar", "ok", usuarios["cajero"])
    assert ok.ip == "127.0.0.1"
    todo = " ".join(f"{b.detalle} {b.ruta}" for b in _renglones(app))
    assert "9999" not in todo and PIN_CAJERO not in todo


def test_accion_con_el_aviso_como_detalle(app, cliente, usuarios):
    cliente.post("/fiado/clientes", data={"nombre": "Doña Lupe", "limite": "100"})
    b = _renglones(app)[-1]
    assert b.accion == "fiado.cliente"
    assert b.descripcion == "Alta de cliente de fiado"
    assert b.usuario_id == usuarios["dueno"]
    assert "Doña Lupe" in b.detalle and b.resultado == "ok"


def test_rechazos(app, cajero, cliente, usuarios):
    # Un cajero intentando algo del dueño.
    cajero.post("/usuarios", data={"nombre": "X", "rol": "dueno", "pin": "1111"})
    b = _renglones(app)[-1]
    assert (b.accion, b.resultado, b.usuario_id) == (
        "usuarios.crear",
        "rechazado",
        usuarios["cajero"],
    )
    # Un aviso de error también cuenta como rechazo (la acción no se hizo).
    cliente.post("/fiado/clientes", data={"nombre": "", "limite": "100"})
    assert _renglones(app)[-1].resultado == "rechazado"


def test_rutina_de_caja_no_se_registra(app, cajero):
    antes = len(_renglones(app))
    cajero.post("/caja/agregar", data={"codigo": "nada"})
    assert len(_renglones(app)) == antes


def test_pantalla_solo_dueno_y_filtros(app, cliente, cajero):
    cliente.post("/fiado/clientes", data={"nombre": "Don Beto", "limite": "50"})
    assert cajero.get("/bitacora", follow_redirects=False).status_code == 403
    r = cliente.get("/bitacora")
    assert "Alta de cliente de fiado" in r.text and "Don Beto" in r.text
    r = cliente.get("/bitacora", params={"q": "beto"})
    assert "Don Beto" in r.text and "Entrada con PIN" not in r.text
    r = cliente.get("/bitacora", params={"rechazos": "1"})
    assert "Don Beto" not in r.text


def test_intento_fallido_con_otra_sesion_abierta(app, cliente, usuarios):
    """Si el navegador ya traía la sesión del dueño, el fallo queda a nombre de quien lo intentó."""
    cliente.post("/entrar", data={"usuario_id": usuarios["cajero"], "pin": "0000"})
    b = _renglones(app)[-1]
    assert (b.accion, b.resultado, b.usuario_id) == (
        "acceso.entrar",
        "rechazado",
        usuarios["cajero"],
    )
