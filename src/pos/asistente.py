"""Asistente con IA local (Ollama), PLAN.md §6.

- El modelo **no ve la base de datos**: solo puede pedir herramientas de solo lectura
  (`pos.asistente_herramientas`). Las cifras las calcula el sistema.
- **No calcula impuestos ni modifica datos.** Para el ticket solo propone; el usuario confirma.
- Lo que el sistema respondió se muestra en pantalla tal cual (tarjetas), aparte del texto del
  modelo. Si el texto trae un monto que no salió de una herramienta, se marca como no respaldado.
- Si Ollama no está, el asistente lo dice y el resto del POS sigue igual.
- Solo se habla con un Ollama en esta misma máquina (nada sale a internet).
"""

import ipaddress
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlparse

from pos.asistente_herramientas import Contexto, disponibles, ejecutar

MAX_PREGUNTA = 500
MAX_RONDAS = 4
DIAS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")


class ErrorAsistente(Exception):
    """El asistente no está disponible (Ollama apagado, modelo faltante, error de red)."""


class ClienteLLM(Protocol):
    def chat(self, mensajes: list[dict], herramientas: list[dict]) -> dict:
        """Regresa el mensaje del asistente: {"content": str, "tool_calls": [...]}."""
        ...


def _url_local(url: str) -> str:
    """Solo Ollama en esta máquina: la IA es local (PLAN.md §1.4)."""
    u = urlparse(url)
    host = u.hostname or ""
    try:
        local = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = False
    if u.scheme not in ("http", "https") or not local:
        raise ErrorAsistente("La dirección de Ollama debe ser de esta misma máquina.")
    return url.rstrip("/")


class ClienteOllama:
    def __init__(self, url: str, modelo: str, segundos: int = 120):
        self.url = _url_local(url)
        self.modelo = modelo
        self.segundos = segundos

    def _pedir(self, ruta: str, datos: dict | None, segundos: float) -> dict:
        cuerpo = json.dumps(datos).encode() if datos is not None else None
        req = urllib.request.Request(
            self.url + ruta,
            data=cuerpo,
            headers={"Content-Type": "application/json"},
            method="POST" if datos is not None else "GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=segundos) as r:  # noqa: S310 (local)
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detalle = e.read().decode("utf-8", "replace")[:200]
            if e.code == 404 and "not found" in detalle:
                raise ErrorAsistente(
                    f"El modelo «{self.modelo}» no está instalado. En la laptop: "
                    f"ollama pull {self.modelo}"
                ) from e
            raise ErrorAsistente(f"Ollama respondió con error {e.code}.") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ErrorAsistente(
                "No se pudo hablar con Ollama. ¿Está encendido? La caja sigue funcionando."
            ) from e
        except json.JSONDecodeError as e:
            raise ErrorAsistente("Ollama respondió algo que no se entiende.") from e

    def estado(self) -> tuple[bool, str]:
        """(listo, mensaje) sin cargar el modelo."""
        try:
            datos = self._pedir("/api/tags", None, 3)
        except ErrorAsistente as e:
            return False, str(e)
        nombres = {m.get("name") for m in datos.get("models", [])}
        if self.modelo in nombres or f"{self.modelo}:latest" in nombres:
            return True, f"Listo (modelo {self.modelo})."
        return False, (
            f"Ollama está encendido pero falta el modelo «{self.modelo}». En la laptop: "
            f"ollama pull {self.modelo}"
        )

    def chat(self, mensajes: list[dict], herramientas: list[dict]) -> dict:
        datos = self._pedir(
            "/api/chat",
            {
                "model": self.modelo,
                "messages": mensajes,
                "tools": herramientas,
                "stream": False,
                "keep_alive": "15m",
                "options": {"temperature": 0.1},
            },
            self.segundos,
        )
        return datos.get("message") or {}


# --- Texto para el modelo -------------------------------------------------------------------


def instrucciones(ctx: Contexto) -> str:
    rol = "dueño" if ctx.usuario.es_dueno else "cajero"
    return (
        "Eres el asistente del punto de venta de una miscelánea en Puebla, México. "
        f"Hablas con {ctx.usuario.nombre} ({rol}). "
        f"Hoy es {DIAS[ctx.ahora.weekday()]} {ctx.ahora.strftime('%d/%m/%Y')}, "
        f"son las {ctx.ahora.strftime('%H:%M')}.\n"
        "Reglas:\n"
        "1. Responde en español de México, corto y claro (máximo 5 oraciones), sin tablas.\n"
        "2. Para cualquier dato del negocio (ventas, productos, existencias, precios, IVA, ISR) "
        "llama una herramienta y usa sus cifras exactamente como vienen. Nunca inventes, "
        "estimes, sumes ni calcules cifras, y nunca calcules impuestos.\n"
        "3. Si las herramientas no tienen el dato, dilo con honestidad.\n"
        "4. No puedes cambiar nada. Si piden agregar o vender productos, usa proponer_ticket; "
        "el usuario confirma en pantalla.\n"
        "5. Al hablar de impuestos, recuerda que es un cálculo de apoyo y que la declaración la "
        "valida el contador.\n"
        "6. Si preguntan algo que no es del negocio, di que solo ayudas con el punto de venta."
    )


# --- Montos no respaldados ------------------------------------------------------------------

_RE_MONTO = re.compile(r"\$\s?-?\d[\d,]*(?:\.\d+)?|-?\d[\d,]*\.\d{2}\b")


def _normalizar(monto: str) -> str:
    limpio = monto.replace("$", "").replace(",", "").replace(" ", "")
    try:
        return f"{float(limpio):.2f}"
    except ValueError:
        return limpio


def montos(texto: str) -> set[str]:
    return {_normalizar(m) for m in _RE_MONTO.findall(texto or "")}


def montos_no_respaldados(respuesta: str, fuentes: list[str]) -> list[str]:
    """Montos del texto del modelo que no aparecen en lo que dio el sistema ni en la pregunta."""
    permitidos: set[str] = set()
    for f in fuentes:
        permitidos |= montos(f)
    vistos: list[str] = []
    for m in _RE_MONTO.findall(respuesta or ""):
        n = _normalizar(m)
        if n not in permitidos and m.strip() not in vistos:
            vistos.append(m.strip())
    return vistos


# --- Conversación ---------------------------------------------------------------------------


@dataclass
class Consulta:
    herramienta: str
    titulo: str
    argumentos: dict
    resultado: dict


@dataclass
class Respuesta:
    texto: str
    consultas: list[Consulta] = field(default_factory=list)
    no_respaldados: list[str] = field(default_factory=list)

    @property
    def propuesta(self) -> dict | None:
        """La última propuesta de ticket (si el modelo la pidió)."""
        for c in reversed(self.consultas):
            if c.herramienta == "proponer_ticket" and "renglones" in c.resultado:
                return c.resultado
        return None


def _argumentos(llamada: dict) -> dict:
    args = (llamada.get("function") or {}).get("arguments") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {}
    return args if isinstance(args, dict) else {}


def preguntar(cliente: ClienteLLM, ctx: Contexto, pregunta: str) -> Respuesta:
    pregunta = (pregunta or "").strip()[:MAX_PREGUNTA]
    if not pregunta:
        raise ErrorAsistente("Escribe una pregunta.")
    herramientas = disponibles(ctx.usuario)
    titulos = {h.nombre: h.titulo for h in herramientas}
    esquemas = [h.esquema() for h in herramientas]
    mensajes: list[dict] = [
        {"role": "system", "content": instrucciones(ctx)},
        {"role": "user", "content": pregunta},
    ]
    consultas: list[Consulta] = []
    for _ in range(MAX_RONDAS):
        msg = cliente.chat(mensajes, esquemas)
        llamadas = msg.get("tool_calls") or []
        if not llamadas:
            texto = (msg.get("content") or "").strip() or "No tengo una respuesta."
            fuentes = [pregunta] + [json.dumps(c.resultado, ensure_ascii=False) for c in consultas]
            return Respuesta(texto, consultas, montos_no_respaldados(texto, fuentes))
        mensajes.append(
            {"role": "assistant", "content": msg.get("content") or "", "tool_calls": llamadas}
        )
        for llamada in llamadas:
            nombre = (llamada.get("function") or {}).get("name") or ""
            args = _argumentos(llamada)
            resultado = ejecutar(ctx, nombre, args)
            consultas.append(Consulta(nombre, titulos.get(nombre, nombre), args, resultado))
            mensajes.append(
                {
                    "role": "tool",
                    "tool_name": nombre,
                    "content": json.dumps(resultado, ensure_ascii=False),
                }
            )
    return Respuesta(
        "No alcancé a terminar la respuesta. Abajo están los datos que consulté.", consultas
    )
