"""Fase 12: fiado (clientes, límite, abonos, corte, fiscal y factura global)."""

from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from pos.catalogo import ProductoEntrada, crear_producto
from pos.compras import guardar_rfc_negocio
from pos.factura_global import guardar_config_global, preparar, ventas_por_facturar
from pos.fiado import (
    ErrorFiado,
    anular_abono,
    crear_cliente,
    cuentas,
    editar_cliente,
    estado_de_cuenta,
    pendiente_de,
    registrar_abono,
    saldo,
    total_por_cobrar,
)
from pos.fiscal import datos_mes
from pos.modelos import Cliente, Producto
from pos.turnos import calcular_corte, cerrar_turno, turno_abierto
from pos.usuarios import crear_usuario
from pos.ventas import ErrorVenta, agregar_producto, cancelar_venta, cobrar, venta_abierta
from tests.cfdi_ejemplo import RFC_NEGOCIO
from tests.conftest import CELULAR, PIN_CAJERO, PIN_DUENO

ZONA = "America/Mexico_City"


@pytest.fixture
def esc(sesion):
    d = crear_usuario(sesion, "Dueño", "dueno", "1111")
    c = crear_usuario(sesion, "Ana", "cajero", "2222")

    def prod(nombre, codigo, precio, tasa):
        return crear_producto(
            sesion,
            ProductoEntrada.model_validate(
                {
                    "nombre": nombre,
                    "codigo_interno": codigo,
                    "unidad_venta": "pieza",
                    "precio": precio,
                    "tasa_iva": tasa,
                }
            ),
        )

    lupe = crear_cliente(sesion, "Doña Lupe", 100_000, "2221234567", "Paga los viernes")
    return {
        "d": d,
        "c": c,
        "ref": prod("Refresco", "REF", "18.00", "16"),
        "hue": prod("Huevo", "HUE", "50.00", "0"),
        "lupe": lupe,
    }


def fiar(sesion, usuario, cliente, renglones, cuando=None):
    v = venta_abierta(sesion, usuario)
    for producto, cantidad in renglones:
        agregar_producto(sesion, v, producto, cantidad)
    cobrar(sesion, v, ahora=cuando, cliente=cliente, fiar=True)
    return v


def vender(sesion, usuario, renglones, cuando=None, **pago):
    v = venta_abierta(sesion, usuario)
    for producto, cantidad in renglones:
        agregar_producto(sesion, v, producto, cantidad)
    cobrar(sesion, v, ahora=cuando, **pago)
    return v


def desglose_aplicado(v):
    vivas = [a for a in v.aplicaciones if a.abono.estado == "vigente"]
    return tuple(
        sum(getattr(a, campo) for a in vivas)
        for campo in ("total16_centavos", "base16_centavos", "iva16_centavos", "total0_centavos")
    )


# --- Clientes -------------------------------------------------------------------------------


def test_clientes(sesion, esc):
    lupe = esc["lupe"]
    assert (lupe.nombre, lupe.limite_centavos, lupe.telefono) == (
        "Doña Lupe",
        100_000,
        "2221234567",
    )
    for args, msg in [
        (("x", 100), "nombre"),
        (("doña  lupe", 100), "Ya hay"),
        (("Pedro", -1), "límite"),
        (("Pedro", 20_000_000), "límite"),
    ]:
        with pytest.raises(ErrorFiado, match=msg):
            crear_cliente(sesion, *args)
    pedro = crear_cliente(sesion, "  Pedro   el del taller ", 0)
    assert pedro.nombre == "Pedro el del taller"
    with pytest.raises(ErrorFiado, match="Ya hay"):
        editar_cliente(sesion, pedro, "DOÑA LUPE", 0)
    editar_cliente(sesion, pedro, "Pedro", 30_000, activo=False)
    assert (pedro.nombre, pedro.limite_centavos, pedro.activo) == ("Pedro", 30_000, False)
    assert [c.cliente.nombre for c in cuentas(sesion, solo_activos=True)] == ["Doña Lupe"]
    assert [c.cliente.nombre for c in cuentas(sesion, "ped")] == ["Pedro"]


# --- Cobro a fiado --------------------------------------------------------------------------


def test_fiar_respeta_limite_y_reglas(sesion, esc):
    d, ref, hue, lupe = esc["d"], esc["ref"], esc["hue"], esc["lupe"]
    v = fiar(sesion, d, lupe, [(ref, "2"), (hue, "1")])  # $86
    assert v.estado == "pagada" and v.cliente_id == lupe.id and v.es_fiado
    assert [(p.forma, p.monto_centavos) for p in v.pagos] == [("fiado", 8_600)]
    assert v.liquidada_en is None
    assert saldo(sesion, lupe) == 8_600 == total_por_cobrar(sesion)
    assert hue.existencia_milesimas == -1000  # el inventario sale igual que en una venta

    otra = venta_abierta(sesion, d)
    agregar_producto(sesion, otra, ref, "1")
    with pytest.raises(ErrorVenta, match="Al fiar no se captura dinero"):
        cobrar(sesion, otra, efectivo_recibido=1_800, cliente=lupe, fiar=True)
    with pytest.raises(ErrorVenta, match="Elige a quién"):
        cobrar(sesion, otra, fiar=True)
    for _ in range(4):
        agregar_producto(sesion, otra, hue, "1")  # $18 + $200 = $218; con $86 pasa de $1,000?
    agregar_producto(sesion, otra, hue, "14")  # + $700 -> $918 + $86 = $1,004
    with pytest.raises(ErrorVenta, match="Rebasa el límite de Doña Lupe: debe \\$86.00"):
        cobrar(sesion, otra, cliente=lupe, fiar=True)
    editar_cliente(sesion, lupe, lupe.nombre, 100_000, activo=False)
    with pytest.raises(ErrorVenta, match="ya no se le fía"):
        cobrar(sesion, otra, cliente=lupe, fiar=True)
    assert otra.estado == "abierta" and otra.cliente_id is None


def test_cancelar_fiado(sesion, esc):
    d, ref, lupe = esc["d"], esc["ref"], esc["lupe"]
    v = fiar(sesion, d, lupe, [(ref, "1")])
    cancelar_venta(sesion, v, d, "Se arrepintió")
    assert saldo(sesion, lupe) == 0

    v2 = fiar(sesion, d, lupe, [(ref, "2")])
    registrar_abono(sesion, lupe, d, 1_000)
    with pytest.raises(ErrorVenta, match="ya tiene abonos"):
        cancelar_venta(sesion, v2, d, "Error")
    movs = estado_de_cuenta(sesion, lupe)
    assert [(m.descripcion, m.cargo, m.abono, m.saldo) for m in movs] == [
        (f"Ticket #{v.id} (cancelado)", 1_800, 0, 0),
        (f"Ticket #{v2.id}", 3_600, 0, 3_600),
        ("Abono en efectivo", 0, 1_000, 2_600),
    ]


# --- Abonos ---------------------------------------------------------------------------------


def test_abonos_se_aplican_al_mas_antiguo_con_desglose_exacto(sesion, esc):
    d, c, ref, hue, lupe = esc["d"], esc["c"], esc["ref"], esc["hue"], esc["lupe"]
    v1 = fiar(sesion, d, lupe, [(ref, "2"), (hue, "1")], datetime(2026, 11, 20, 18))  # $86
    v2 = fiar(sesion, d, lupe, [(hue, "1")], datetime(2026, 11, 21, 18))  # $50
    assert (v1.total16_centavos, v1.base16_centavos, v1.iva16_centavos) == (3_600, 3_103, 497)

    for monto, msg in [(0, "cuánto"), (13_700, "solo debe \\$136.00")]:
        with pytest.raises(ErrorFiado, match=msg):
            registrar_abono(sesion, lupe, c, monto)
    with pytest.raises(ErrorFiado, match="Falta \\$10.00"):
        registrar_abono(sesion, lupe, c, 4_000, "efectivo", recibido=3_000)
    with pytest.raises(ErrorFiado, match="Forma"):
        registrar_abono(sesion, lupe, c, 4_000, "fiado")

    r = registrar_abono(sesion, lupe, c, 4_000, "efectivo", recibido=5_000)
    assert (r.abono.cambio_centavos, r.saldo, r.liquidados) == (1_000, 9_600, [])
    [a] = r.abono.aplicaciones
    # $40 de un ticket con $36 al 16% y $50 al 0%: 16% = 40 × 36/86 = 16.74 (base 14.43 + IVA 2.31)
    assert (a.venta_id, a.total16_centavos, a.base16_centavos, a.iva16_centavos) == (
        v1.id,
        1_674,
        1_443,
        231,
    )
    assert a.total0_centavos == 2_326 and pendiente_de(v1) == 4_600

    r = registrar_abono(sesion, lupe, c, 9_600, "tarjeta", recibido=99_999)
    assert r.saldo == 0 and r.liquidados == [v1, v2]
    assert r.abono.recibido_centavos is None and r.abono.cambio_centavos == 0
    # La suma de las partes es idéntica al desglose de cada ticket.
    assert desglose_aplicado(v1) == (3_600, 3_103, 497, 5_000)
    assert desglose_aplicado(v2) == (0, 0, 0, 5_000)
    assert v1.liquidada_en is not None and v2.liquidada_en is not None
    with pytest.raises(ErrorFiado, match="no debe nada"):
        registrar_abono(sesion, lupe, c, 100)


def test_muchos_abonos_chicos_cuadran_al_centavo(sesion, esc):
    d, ref, hue, lupe = esc["d"], esc["ref"], esc["hue"], esc["lupe"]
    tickets = [
        fiar(sesion, d, lupe, [(ref, "3"), (hue, "1")]),  # $104
        fiar(sesion, d, lupe, [(ref, "1")]),  # $18
        fiar(sesion, d, lupe, [(hue, "2"), (ref, "5")]),  # $190
    ]
    while (debe := saldo(sesion, lupe)) > 0:
        registrar_abono(sesion, lupe, d, min(777, debe))
    for v in tickets:
        assert desglose_aplicado(v) == (
            v.total16_centavos,
            v.base16_centavos,
            v.iva16_centavos,
            v.total0_centavos,
        )
        assert pendiente_de(v) == 0 and v.liquidada_en is not None


def test_anular_abono(sesion, esc):
    d, c, ref, lupe = esc["d"], esc["c"], esc["ref"], esc["lupe"]
    v = fiar(sesion, d, lupe, [(ref, "1")])
    r = registrar_abono(sesion, lupe, c, 1_800)
    assert v.liquidada_en is not None
    with pytest.raises(ErrorFiado, match="Solo el dueño"):
        anular_abono(sesion, r.abono, c, "Error")
    with pytest.raises(ErrorFiado, match="motivo"):
        anular_abono(sesion, r.abono, d, "")
    anular_abono(sesion, r.abono, d, "Se registró dos veces")
    assert r.abono.estado == "anulado" and v.liquidada_en is None
    assert saldo(sesion, lupe) == 1_800 and pendiente_de(v) == 1_800
    with pytest.raises(ErrorFiado, match="ya está anulado"):
        anular_abono(sesion, r.abono, d, "otra vez")

    r2 = registrar_abono(sesion, lupe, c, 800)
    cerrar_turno(sesion, d, 2_600)
    with pytest.raises(ErrorFiado, match="turno abierto"):
        anular_abono(sesion, r2.abono, d, "Error")


# --- Corte de caja --------------------------------------------------------------------------


def test_corte_separa_fiado_y_suma_abonos(sesion, esc):
    d, ref, hue, lupe = esc["d"], esc["ref"], esc["hue"], esc["lupe"]
    vender(sesion, d, [(ref, "1")], efectivo_recibido=2_000)  # $18 efectivo
    v = fiar(sesion, d, lupe, [(hue, "2")])  # $100 fiado
    registrar_abono(sesion, lupe, d, 3_000, "efectivo", recibido=5_000)  # cambio $20
    registrar_abono(sesion, lupe, d, 2_000, "tarjeta")
    c = calcular_corte(sesion, turno_abierto(sesion))
    assert (c.fiado_otorgado, c.abonos_total) == (10_000, 5_000)
    assert c.abonos == {"efectivo": 3_000, "tarjeta": 2_000, "transferencia": 0}
    assert c.efectivo_esperado == 1_800 + 3_000  # fondo 0 + venta + abono (sin el cambio)
    assert c.tarjeta_esperada == 2_000 and c.transferencia_esperada == 0
    assert c.ventas == 1_800 + 10_000
    assert pendiente_de(v) == 5_000


# --- Fiscal (flujo de efectivo) -------------------------------------------------------------


def test_fiscal_cuenta_el_fiado_cuando_se_cobra(sesion, esc):
    d, ref, hue, lupe = esc["d"], esc["ref"], esc["hue"], esc["lupe"]
    nov = datetime(2026, 11, 20, 18)
    vender(sesion, d, [(ref, "1")], nov, efectivo_recibido=1_800)  # $18 al 16%
    fiar(sesion, d, lupe, [(ref, "2"), (hue, "1")], nov)  # $86, sin cobrar en noviembre
    e, det = datos_mes(sesion, 2026, 11, ZONA)
    assert (e.v16, e.iva16_tickets, e.v0) == (1_552, 248, 0)
    assert det.fiado.total == 0 and det.fiado_por_cobrar == 8_600

    registrar_abono(sesion, lupe, d, 4_000, "tarjeta", ahora=datetime(2026, 12, 5, 18))
    e, det = datos_mes(sesion, 2026, 12, ZONA)
    assert (e.v16, e.iva16_tickets, e.v0) == (1_443, 231, 2_326)
    assert det.fiado.total == 4_000 and e.ventas_tarjeta == 4_000
    e, _ = datos_mes(sesion, 2026, 11, ZONA)
    assert (e.v16, e.iva16_tickets, e.v0) == (1_552, 248, 0)  # noviembre no cambia


# --- Factura global -------------------------------------------------------------------------


def test_factura_global_incluye_el_fiado_al_liquidarse(sesion, esc):
    d, ref, hue, lupe = esc["d"], esc["ref"], esc["hue"], esc["lupe"]
    guardar_rfc_negocio(sesion, RFC_NEGOCIO)
    guardar_config_global(sesion, "Juana Pérez López", "72000", "01", "G", "28")
    contado = vender(sesion, d, [(ref, "1")], datetime(2026, 12, 2, 18), efectivo_recibido=1_800)
    fiado = fiar(sesion, d, lupe, [(ref, "2"), (hue, "1")], datetime(2026, 12, 2, 19))
    registrar_abono(sesion, lupe, d, 4_000, ahora=datetime(2026, 12, 3, 18))

    fg = preparar(sesion, date(2026, 12, 2), d, ZONA, hoy=date(2026, 12, 3))
    assert [v.id for v in fg.ventas] == [contado.id]  # el fiado todavía no
    registrar_abono(sesion, lupe, d, 4_600, "tarjeta", ahora=datetime(2026, 12, 4, 18))
    from pos.factura_global import periodo_de

    p = periodo_de(date(2026, 12, 4), "01")
    assert [v.id for v in ventas_por_facturar(sesion, p, ZONA)] == [fiado.id]
    fg2 = preparar(sesion, date(2026, 12, 4), d, ZONA, hoy=date(2026, 12, 5))
    assert [v.id for v in fg2.ventas] == [fiado.id]
    assert fg2.total_centavos == 8_600
    assert fg2.forma_pago == "28"  # $46 con tarjeta (débito) contra $40 en efectivo


# --- Base de datos --------------------------------------------------------------------------


@pytest.mark.parametrize(("forma", "ok"), [("fiado", True), ("efectivo", True), ("vales", False)])
def test_restriccion_forma_de_pago(sesion, esc, forma, ok):
    v = fiar(sesion, esc["d"], esc["lupe"], [(esc["ref"], "1")])
    sql = text("INSERT INTO pagos (venta_id, forma, monto_centavos) VALUES (:v, :f, 100)")
    if ok:
        sesion.execute(sql, {"v": v.id, "f": forma})
    else:
        with pytest.raises(IntegrityError):
            sesion.execute(sql, {"v": v.id, "f": forma})


# --- Pantallas ------------------------------------------------------------------------------


@pytest.fixture
def tienda(app, usuarios):
    with app.state.sesiones() as s:
        ref = crear_producto(
            s,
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
        s.commit()
        return {"ref": ref.id}


def test_flujo_en_pantallas(app, cliente, cajero, tienda):
    # El cajero no da de alta clientes.
    r = cajero.post(
        "/fiado/clientes", data={"nombre": "Lupe", "limite": "50"}, follow_redirects=False
    )
    assert r.status_code in (303, 403) and "/fiado/" not in r.headers.get("location", "")
    r = cliente.post("/fiado/clientes", data={"nombre": "Doña Lupe", "limite": "50.00"})
    assert "Doña Lupe" in r.text and "dado de alta" in r.text
    with app.state.sesiones() as s:
        lupe_id = s.scalar(select(Cliente.id))

    # Fiar desde la caja (como cajero).
    cajero.post(f"/caja/producto/{tienda['ref']}", data={"cantidad": "2"})
    r = cajero.get("/caja/cobrar")
    assert "Fiar el ticket completo" in r.text and "Doña Lupe" in r.text
    r = cajero.post("/caja/cobrar", data={"fiar": "1", "cliente_id": ""})
    assert r.status_code == 422 and "Elige a quién" in r.text
    r = cajero.post("/caja/cobrar", data={"fiar": "1", "cliente_id": str(lupe_id)})
    assert "Fiado a" in r.text and "ahora debe <strong>$36.00" in r.text

    # Límite: $50 - $36 = $14; otro refresco de $18 no cabe.
    cajero.post(f"/caja/producto/{tienda['ref']}", data={"cantidad": "1"})
    r = cajero.post("/caja/cobrar", data={"fiar": "1", "cliente_id": str(lupe_id)})
    assert r.status_code == 422 and "Rebasa el límite" in r.text

    # Lista y estado de cuenta.
    r = cajero.get("/fiado")
    assert "$36.00" in r.text and "Nuevo cliente" not in r.text
    r = cajero.post(f"/fiado/{lupe_id}/abono", data={"monto": "20", "recibido": "50"})
    assert "Abono de $20.00 registrado. Cambio: $30.00. Ahora debe $16.00." in r.text
    r = cajero.post(f"/fiado/{lupe_id}/abono", data={"monto": "abc"})
    assert "cuánto abona" in r.text.lower() or "inválido" in r.text

    # Anular con el PIN del dueño.
    with app.state.sesiones() as s:
        from pos.modelos import AbonoFiado

        abono_id = s.scalar(select(AbonoFiado.id))
    r = cajero.post(
        f"/fiado/abonos/{abono_id}/anular", data={"pin_dueno": PIN_CAJERO, "motivo": "Error"}
    )
    assert "PIN" in r.text or "incorrecto" in r.text.lower()
    r = cajero.post(
        f"/fiado/abonos/{abono_id}/anular", data={"pin_dueno": PIN_DUENO, "motivo": "Error"}
    )
    assert "anulado" in r.text and "Debe" in r.text

    # Editar (dueño) y corte del turno.
    r = cliente.post(
        f"/fiado/{lupe_id}/editar", data={"nombre": "Lupe", "limite": "100", "activo": "1"}
    )
    assert "Datos del cliente guardados" in r.text and "$100.00" in r.text
    r = cliente.get("/turno")
    assert "Fiado otorgado" in r.text


def test_fiado_no_desde_el_celular(app, usuarios):
    c = TestClient(app, client=CELULAR)
    assert c.get("/fiado", follow_redirects=False).headers["location"] == "/m"
    assert c.post("/fiado/1/abono", data={"monto": "1"}).status_code == 403


def test_total_por_cobrar(sesion, esc):
    fiar(sesion, esc["d"], esc["lupe"], [(esc["ref"], "1")])
    assert total_por_cobrar(sesion) == 1_800
    assert sesion.get(Producto, esc["ref"].id).existencia_milesimas == -1000
