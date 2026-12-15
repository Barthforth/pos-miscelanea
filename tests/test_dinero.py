from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from pos.dinero import a_decimal, a_texto, aplicar_tasa, de_texto, redondear_a_centavos


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("12", 1200),
        ("12.5", 1250),
        ("12.50", 1250),
        ("$1,234.56", 123456),
        (" 0.01 ", 1),
        ("-3.00", -300),
        ("0", 0),
    ],
)
def test_de_texto(texto, esperado):
    assert de_texto(texto) == esperado


@pytest.mark.parametrize(
    "texto",
    ["", "abc", "1.234", "NaN", "Infinity", "1..2", "28,00", "28,5", "1,23,456", ",100"],
)
def test_de_texto_invalido(texto):
    with pytest.raises(ValueError):
        de_texto(texto)


def test_float_prohibido():
    with pytest.raises(TypeError):
        de_texto(12.5)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        aplicar_tasa(100, 0.16)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        a_texto(1.5)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("centavos", "esperado"),
    [
        (0, "$0.00"),
        (5, "$0.05"),
        (123456, "$1,234.56"),
        (-100, "-$1.00"),
        (100000000, "$1,000,000.00"),
    ],
)
def test_a_texto(centavos, esperado):
    assert a_texto(centavos) == esperado


def test_a_decimal():
    assert a_decimal(123456) == Decimal("1234.56")
    assert str(a_decimal(5)) == "0.05"


@pytest.mark.parametrize(
    ("base", "tasa", "esperado"),
    [
        (1000, "0.16", 160),  # $10.00 -> $1.60
        (1001, "0.16", 160),  # 160.16 -> 160
        (1003, "0.16", 160),  # 160.48 -> 160
        (1004, "0.16", 161),  # 160.64 -> 161
        (1250, "0.16", 200),
        (1000, "0", 0),
        (1050, "0.07", 74),  # 73.5 -> 74 (mitad hacia arriba)
    ],
)
def test_aplicar_tasa(base, tasa, esperado):
    assert aplicar_tasa(base, tasa) == esperado


def test_redondeo_mitad_hacia_arriba():
    assert redondear_a_centavos(Decimal("0.5")) == 1
    assert redondear_a_centavos(Decimal("1.4999")) == 1
    assert redondear_a_centavos(Decimal("-0.5")) == -1


@given(st.integers(min_value=-(10**12), max_value=10**12))
def test_ida_y_vuelta_texto(centavos):
    assert de_texto(a_texto(centavos)) == centavos


@given(st.integers(min_value=0, max_value=10**12))
def test_iva_16_nunca_se_desvia_mas_de_medio_centavo(base):
    iva = aplicar_tasa(base, "0.16")
    assert abs(Decimal(iva) - Decimal(base) * Decimal("0.16")) <= Decimal("0.5")
