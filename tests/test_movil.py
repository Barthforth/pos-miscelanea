import pytest
from fastapi.testclient import TestClient
from starlette.routing import Route

from pos.catalogo import ProductoEntrada, crear_producto
from pos.modelos import Usuario
from pos.red import es_local, permitido_remoto
from pos.usuarios import (
    Bloqueos,
    ErrorUsuario,
    autenticar_movil,
    poner_contrasena,
    quitar_contrasena,
)
from pos.ventas import agregar_producto, cobrar, venta_abierta
from tests.conftest import CELULAR, LAPTOP

CONTRASENA = "tiendita-de-prueba"


# --- Reglas -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("host", "esperado"),
    [
        ("127.0.0.1", True),
        ("::1", True),
        ("::ffff:127.0.0.1", True),
        ("192.168.1.50", False),
        ("10.0.0.2", False),
        ("testclient", False),
        ("", False),
        (None, False),
    ],
)
def test_es_local(host, esperado):
    assert es_local(host) is esperado


@pytest.mark.parametrize(
    ("metodo", "ruta", "esperado"),
    [
        ("GET", "/m", True),
        ("GET", "/m/ventas/3", True),
        ("GET", "/static/icono-192.png", True),
        ("GET", "/manifest.webmanifest", True),
        ("GET", "/sw.js", True),
        ("POST", "/m/entrar", True),
        ("POST", "/salir", True),
        ("GET", "/mermas", False),  # empieza con «/m» pero no es la sección móvil
        ("GET", "/caja", False),
        ("GET", "/entrar", False),
        ("POST", "/entrar", False),
        ("POST", "/m/ventas", False),
        ("POST", "/configuracion-inicial", False),
        ("DELETE", "/m", False),
    ],
)
def test_permitido_remoto(metodo, ruta, esperado):
    assert permitido_remoto(metodo, ruta) is esperado


def test_seccion_movil_sin_escrituras(app):
    """La sección móvil es de solo lectura: el único POST es entrar."""
    for r in app.routes:
        if isinstance(r, Route) and (r.path == "/m" or r.path.startswith("/m/")):
            if r.path == "/m/entrar":
                continue
            assert r.methods <= {"GET", "HEAD"}, r.path


def test_contrasena_reglas(sesion):
    from pos.usuarios import crear_usuario

    dueno = crear_usuario(sesion, "Ana", "dueno", "1234")
    cajero = crear_usuario(sesion, "Beto", "cajero", "5678")
    with pytest.raises(ErrorUsuario, match="solo para dueños"):
        poner_contrasena(sesion, cajero, CONTRASENA, CONTRASENA)
    with pytest.raises(ErrorUsuario, match="no coinciden"):
        poner_contrasena(sesion, dueno, CONTRASENA, CONTRASENA + "x")
    with pytest.raises(ErrorUsuario, match="de 10 a 128"):
        poner_contrasena(sesion, dueno, "corta", "corta")
    with pytest.raises(ErrorUsuario, match="solo números"):
        poner_contrasena(sesion, dueno, "1234567890", "1234567890")
    assert not dueno.acceso_movil
    poner_contrasena(sesion, dueno, CONTRASENA, CONTRASENA)
    assert dueno.acceso_movil and CONTRASENA not in dueno.contrasena_hash

    b = Bloqueos()
    assert autenticar_movil(sesion, "  ana ", CONTRASENA, b).id == dueno.id
    for nombre, clave in [("Ana", "otra-cosa-123"), ("Nadie", CONTRASENA), ("Beto", "5678")]:
        with pytest.raises(ErrorUsuario, match="Usuario o contraseña incorrectos"):
            autenticar_movil(sesion, nombre, clave, b)
    # Bloqueo tras 5 intentos (comparte el contador con el PIN).
    for _ in range(4):
        with pytest.raises(ErrorUsuario):
            autenticar_movil(sesion, "Ana", "mal-mal-mal", b)
    with pytest.raises(ErrorUsuario, match="Demasiados intentos"):
        autenticar_movil(sesion, "Ana", CONTRASENA, b)

    quitar_contrasena(sesion, dueno)
    with pytest.raises(ErrorUsuario, match="incorrectos"):
        autenticar_movil(sesion, "Ana", CONTRASENA, Bloqueos())


# --- Pantallas ----------------------------------------------------------------------------


def _datos(app, usuarios) -> int:
    """Contraseña para el dueño y una venta de hoy. Devuelve el id de la venta."""
    with app.state.sesiones() as s:
        poner_contrasena(s, s.get(Usuario, usuarios["dueno"]), CONTRASENA, CONTRASENA)
        p = crear_producto(
            s,
            ProductoEntrada.model_validate(
                {
                    "nombre": "Refresco cola 600 ml",
                    "codigo_interno": "REF",
                    "unidad_venta": "pieza",
                    "precio": "18.00",
                    "tasa_iva": "16",
                }
            ),
        )
        p.minimo_milesimas = 5_000  # existencia 0 - 2 = -2 <= 5: por acabarse
        v = venta_abierta(s, s.get(Usuario, usuarios["dueno"]))
        agregar_producto(s, v, p, "2")
        cobrar(s, v, efectivo_recibido=5_000)
        s.commit()
        return v.id


def _celular(app, nombre="Dueño", contrasena=CONTRASENA) -> TestClient:
    c = TestClient(app, client=CELULAR)
    r = c.post(
        "/m/entrar", data={"nombre": nombre, "contrasena": contrasena}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"] == "/m", r.text
    return c


def test_celular_sin_sesion(app, usuarios):
    c = TestClient(app, client=CELULAR)
    r = c.get("/m", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/m/entrar")
    # Lo que no es la sección móvil lleva a /m (y de ahí a entrar con contraseña).
    for ruta in ["/", "/caja", "/entrar", "/reportes/ventas", "/configuracion-inicial"]:
        r = c.get(ruta, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/m", ruta
    # El PIN no sirve desde el celular.
    r = c.post("/entrar", data={"usuario_id": usuarios["dueno"], "pin": "1234"})
    assert r.status_code == 403 and "solo se puede consultar" in r.text
    # PWA: accesible sin sesión.
    assert c.get("/m/sin-conexion").status_code == 200
    m = c.get("/manifest.webmanifest")
    assert m.headers["content-type"].startswith("application/manifest+json")
    assert m.json()["start_url"] == "/m"
    assert "sin-conexion" in c.get("/sw.js").text
    assert c.get("/static/icono-192.png").content.startswith(b"\x89PNG")


def test_celular_consulta(app, usuarios):
    venta_id = _datos(app, usuarios)
    r = TestClient(app, client=CELULAR).post(
        "/m/entrar", data={"nombre": "Dueño", "contrasena": "no-es-esta-123"}
    )
    assert r.status_code == 401 and "incorrectos" in r.text

    c = _celular(app, nombre="dueño")
    r = c.get("/m")
    assert "Vendido hoy" in r.text and "$36.00" in r.text and "Turno abierto" in r.text
    assert "1 producto(s) por acabarse" in r.text

    r = c.get("/m/ventas")
    assert f"#{venta_id}" in r.text and "$36.00" in r.text
    r = c.get(f"/m/ventas/{venta_id}")
    assert "Refresco cola 600 ml" in r.text and "Pendiente de factura global" in r.text
    assert c.get("/m/ventas/999").status_code == 404
    assert c.get("/m/ventas?dia=mal").status_code == 200

    r = c.get("/m/inventario")
    assert "Refresco cola 600 ml" in r.text and "negativo" in r.text and "-2 pz" in r.text
    assert "Sin resultados" in c.get("/m/inventario?q=zzz").text

    r = c.get("/m/reportes")
    assert "Más vendidos" in r.text and "$36.00" in r.text
    assert "anterior a la inicial" in c.get("/m/reportes?desde=2026-12-05&hasta=2026-12-01").text

    # Solo lectura: nada fuera de /m, ningún POST que cambie datos.
    assert c.get("/caja", follow_redirects=False).headers["location"] == "/m"
    assert c.post(f"/ventas/{venta_id}/cancelar", data={"pin": "1234"}).status_code == 403
    assert c.post("/usuarios", data={"nombre": "X", "rol": "dueno", "pin": "1111"}).status_code == (
        403
    )

    r = c.post("/salir", follow_redirects=False)
    assert r.headers["location"] == "/m/entrar"
    assert c.get("/m", follow_redirects=False).status_code == 303


def test_cookie_de_la_caja_no_sirve_en_el_celular(app, usuarios, cliente):
    """Una sesión abierta con PIN en la laptop no entra a /m desde otra IP."""
    _datos(app, usuarios)
    c = TestClient(app, client=CELULAR, cookies=dict(cliente.cookies))
    r = c.get("/m", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/m/entrar")


def test_en_la_laptop(app, usuarios, cliente, cajero):
    _datos(app, usuarios)
    # El dueño puede ver la vista móvil en la laptop (sesión con PIN).
    assert "Vendido hoy" in cliente.get("/m").text
    assert cajero.get("/m").status_code == 403

    r = cliente.get("/usuarios")
    assert "Acceso desde el celular" in r.text and "con acceso" in r.text
    r = cliente.post(
        f"/usuarios/{usuarios['cajero']}/contrasena",
        data={"contrasena": CONTRASENA, "contrasena2": CONTRASENA},
    )
    assert "solo para dueños" in r.text
    r = cliente.post(f"/usuarios/{usuarios['dueno']}/contrasena", data={"quitar": "1"})
    assert "ya no puede entrar desde el celular" in r.text
    r = TestClient(app, client=CELULAR).post(
        "/m/entrar", data={"nombre": "Dueño", "contrasena": CONTRASENA}
    )
    assert r.status_code == 401
    r = cliente.post(
        f"/usuarios/{usuarios['dueno']}/contrasena",
        data={"contrasena": "nueva-clave-456", "contrasena2": "nueva-clave-456"},
    )
    assert "guardada" in r.text
    _celular(app, contrasena="nueva-clave-456")


def test_laptop_sin_cambios(anonimo):
    # En la laptop, sin sesión, se sigue entrando con PIN.
    r = anonimo.get("/caja", follow_redirects=False)
    assert r.headers["location"].startswith("/entrar") or r.headers["location"].startswith(
        "/configuracion-inicial"
    )
    assert LAPTOP[0] == "127.0.0.1"


def test_avisa_si_el_pos_no_escucha_en_la_red(cliente, monkeypatch):
    import socket

    import pos.rutas_usuarios as ru
    from pos.red import escucha_en_red

    monkeypatch.setattr(ru, "ips_de_la_red", lambda: ["192.168.1.50", "172.27.80.1"])
    monkeypatch.setattr(ru, "escucha_en_red", lambda ip, puerto: False)
    r = cliente.get("/usuarios")
    assert "el celular no puede entrar" in r.text and "--host 0.0.0.0" in r.text
    assert "http://192.168.1.50" in r.text and "redes virtuales" in r.text
    monkeypatch.setattr(ru, "escucha_en_red", lambda ip, puerto: True)
    assert "el celular no puede entrar" not in cliente.get("/usuarios").text

    servidor = socket.create_server(("127.0.0.1", 0))
    puerto = servidor.getsockname()[1]
    assert escucha_en_red("127.0.0.1", puerto)
    servidor.close()
    assert not escucha_en_red("127.0.0.1", puerto)


# --- Menú ☰ -------------------------------------------------------------------------------


def test_menu_del_celular(app, usuarios, cliente):
    _datos(app, usuarios)
    c = _celular(app)
    for ruta, nombre in [("/m", "Hoy"), ("/m/ventas", "Ventas"), ("/m/inventario", "Inventario")]:
        r = c.get(ruta)
        assert 'class="menu"' in r.text and 'aria-label="Menú"' in r.text
        assert f'<a href="{ruta}" aria-current="page">{nombre}' in r.text
        # Desde el celular no se ofrece nada que no pueda abrir.
        assert "Volver a la caja" not in r.text and 'href="/catalogo"' not in r.text
    assert "Volver a la caja" in cliente.get("/m").text  # el dueño, en la laptop
    anonimo = TestClient(app, client=CELULAR).get("/m/entrar").text
    assert 'class="menu"' not in anonimo
