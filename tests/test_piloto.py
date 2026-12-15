"""Fase 14: piloto en paralelo (comparación diaria, incidencias, lista de arranque)."""

from datetime import date, datetime

import pytest
from sqlalchemy import select

from pos.catalogo import ProductoEntrada, crear_producto
from pos.fiado import crear_cliente, registrar_abono
from pos.modelos import Bitacora, Incidencia
from pos.piloto import (
    ErrorPiloto,
    Periodo,
    comparar_dia,
    fijar_periodo,
    lista_de_arranque,
    periodo,
    registrar_dia,
    reportar,
    resolver,
    resumir_piloto,
)
from pos.turnos import abrir_turno
from pos.usuarios import crear_usuario
from pos.ventas import agregar_producto, cobrar, venta_abierta

ZONA = "America/Mexico_City"
DIA = date(2026, 12, 1)
MEDIODIA_UTC = datetime(2026, 12, 1, 18, 0)  # 12:00 en Puebla


class SinBascula:
    configurada = False
    descripcion = "Sin báscula: el peso se captura a mano."


@pytest.fixture
def esc(sesion):
    d = crear_usuario(sesion, "Dueño", "dueno", "1111")
    ref = crear_producto(
        sesion,
        ProductoEntrada.model_validate(
            {
                "nombre": "Refresco",
                "codigo_interno": "REF",
                "unidad_venta": "pieza",
                "precio": "18.00",
                "tasa_iva": "16",
            }
        ),
    )
    abrir_turno(sesion, d, 50_000, ahora=MEDIODIA_UTC)
    return {"d": d, "ref": ref}


def vender(sesion, u, producto, n, **pago):
    v = venta_abierta(sesion, u)
    agregar_producto(sesion, v, producto, str(n))
    cobrar(sesion, v, ahora=MEDIODIA_UTC, **pago)
    return v


def test_periodo_y_validaciones(sesion, esc):
    with pytest.raises(ErrorPiloto, match="al menos 7"):
        fijar_periodo(sesion, DIA, date(2026, 12, 3))
    with pytest.raises(ErrorPiloto, match="antes del primero"):
        fijar_periodo(sesion, DIA, date(2026, 11, 20))
    p = fijar_periodo(sesion, DIA, date(2026, 12, 7))
    assert periodo(sesion) == p and p.activo(date(2026, 12, 4))
    assert len(p.dias(hasta=date(2026, 12, 3))) == 3
    assert Periodo(None, None).dias() == []


def test_comparacion_del_dia(sesion, esc):
    d, ref = esc["d"], esc["ref"]
    vender(sesion, d, ref, 2, efectivo_recibido=5_000)  # 36.00
    vender(sesion, d, ref, 1, tarjeta=1_800)  # 18.00
    lupe = crear_cliente(sesion, "Lupe", 100_000, None, None)
    v = venta_abierta(sesion, d)
    agregar_producto(sesion, v, ref, "1")
    cobrar(sesion, v, ahora=MEDIODIA_UTC, cliente=lupe, fiar=True)  # 18.00 fiado
    registrar_abono(sesion, lupe, d, 1_000, "tarjeta", None, ahora=MEDIODIA_UTC)
    dia = comparar_dia(sesion, DIA, ZONA)
    assert (dia.tickets, dia.pos_total, dia.pos_fiado) == (3, 7_200, 1_800)
    assert dia.pos_tarjeta == 2_800  # venta con tarjeta + abono con tarjeta
    assert dia.estado == "pendiente"

    registrar_dia(sesion, d, DIA, "72.50", "28", "", hoy=DIA)
    dia = comparar_dia(sesion, DIA, ZONA)
    assert (dia.dif_total, dia.dif_tarjeta, dia.estado) == (-50, 0, "cuadra")

    registrar_dia(sesion, d, DIA, "80", "28", "", hoy=DIA)
    assert comparar_dia(sesion, DIA, ZONA).estado == "revisar"
    registrar_dia(sesion, d, DIA, "80", "28", "Una bolsa de hielo no se pasó por el POS", hoy=DIA)
    assert comparar_dia(sesion, DIA, ZONA).estado == "explicado"


def test_registrar_dia_validaciones(sesion, esc):
    d = esc["d"]
    with pytest.raises(ErrorPiloto, match="todavía no pasa"):
        registrar_dia(sesion, d, date(2026, 12, 9), "10", "", "", hoy=DIA)
    with pytest.raises(ErrorPiloto, match="al menos"):
        registrar_dia(sesion, d, DIA, "", "", "  ", hoy=DIA)
    with pytest.raises(ErrorPiloto, match="punto decimal"):
        registrar_dia(sesion, d, DIA, "28,00", "", "", hoy=DIA)
    with pytest.raises(ErrorPiloto, match="negativo"):
        registrar_dia(sesion, d, DIA, "-5", "", "", hoy=DIA)


def test_incidencias(sesion, esc):
    d = esc["d"]
    with pytest.raises(ErrorPiloto):
        reportar(sesion, d, "mal", "bloquea", None)
    with pytest.raises(ErrorPiloto):
        reportar(sesion, d, "El lector no lee", "urgente", None)
    i = reportar(sesion, d, "El lector no leyó el jabón", "bloquea", "https://otro.sitio")
    assert i.pantalla is None and i.estado == "abierta"
    with pytest.raises(ErrorPiloto):
        resolver(sesion, d, i, "")
    resolver(sesion, d, i, "Se dio de alta el código")
    assert i.estado == "resuelta" and i.resuelta_por_id == d.id
    with pytest.raises(ErrorPiloto, match="ya está resuelta"):
        resolver(sesion, d, i, "otra vez")


def test_criterios_para_dejar_el_metodo_anterior(sesion, esc, ajustes):
    d, ref = esc["d"], esc["ref"]
    p = fijar_periodo(sesion, DIA, date(2026, 12, 7))
    vender(sesion, d, ref, 1, efectivo_recibido=1_800)
    hoy = date(2026, 12, 7)
    for i in range(7):
        dia = date(2026, 12, 1 + i)
        total = "18" if i == 0 else "0"
        registrar_dia(sesion, d, dia, total, "", "", hoy=hoy)
    res = resumir_piloto(sesion, p, hoy, ZONA, [])
    assert all(c.cumple for c in res.criterios) and res.listo

    reportar(sesion, d, "No abre la caja", "bloquea", "/caja")
    res = resumir_piloto(sesion, p, hoy, ZONA, [])
    assert not res.listo
    assert not res.criterios[2].cumple

    # Con la lista de arranque incompleta (tasas sin confirmar, sin respaldo) tampoco.
    arranque = lista_de_arranque(sesion, ajustes, SinBascula(), False, None, datetime(2026, 12, 7))
    estados = {r.nombre: r.estado for r in arranque}
    assert estados["Tasas de IVA confirmadas por el contador"] == "falta"
    assert estados["Respaldo"] == "falta" and estados["Prueba de restauración"] == "falta"
    assert estados["Modo de producción"] == "aviso"
    assert not resumir_piloto(sesion, p, hoy, ZONA, arranque).criterios[3].cumple


def test_un_dia_sin_explicar_impide_terminar(sesion, esc):
    d = esc["d"]
    p = fijar_periodo(sesion, DIA, date(2026, 12, 7))
    hoy = date(2026, 12, 7)
    for i in range(7):
        registrar_dia(sesion, d, date(2026, 12, 1 + i), "100" if i == 3 else "0", "", "", hoy=hoy)
    res = resumir_piloto(sesion, p, hoy, ZONA, [])
    assert res.criterios[0].cumple and not res.criterios[1].cumple


# --- Pantallas -------------------------------------------------------------------------------


def test_pantalla_del_piloto(app, cliente):
    r = cliente.get("/piloto")
    assert "Lista de arranque" in r.text and "Fija las fechas" in r.text
    r = cliente.post("/piloto/periodo", data={"inicio": "2026-12-01", "fin": "2026-12-03"})
    assert "al menos 7 días" in r.text
    r = cliente.post("/piloto/periodo", data={"inicio": "2026-12-01", "fin": "2026-12-07"})
    assert "Piloto del 01/12/2026 al 07/12/2026" in r.text
    r = cliente.post(
        "/piloto/dia", data={"fecha": "2026-12-01", "total_metodo": "150.00", "notas": "prueba"}
    )
    assert "Guardado lo del método actual del 01/12/2026" in r.text
    csv = cliente.get("/piloto/comparacion.csv")
    assert csv.headers["content-type"].startswith("text/csv")
    assert "2026-12-01" in csv.text and "150.00" in csv.text
    with app.state.sesiones() as s:
        acciones = list(s.scalars(select(Bitacora.accion)))
    assert "piloto.periodo" in acciones and "piloto.dia" in acciones


def test_cajero_reporta_y_el_dueno_resuelve(app, cajero, cliente):
    assert cajero.get("/piloto", follow_redirects=False).status_code == 403
    r = cajero.get("/caja")
    assert "Reportar problema" in r.text
    r = cajero.get("/incidencias/nueva", params={"pantalla": "/caja"})
    assert "Pantalla: /caja" in r.text
    r = cajero.post(
        "/incidencias",
        data={
            "descripcion": "No encontré el botón de huevo",
            "gravedad": "estorba",
            "pantalla": "/caja",
        },
        follow_redirects=False,
    )
    assert r.headers["location"] == "/caja"
    # Una pantalla externa no se usa para redirigir.
    r = cajero.post(
        "/incidencias",
        data={"descripcion": "Otra cosa más", "gravedad": "idea", "pantalla": "//malo.com"},
        follow_redirects=False,
    )
    assert r.headers["location"] == "/"
    with app.state.sesiones() as s:
        i = s.scalars(select(Incidencia).order_by(Incidencia.id)).first()
        iid = i.id
    r = cliente.get("/incidencias")
    assert "No encontré el botón de huevo" in r.text
    r = cliente.post(f"/incidencias/{iid}/resolver", data={"resolucion": "Se puso botón rápido"})
    assert f"Problema #{iid} resuelto" in r.text
    assert (
        cajero.post(
            f"/incidencias/{iid}/resolver", data={"resolucion": "x"}, follow_redirects=False
        ).status_code
        == 403
    )
