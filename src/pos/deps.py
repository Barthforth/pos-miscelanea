"""Dependencias compartidas de FastAPI: sesión de base de datos, usuario y avisos."""

from collections.abc import Iterator

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from pos.modelos import Usuario


class NoAutenticado(Exception):
    """No hay usuario en la sesión (se redirige a /entrar o se responde 401)."""


class PermisoDenegado(Exception):
    def __init__(self, mensaje: str = "Esta acción es solo para el dueño."):
        super().__init__(mensaje)
        self.mensaje = mensaje


def sesion_dep(request: Request) -> Iterator[Session]:
    with request.app.state.sesiones() as sesion:
        yield sesion


def usuario_actual(request: Request, sesion: Session = Depends(sesion_dep)) -> Usuario:
    uid = request.session.get("uid")
    u = sesion.get(Usuario, uid) if uid else None
    if u is None or not u.activo:
        request.session.pop("uid", None)
        raise NoAutenticado()
    request.state.usuario = u  # para las plantillas
    return u


def requiere_dueno(u: Usuario = Depends(usuario_actual)) -> Usuario:
    if not u.es_dueno:
        raise PermisoDenegado()
    return u


def avisar(request: Request, mensaje: str, tipo: str = "ok") -> None:
    """Mensaje de una sola vez que se muestra en la siguiente página."""
    # Se reasigna la lista: la sesión solo se guarda si detecta una asignación (agregar a la
    # lista existente en su lugar no la marca como modificada y el aviso se perdería).
    avisos = list(request.session.get("avisos", []))
    avisos.append({"tipo": tipo, "texto": mensaje})
    request.session["avisos"] = avisos
    request.state.ultimo_aviso = {"tipo": tipo, "texto": mensaje}  # para la bitácora


def tomar_avisos(request: Request) -> list[dict]:
    return request.session.pop("avisos", []) if "session" in request.scope else []
