def test_salud_es_publica_y_reporta_wal_fk_y_migracion(anonimo, alembic_cfg):
    from alembic.script import ScriptDirectory

    cabeza = ScriptDirectory.from_config(alembic_cfg).get_current_head()
    r = anonimo.get("/salud")
    assert r.status_code == 200
    datos = r.json()
    assert datos["estado"] == "ok"
    assert datos["journal_mode"] == "wal"
    assert datos["foreign_keys"] == "1"
    assert datos["migracion"] == cabeza


def test_inicio_renderiza_html(cliente):
    r = cliente.get("/")
    assert r.status_code == 200
    assert "POS Miscelánea" in r.text
    assert "wal" in r.text
