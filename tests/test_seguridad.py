"""Fase 13: toda ruta pide sesión, matriz de permisos del cajero y cabeceras de seguridad."""

import re

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from pos.config import Ajustes
from pos.main import crear_app
from tests.conftest import LAPTOP

# Lo único que responde sin sesión.
PUBLICAS = {
    ("GET", "/salud"),
    ("GET", "/entrar"),
    ("POST", "/entrar"),
    ("GET", "/configuracion-inicial"),
    ("POST", "/configuracion-inicial"),
    ("GET", "/m/entrar"),
    ("POST", "/m/entrar"),
    ("POST", "/salir"),
    ("GET", "/m/sin-conexion"),
    ("GET", "/manifest.webmanifest"),
    ("GET", "/sw.js"),
}

# Lo que puede hacer un cajero. Todo lo demás es solo del dueño (403).
# Si agregas una ruta, decide aquí si el cajero la puede usar.
CAJERO = {
    ("GET", "/"),
    ("GET", "/caja"),
    ("POST", "/caja/agregar"),
    ("POST", "/caja/producto/{producto_id}"),
    ("POST", "/caja/linea/{linea_id}/cantidad"),
    ("POST", "/caja/linea/{linea_id}/quitar"),
    ("POST", "/caja/vaciar"),
    ("POST", "/caja/espera"),
    ("POST", "/caja/recuperar/{venta_id}"),
    ("GET", "/caja/cobrar"),
    ("POST", "/caja/cobrar"),
    ("GET", "/caja/bascula"),
    ("GET", "/ventas"),
    ("GET", "/ventas/{venta_id}"),
    ("POST", "/ventas/{venta_id}/cancelar"),  # con PIN del dueño
    ("GET", "/fiado"),
    ("GET", "/fiado/{cliente_id}"),
    ("POST", "/fiado/{cliente_id}/abono"),
    ("POST", "/fiado/abonos/{abono_id}/anular"),  # con PIN del dueño
    ("GET", "/asistente"),
    ("POST", "/asistente"),
    ("POST", "/asistente/agregar"),
    ("GET", "/catalogo"),
    ("GET", "/catalogo/plantilla.csv"),
    ("GET", "/api/productos"),
    ("GET", "/api/productos/codigo/{codigo}"),
    ("GET", "/inventario"),
    ("GET", "/inventario/{producto_id}"),
    ("POST", "/inventario/{producto_id}/merma"),
    ("GET", "/turno"),
    ("POST", "/turno/abrir"),
    ("POST", "/turno/movimiento"),
    ("POST", "/turno/cerrar"),
    ("GET", "/turnos/{turno_id}"),  # solo el corte que él mismo cerró
    ("GET", "/incidencias/nueva"),  # reportar problemas (fase 14)
    ("POST", "/incidencias"),
    ("POST", "/ventas/{venta_id}/imprimir"),  # impresión y reimpresión (fase 15)
    # POST /turnos/{turno_id}/imprimir también se le permite, pero solo con el corte que él
    # cerró (igual que el GET); aquí sale 403 porque el turno 1 sigue abierto cuando se prueba.
    # Lo cubre test_impresora.test_imprimir_corte_y_permisos.
    ("POST", "/fiado/{cliente_id}/imprimir"),
}


def rutas(app) -> list[tuple[str, str]]:
    """(método, ruta) de todas las rutas de la API, incluidas las de los routers."""
    vistas = []
    for r in app.router.routes:
        if isinstance(r, APIRoute):
            vistas.append(r)
        elif hasattr(r, "effective_route_contexts"):
            vistas += [
                c.original_route
                for c in r.effective_route_contexts()
                if isinstance(c.original_route, APIRoute)
            ]
    return sorted({(m, r.path) for r in vistas for m in r.methods - {"HEAD"}})


def _url(ruta: str) -> str:
    return re.sub(r"\{[^}]+\}", "1", ruta)


def test_toda_ruta_pide_sesion(app, usuarios, anonimo):
    for metodo, ruta in rutas(app):
        if (metodo, ruta) in PUBLICAS:
            continue
        r = anonimo.request(metodo, _url(ruta), follow_redirects=False)
        if ruta.startswith("/api/"):
            assert r.status_code == 401, (metodo, ruta, r.status_code)
        else:
            assert r.status_code == 303, (metodo, ruta, r.status_code)
            assert "entrar" in r.headers["location"], (metodo, ruta)


def test_matriz_del_cajero(app, cajero):
    permitidas = set()
    for metodo, ruta in rutas(app):
        if (metodo, ruta) in PUBLICAS:
            continue
        r = cajero.request(metodo, _url(ruta), follow_redirects=False)
        if r.status_code != 403:
            permitidas.add((metodo, ruta))
    assert permitidas == CAJERO


def test_cabeceras_de_seguridad(cliente):
    r = cliente.get("/caja")
    assert r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    assert r.headers["Cache-Control"] == "no-store"
    # Lo que el celular guarda sin conexión sí se puede guardar.
    assert cliente.get("/sw.js").headers["Cache-Control"] == "no-cache"
    assert "no-store" not in cliente.get("/static/icono-192.png").headers.get("Cache-Control", "")


def test_sin_dependencias_externas_en_plantillas():
    """La CSP solo permite la propia app: ninguna plantilla carga nada de internet."""
    from pathlib import Path

    raiz = Path(__file__).resolve().parents[1] / "src" / "pos" / "web" / "templates"
    for p in raiz.rglob("*.html"):
        texto = p.read_text(encoding="utf-8")
        assert not re.search(r"(src|href)=\"https?://", texto), p


def test_docs_solo_en_desarrollo(tmp_path, alembic_cfg):
    prod = crear_app(
        Ajustes(
            data_dir=tmp_path / "prod",
            entorno="prod",
            ollama_url="http://127.0.0.1:9",
            _env_file=None,
        )
    )
    with TestClient(prod, client=LAPTOP) as c:
        assert c.get("/docs").status_code in (303, 404)
        assert c.get("/openapi.json").status_code in (303, 404)
    prod.state.engine.dispose()


def test_cookie_segura_con_https(tmp_path, alembic_cfg):
    from alembic import command

    a = Ajustes(
        data_dir=tmp_path / "datos",
        entorno="prod",
        cookie_segura=True,
        ollama_url="http://127.0.0.1:9",
        _env_file=None,
    )
    command.upgrade(alembic_cfg, "head")
    app = crear_app(a)
    with TestClient(app, base_url="https://testserver", client=LAPTOP) as c:
        r = c.post(
            "/configuracion-inicial",
            data={"nombre": "Dueño", "pin": "1234", "pin2": "1234"},
            follow_redirects=False,
        )
        assert "secure" in r.headers["set-cookie"].lower()
    app.state.engine.dispose()
