"""Fase 13: respaldos consistentes, verificados, con retención y prueba de restauración."""

import sqlite3
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from pos import respaldo as rs
from pos.modelos import Bitacora

AHORA = datetime(2026, 12, 5, 23, 30)


def test_crear_y_probar(ajustes, sesion, alembic_cfg):
    from alembic.script import ScriptDirectory

    cabeza = ScriptDirectory.from_config(alembic_cfg).get_current_head()
    r = rs.crear(ajustes.ruta_db, ajustes.carpeta_respaldos, AHORA)
    assert r.ruta.name == "pos-20261205-233000.db"
    assert r.ruta.parent == ajustes.data_dir / "respaldos"
    prueba = rs.probar(r.ruta)
    assert prueba.ok and prueba.migracion == cabeza and prueba.tablas > 20
    assert rs.listar(ajustes.carpeta_respaldos)[0].ruta == r.ruta


def test_respaldo_con_la_base_en_uso(ajustes, sesion):
    """La copia es una foto coherente aunque haya una transacción a medias (modo WAL)."""
    sesion.execute(select(1))
    con = sqlite3.connect(ajustes.ruta_db)
    con.execute("BEGIN")
    con.execute("INSERT INTO categorias (nombre) VALUES ('a medias')")
    r = rs.crear(ajustes.ruta_db, ajustes.carpeta_respaldos, AHORA)
    con.rollback()
    con.close()
    copia = sqlite3.connect(r.ruta)
    assert (
        copia.execute("SELECT count(*) FROM categorias WHERE nombre='a medias'").fetchone()[0] == 0
    )
    copia.close()


def test_archivo_danado(tmp_path):
    malo = tmp_path / "pos-20261201-000000.db"
    malo.write_bytes(b"esto no es una base" * 100)
    assert not rs.probar(malo).ok
    vacia = tmp_path / "vacia.db"
    sqlite3.connect(vacia).close()
    p = rs.probar(vacia)
    assert not p.ok


def test_retencion_conserva_minimo(tmp_path):
    for dias in range(40):
        (tmp_path / f"pos-{(AHORA - timedelta(days=dias)):%Y%m%d-%H%M%S}.db").write_bytes(b"x")
    (tmp_path / "otro-archivo.db").write_bytes(b"x")
    borrados = rs.limpiar(tmp_path, AHORA)
    assert len(borrados) == 9  # los de 31 a 39 días
    assert len(rs.listar(tmp_path)) == 31
    assert (tmp_path / "otro-archivo.db").exists()
    # Si la laptop estuvo apagada mucho tiempo, quedan al menos los 7 más recientes.
    viejos = tmp_path / "viejos"
    viejos.mkdir()
    for dias in range(100, 110):
        (viejos / f"pos-{(AHORA - timedelta(days=dias)):%Y%m%d-%H%M%S}.db").write_bytes(b"x")
    rs.limpiar(viejos, AHORA)
    assert len(rs.listar(viejos)) == 7


def test_copia_extra_y_usb_desconectada(ajustes, sesion, tmp_path):
    ajustes.respaldo_extra = tmp_path / "usb"
    res = rs.respaldar(ajustes, AHORA)
    assert (tmp_path / "usb" / res.respaldo.nombre).exists() and res.aviso_extra is None
    archivo = tmp_path / "no-es-carpeta"
    archivo.write_text("x")
    ajustes.respaldo_extra = archivo / "usb"
    res = rs.respaldar(ajustes, AHORA + timedelta(minutes=1))
    assert res.respaldo.ruta.exists() and res.aviso_extra


def test_restaurar_guarda_la_base_anterior(ajustes, sesion):
    r = rs.crear(ajustes.ruta_db, ajustes.carpeta_respaldos, AHORA)
    sesion.execute(select(1))
    con = sqlite3.connect(ajustes.ruta_db)
    con.execute("INSERT INTO categorias (nombre) VALUES ('después del respaldo')")
    con.commit()
    con.close()
    sesion.close()
    sesion.get_bind().dispose()
    resguardo = rs.restaurar(r.ruta, ajustes.ruta_db, ajustes.carpeta_respaldos, AHORA)
    con = sqlite3.connect(ajustes.ruta_db)
    assert (
        con.execute("SELECT count(*) FROM categorias WHERE nombre LIKE 'después%'").fetchone()[0]
        == 0
    )
    con.close()
    con = sqlite3.connect(resguardo)
    assert (
        con.execute("SELECT count(*) FROM categorias WHERE nombre LIKE 'después%'").fetchone()[0]
        == 1
    )
    con.close()


def test_no_restaura_un_respaldo_danado(ajustes, sesion, tmp_path):
    malo = tmp_path / "malo.db"
    malo.write_bytes(b"x" * 4096)
    with pytest.raises(rs.ErrorRespaldo):
        rs.restaurar(malo, ajustes.ruta_db, ajustes.carpeta_respaldos, AHORA)


def test_cli_crear_anota_en_bitacora(ajustes, sesion, monkeypatch, capsys):
    monkeypatch.setenv("POS_DATA_DIR", str(ajustes.data_dir))
    assert rs.main(["crear"]) == 0
    assert "Respaldo listo" in capsys.readouterr().out
    assert rs.main(["probar"]) == 0
    assert rs.main(["restaurar", "x.db"]) == 2  # sin --si no hace nada
    sesion.expire_all()
    b = sesion.scalars(select(Bitacora).order_by(Bitacora.id.desc())).first()
    assert (b.accion, b.resultado, b.usuario_id) == ("respaldo.diario", "ok", None)


def test_pantalla(app, cliente, cajero):
    r = cliente.get("/")
    assert "Todavía no hay ningún respaldo" in r.text
    r = cliente.post("/respaldos/crear")
    assert "Respaldo listo" in r.text and "verificado" in r.text
    assert "Todavía no hay ningún respaldo" not in cliente.get("/").text
    nombre = rs.listar(app.state.ajustes.carpeta_respaldos)[0].nombre
    r = cliente.post("/respaldos/probar", data={"archivo": nombre})
    assert "Se puede restaurar" in r.text
    # Solo nombres de la lista: nada de rutas escritas a mano.
    r = cliente.post("/respaldos/probar", data={"archivo": "../pos.db"})
    assert "Ese respaldo no existe" in r.text
    assert cajero.get("/respaldos", follow_redirects=False).status_code == 403
    assert cajero.post("/respaldos/crear", follow_redirects=False).status_code == 403
