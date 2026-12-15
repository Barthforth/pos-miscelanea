from alembic import command
from sqlalchemy import inspect

from pos.db import crear_engine


def test_upgrade_y_downgrade_completos(ajustes, alembic_cfg):
    command.upgrade(alembic_cfg, "head")
    engine = crear_engine(ajustes.url_db)
    assert "configuracion" in inspect(engine).get_table_names()
    engine.dispose()

    command.downgrade(alembic_cfg, "base")
    engine = crear_engine(ajustes.url_db)
    assert "configuracion" not in inspect(engine).get_table_names()
    engine.dispose()

    # Y se puede volver a subir (las migraciones son repetibles).
    command.upgrade(alembic_cfg, "head")


def test_una_sola_cabeza(alembic_cfg):
    from alembic.script import ScriptDirectory

    assert len(ScriptDirectory.from_config(alembic_cfg).get_heads()) == 1
