"""Motor de plantillas compartido y filtros de presentación."""

from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.templating import Jinja2Templates

from pos.deps import tomar_avisos
from pos.dinero import a_decimal, a_texto
from pos.menu import menu_de
from pos.red import es_remoto

PLANTILLAS = Jinja2Templates(directory=Path(__file__).parent / "web" / "templates")
_env = PLANTILLAS.env
_env.globals["zona_horaria"] = "America/Mexico_City"  # crear_app lo sobrescribe con Ajustes
_env.globals["avisos"] = tomar_avisos
_env.globals["menu_de"] = menu_de
_env.globals["es_remoto"] = es_remoto


def _hora_local(dt: datetime | None, formato: str = "%d/%m/%Y %H:%M") -> str:
    if dt is None:
        return ""
    local = dt.replace(tzinfo=UTC).astimezone(ZoneInfo(_env.globals["zona_horaria"]))
    return local.strftime(formato)


def _cantidad(milesimas: int, unidad: str) -> str:
    from pos.ventas import formato_cantidad

    return formato_cantidad(milesimas, unidad)


def _existencia(milesimas: int | None, unidad: str) -> str:
    from pos.inventario import texto_cantidad

    if milesimas is None:
        return ""
    return f"{texto_cantidad(milesimas, unidad)} {'pz' if unidad == 'pieza' else 'kg'}"


DIAS_SEMANA = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")

_env.filters["existencia"] = _existencia
_env.filters["dia_semana"] = lambda d: DIAS_SEMANA[d.weekday()]
_env.filters["pesos"] = lambda c: "" if c is None else a_texto(c)
_env.filters["pesos_plano"] = lambda c: "" if c is None else str(a_decimal(c))
_env.filters["hora_local"] = _hora_local
_env.filters["cantidad"] = _cantidad
