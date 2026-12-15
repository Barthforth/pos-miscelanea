from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from pos.config import Ajustes
from pos.db import crear_engine, crear_fabrica_sesiones
from pos.main import crear_app
from pos.usuarios import crear_usuario

RAIZ = Path(__file__).resolve().parents[1]

PIN_DUENO = "1234"
PIN_CAJERO = "5678"

# Los clientes de prueba se conectan como la propia laptop; CELULAR simula el Wi-Fi.
LAPTOP = ("127.0.0.1", 50000)
CELULAR = ("192.168.1.50", 50000)


@pytest.fixture
def ajustes(tmp_path: Path) -> Ajustes:
    # Ollama en un puerto cerrado: los tests nunca dependen del modelo real.
    return Ajustes(
        data_dir=tmp_path / "datos",
        entorno="dev",
        ollama_url="http://127.0.0.1:9",
        _env_file=None,
    )


@pytest.fixture
def alembic_cfg(ajustes: Ajustes) -> Config:
    ajustes.data_dir.mkdir(parents=True, exist_ok=True)
    cfg = Config(str(RAIZ / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", ajustes.url_db)
    return cfg


@pytest.fixture
def sesion(ajustes: Ajustes, alembic_cfg: Config):
    command.upgrade(alembic_cfg, "head")
    engine = crear_engine(ajustes.url_db)
    with crear_fabrica_sesiones(engine)() as s:
        yield s
    engine.dispose()


@pytest.fixture
def app(ajustes: Ajustes, alembic_cfg: Config):
    command.upgrade(alembic_cfg, "head")
    app = crear_app(ajustes)
    yield app
    app.state.engine.dispose()


@pytest.fixture
def usuarios(app) -> dict[str, int]:
    """Crea un dueño y un cajero; devuelve sus ids."""
    with app.state.sesiones() as s:
        dueno = crear_usuario(s, "Dueño", "dueno", PIN_DUENO)
        cajero = crear_usuario(s, "Cajera", "cajero", PIN_CAJERO)
        s.commit()
        return {"dueno": dueno.id, "cajero": cajero.id}


def _entrar(app, usuario_id: int, pin: str) -> TestClient:
    c = TestClient(app, client=LAPTOP)
    r = c.post("/entrar", data={"usuario_id": usuario_id, "pin": pin}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return c


@pytest.fixture
def anonimo(app):
    with TestClient(app, client=LAPTOP) as c:
        yield c


@pytest.fixture
def cliente(app, usuarios):
    """Cliente con sesión de dueño."""
    with _entrar(app, usuarios["dueno"], PIN_DUENO) as c:
        yield c


@pytest.fixture
def cajero(app, usuarios):
    with _entrar(app, usuarios["cajero"], PIN_CAJERO) as c:
        yield c
