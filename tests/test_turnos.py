import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from pos.catalogo import ProductoEntrada, crear_producto
from pos.turnos import (
    ErrorTurno,
    abrir_turno,
    calcular_corte,
    cerrar_turno,
    registrar_movimiento_caja,
    turno_abierto,
    ventas_del_turno,
)
from pos.usuarios import crear_usuario
from pos.ventas import agregar_producto, cancelar_venta, cobrar, venta_abierta


@pytest.fixture
def esc(sesion):
    d = crear_usuario(sesion, "Dueño", "dueno", "1111")
    c = crear_usuario(sesion, "Ana", "cajero", "2222")

    def prod(datos):
        return crear_producto(sesion, ProductoEntrada.model_validate(datos))

    ref = prod(
        {
            "nombre": "Refresco",
            "codigo_barras": "7500000000001",
            "unidad_venta": "pieza",
            "precio": "18.00",
            "costo": "12.00",
            "tasa_iva": "16",
        }
    )
    jit = prod(
        {
            "nombre": "Jitomate",
            "codigo_interno": "JIT",
            "unidad_venta": "kg",
            "precio": "32.00",
            "tasa_iva": "0",
        }
    )
    return {"d": d, "c": c, "ref": ref, "jit": jit}


def vender(sesion, usuario, renglones, **pago):
    v = venta_abierta(sesion, usuario)
    for producto, cantidad in renglones:
        agregar_producto(sesion, v, producto, cantidad)
    cobrar(sesion, v, **pago)
    return v


def test_corte_completo(sesion, esc):
    c, d, ref, jit = esc["c"], esc["d"], esc["ref"], esc["jit"]
    t = abrir_turno(sesion, c, 50000)
    v1 = vender(sesion, c, [(ref, "2")], efectivo_recibido=5000)  # $36 efectivo
    v2 = vender(sesion, c, [(jit, "0.500")], tarjeta=1600)  # $16 tarjeta
    v3 = vender(sesion, c, [(ref, "1")], efectivo_recibido=2000)  # $18, se cancela
    cancelar_venta(sesion, v3, d, "Se equivocó de producto")
    registrar_movimiento_caja(sesion, c, "retiro", 10000, "Pago al del pan")
    registrar_movimiento_caja(sesion, c, "entrada", 5000, "Más cambio")

    assert {v1.turno_id, v2.turno_id, v3.turno_id, v3.turno_cancelacion_id} == {t.id}
    corte = calcular_corte(sesion, t)
    assert corte.cobrado == {"efectivo": 5400, "tarjeta": 1600, "transferencia": 0, "fiado": 0}
    assert corte.devuelto["efectivo"] == 1800
    assert (corte.tickets, corte.tickets_cancelados, corte.ventas) == (3, 1, 5200)
    # 500 + 36 + 18 − 18 + 50 − 100
    assert corte.efectivo_esperado == 48600
    assert corte.tarjeta_esperada == 1600

    cerrado = cerrar_turno(sesion, c, 48500, tarjeta_terminal=1600, notas="Faltó un billete")
    assert cerrado.estado == "cerrado"
    assert cerrado.efectivo_esperado_centavos == 48600
    assert cerrado.diferencia_efectivo == -100  # faltan $1.00
    assert cerrado.diferencia_tarjeta == 0
    assert turno_abierto(sesion) is None
    with pytest.raises(ErrorTurno, match="No hay turno"):
        cerrar_turno(sesion, c, 0)


def test_cancelacion_en_otro_turno_sale_de_la_caja_nueva(sesion, esc):
    c, d, ref = esc["c"], esc["d"], esc["ref"]
    t1 = abrir_turno(sesion, c, 0)
    v = vender(sesion, c, [(ref, "1")], efectivo_recibido=1800)
    cerrar_turno(sesion, c, 1800)
    assert t1.diferencia_efectivo == 0

    t2 = abrir_turno(sesion, d, 20000)
    cancelar_venta(sesion, v, d, "Cliente regresó el producto")
    assert v.turno_id == t1.id and v.turno_cancelacion_id == t2.id
    c2 = calcular_corte(sesion, t2)
    assert c2.efectivo_esperado == 20000 - 1800
    assert c2.tickets == 0 and c2.tickets_cancelados == 1
    assert ventas_del_turno(sesion, t2) == [v]
    # El turno 1 ya cerrado no cambia: su esperado quedó congelado.
    assert t1.efectivo_esperado_centavos == 1800


def test_cobrar_sin_turno_abre_uno_automatico(sesion, esc):
    v = vender(sesion, esc["c"], [(esc["ref"], "1")], efectivo_recibido=2000)
    t = turno_abierto(sesion)
    assert t is not None and t.automatico and t.fondo_centavos == 0
    assert v.turno_id == t.id
    assert "automáticamente" in t.notas


def test_un_solo_turno_abierto(sesion, esc):
    abrir_turno(sesion, esc["c"], 0)
    with pytest.raises(ErrorTurno, match="Ya hay un turno"):
        abrir_turno(sesion, esc["d"], 0)
    # La base también lo impide aunque alguien se salte el servicio.
    with pytest.raises(IntegrityError):
        sesion.execute(
            text(
                "INSERT INTO turnos (estado, abierto_por_id, fondo_centavos) "
                "VALUES ('abierto', 1, 0)"
            )
        )


def test_movimientos_validados(sesion, esc):
    c = esc["c"]
    with pytest.raises(ErrorTurno, match="No hay turno"):
        registrar_movimiento_caja(sesion, c, "retiro", 100, "Algo")
    abrir_turno(sesion, c, 10000)
    with pytest.raises(ErrorTurno, match="motivo"):
        registrar_movimiento_caja(sesion, c, "retiro", 100, "")
    with pytest.raises(ErrorTurno, match="más efectivo"):
        registrar_movimiento_caja(sesion, c, "retiro", 10001, "Depósito")
    with pytest.raises(ErrorTurno):
        registrar_movimiento_caja(sesion, c, "prestamo", 100, "Algo")
    with pytest.raises(ErrorTurno):
        registrar_movimiento_caja(sesion, c, "entrada", 0, "Algo")
    registrar_movimiento_caja(sesion, c, "retiro", 10000, "Depósito al banco")
    assert calcular_corte(sesion, turno_abierto(sesion)).efectivo_esperado == 0


def test_cobro_congela_costo_del_renglon(sesion, esc):
    v = vender(sesion, esc["c"], [(esc["ref"], "2"), (esc["jit"], "1")], efectivo_recibido=10000)
    costos = {lin.descripcion: lin.costo_unitario_centavos for lin in v.lineas}
    assert costos == {"Refresco": 1200, "Jitomate": None}
    esc["ref"].costo_centavos = 1500
    sesion.flush()
    assert v.lineas[0].costo_unitario_centavos == 1200
