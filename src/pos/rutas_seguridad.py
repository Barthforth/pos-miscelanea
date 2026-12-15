"""Bitácora y respaldos (fase 13). Solo el dueño."""

import sqlite3
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from pos.bitacora import Filtro, anotar, consultar, usuarios_para_filtro
from pos.deps import avisar, requiere_dueno, sesion_dep
from pos.modelos import Usuario
from pos.plantillas import PLANTILLAS
from pos.respaldo import ErrorRespaldo, listar, probar, respaldar

router = APIRouter()

HORAS_ALERTA_RESPALDO = 26  # el diario más un margen


def _fecha(texto: str) -> date | None:
    try:
        return date.fromisoformat(texto) if texto else None
    except ValueError:
        return None


def _a_utc(d: date, zona: str) -> datetime:
    local = datetime.combine(d, time.min, ZoneInfo(zona))
    return local.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)


@router.get("/bitacora", response_class=HTMLResponse)
def bitacora(
    request: Request,
    desde: str = "",
    hasta: str = "",
    usuario: str = "",
    q: str = "",
    rechazos: str = "",
    _yo: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    zona = request.app.state.ajustes.zona_horaria
    d, h = _fecha(desde), _fecha(hasta)
    f = Filtro(
        desde=_a_utc(d, zona) if d else None,
        hasta=_a_utc(h + timedelta(days=1), zona) if h else None,
        usuario_id=int(usuario) if usuario.isdigit() else None,
        texto=q[:80],
        solo_rechazos=rechazos == "1",
    )
    return PLANTILLAS.TemplateResponse(
        request,
        "seguridad/bitacora.html",
        {
            "renglones": consultar(sesion, f),
            "usuarios": usuarios_para_filtro(sesion),
            "filtro": {
                "desde": desde,
                "hasta": hasta,
                "usuario": usuario,
                "q": q,
                "rechazos": rechazos,
            },
        },
    )


def _ahora_local(request: Request) -> datetime:
    zona = request.app.state.ajustes.zona_horaria
    return datetime.now(ZoneInfo(zona)).replace(tzinfo=None)


def estado_respaldos(request: Request) -> dict:
    a = request.app.state.ajustes
    todos = listar(a.carpeta_respaldos)
    ahora = _ahora_local(request)
    atrasado = not todos or ahora - todos[0].fecha > timedelta(hours=HORAS_ALERTA_RESPALDO)
    return {"todos": todos, "ultimo": todos[0] if todos else None, "atrasado": atrasado}


@router.get("/respaldos", response_class=HTMLResponse)
def respaldos(request: Request, _yo: Usuario = Depends(requiere_dueno), prueba=None):
    a = request.app.state.ajustes
    return PLANTILLAS.TemplateResponse(
        request,
        "seguridad/respaldos.html",
        {
            **estado_respaldos(request),
            "carpeta": a.carpeta_respaldos,
            "extra": a.respaldo_extra,
            "prueba": prueba,
        },
    )


@router.post("/respaldos/crear")
def respaldos_crear(request: Request, _yo: Usuario = Depends(requiere_dueno)):
    try:
        res = respaldar(request.app.state.ajustes, _ahora_local(request))
        avisar(request, f"Respaldo listo: {res.resumen()}.", "error" if res.aviso_extra else "ok")
        if res.aviso_extra:
            anotar(request, res.resumen(), "ok")
    except (ErrorRespaldo, OSError, sqlite3.Error) as e:
        avisar(request, f"No se pudo respaldar: {e}", "error")
    return RedirectResponse("/respaldos", status_code=303)


@router.post("/respaldos/probar", response_class=HTMLResponse)
def respaldos_probar(
    request: Request, archivo: str = Form(""), yo: Usuario = Depends(requiere_dueno)
):
    # Solo un nombre de la lista (nunca una ruta escrita por el usuario).
    elegido = next(
        (r for r in listar(request.app.state.ajustes.carpeta_respaldos) if r.nombre == archivo),
        None,
    )
    if elegido is None:
        avisar(request, "Ese respaldo no existe.", "error")
        return RedirectResponse("/respaldos", status_code=303)
    prueba = probar(elegido.ruta)
    anotar(request, f"{elegido.nombre}: {prueba.mensaje}", "ok" if prueba.ok else "rechazado")
    return respaldos(request, yo, prueba={"archivo": elegido.nombre, **prueba.__dict__})
