"""Menú ☰ de la caja: opciones por rol, página activa y enlaces que sí existen."""

import pytest

from pos.menu import MENU, ruta_activa


@pytest.mark.parametrize(
    ("ruta", "esperada"),
    [
        ("/caja", "/caja"),
        ("/caja/cobrar", "/caja"),
        ("/catalogo/importar", "/catalogo/importar"),
        ("/catalogo/3/editar", "/catalogo"),
        ("/fiscal/global/1", "/fiscal/global"),
        ("/fiscal/isr", "/fiscal"),
        ("/turnos/2", None),
        ("/mermas", None),
        ("/incidencias/nueva", None),
    ],
)
def test_ruta_activa(ruta, esperada):
    assert ruta_activa(ruta) == esperada


def test_dueno_ve_todo_y_los_enlaces_abren(cliente):
    html = cliente.get("/catalogo").text
    for _, opciones in MENU:
        for o in opciones:
            assert f'<a href="{o.ruta}"' in html, o.ruta
            assert cliente.get(o.ruta).status_code == 200, o.ruta
    assert '<a href="/catalogo" aria-current="page">' in html
    assert '<a href="/caja" aria-current="page">' not in html
    assert "/incidencias/nueva?pantalla=/catalogo" in html


def test_cajero_solo_ve_lo_suyo(cajero):
    html = cajero.get("/turno").text
    for _, opciones in MENU:
        for o in opciones:
            assert (f'<a href="{o.ruta}"' in html) is (not o.solo_dueno), o.ruta


def test_sin_sesion_no_hay_menu(anonimo):
    html = anonimo.get("/entrar").text
    assert 'class="menu"' not in html
