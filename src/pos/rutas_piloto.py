"""Piloto en paralelo (fase 14): lista de arranque, comparación diaria e incidencias."""

import csv
import io
from datetime import date, datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from pos.deps import avisar, requiere_dueno, sesion_dep, usuario_actual
from pos.dinero import a_decimal
from pos.modelos import Incidencia, Usuario
from pos.piloto import (
    GRAVEDADES,
    TOLERANCIA_CENTAVOS,
    ErrorPiloto,
    fijar_periodo,
    incidencias,
    lista_de_arranque,
    periodo,
    registrar_dia,
    reportar,
    resolver,
    resumir_piloto,
)
from pos.plantillas import PLANTILLAS
from pos.respaldo import ultimo

router = APIRouter()


def _ahora(request: Request) -> datetime:
    return datetime.now(ZoneInfo(request.app.state.ajustes.zona_horaria)).replace(tzinfo=None)


def _fecha(texto: str) -> date:
    try:
        return date.fromisoformat(texto)
    except ValueError as e:
        raise ErrorPiloto("Fecha inválida.") from e


def _pantalla_segura(texto: str | None) -> str | None:
    if texto and texto.startswith("/") and not texto.startswith("//"):
        return texto[:200]
    return None


@router.get("/piloto", response_class=HTMLResponse)
async def piloto(
    request: Request,
    _yo: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    a = request.app.state.ajustes
    ahora = _ahora(request)
    asistente_ok, _ = await run_in_threadpool(request.app.state.asistente.estado)
    resp = ultimo(a.carpeta_respaldos)
    arranque = lista_de_arranque(
        sesion,
        a,
        request.app.state.bascula,
        asistente_ok,
        resp.fecha if resp else None,
        ahora,
    )
    p = periodo(sesion)
    resumen = resumir_piloto(sesion, p, ahora.date(), a.zona_horaria, arranque)
    return PLANTILLAS.TemplateResponse(
        request,
        "piloto/piloto.html",
        {
            "arranque": arranque,
            "periodo": p,
            "hoy": ahora.date(),
            "resumen": resumen,
            "tolerancia": TOLERANCIA_CENTAVOS,
            "abiertas": incidencias(sesion, solo_abiertas=True),
            "gravedades": GRAVEDADES,
        },
    )


@router.post("/piloto/periodo")
def piloto_periodo(
    request: Request,
    inicio: str = Form(""),
    fin: str = Form(""),
    _yo: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    try:
        p = fijar_periodo(sesion, _fecha(inicio), _fecha(fin))
        sesion.commit()
        avisar(request, f"Piloto del {p.inicio:%d/%m/%Y} al {p.fin:%d/%m/%Y}.")
    except ErrorPiloto as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return RedirectResponse("/piloto", status_code=303)


@router.post("/piloto/dia")
def piloto_dia(
    request: Request,
    fecha: str = Form(""),
    total_metodo: str = Form(""),
    tarjeta_terminal: str = Form(""),
    notas: str = Form(""),
    yo: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    try:
        dia = _fecha(fecha)
        registrar_dia(
            sesion, yo, dia, total_metodo, tarjeta_terminal, notas, _ahora(request).date()
        )
        sesion.commit()
        avisar(request, f"Guardado lo del método actual del {dia:%d/%m/%Y}.")
    except ErrorPiloto as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return RedirectResponse("/piloto#comparacion", status_code=303)


@router.get("/piloto/comparacion.csv")
def piloto_csv(
    request: Request,
    _yo: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    a = request.app.state.ajustes
    hoy = _ahora(request).date()
    res = resumir_piloto(sesion, periodo(sesion), hoy, a.zona_horaria, [])

    def pesos(c: int | None) -> str:
        return "" if c is None else str(a_decimal(c))

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(
        [
            "fecha",
            "tickets",
            "canceladas",
            "pos_total",
            "pos_fiado",
            "metodo_total",
            "diferencia_total",
            "pos_tarjeta",
            "terminal_tarjeta",
            "diferencia_tarjeta",
            "estado",
            "notas",
        ]
    )
    for d in res.dias:
        r = d.registro
        w.writerow(
            [
                d.fecha.isoformat(),
                d.tickets,
                d.canceladas,
                pesos(d.pos_total),
                pesos(d.pos_fiado),
                pesos(r.total_metodo_centavos if r else None),
                pesos(d.dif_total),
                pesos(d.pos_tarjeta),
                pesos(r.tarjeta_terminal_centavos if r else None),
                pesos(d.dif_tarjeta),
                d.estado,
                (r.notas or "") if r else "",
            ]
        )
    return Response(
        "﻿" + buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="piloto-comparacion.csv"'},
    )


# --- Incidencias -----------------------------------------------------------------------------


@router.get("/incidencias/nueva", response_class=HTMLResponse)
def incidencia_form(request: Request, pantalla: str = "", _u: Usuario = Depends(usuario_actual)):
    return PLANTILLAS.TemplateResponse(
        request,
        "piloto/incidencia_nueva.html",
        {"pantalla": _pantalla_segura(pantalla), "gravedades": GRAVEDADES},
    )


@router.post("/incidencias")
def incidencia_crear(
    request: Request,
    descripcion: str = Form(""),
    gravedad: str = Form(""),
    pantalla: str = Form(""),
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    destino = _pantalla_segura(pantalla) or "/"
    try:
        i = reportar(sesion, u, descripcion, gravedad, _pantalla_segura(pantalla))
        sesion.commit()
        avisar(request, f"Gracias. Problema #{i.id} anotado para el dueño.")
    except ErrorPiloto as e:
        sesion.rollback()
        avisar(request, str(e), "error")
        destino = "/incidencias/nueva"
        if _pantalla_segura(pantalla):
            destino += "?pantalla=" + quote(_pantalla_segura(pantalla), safe="/")
    return RedirectResponse(destino, status_code=303)


@router.get("/incidencias", response_class=HTMLResponse)
def incidencias_lista(
    request: Request,
    _yo: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    return PLANTILLAS.TemplateResponse(
        request,
        "piloto/incidencias.html",
        {"incidencias": incidencias(sesion), "gravedades": GRAVEDADES},
    )


@router.post("/incidencias/{incidencia_id}/resolver")
def incidencia_resolver(
    request: Request,
    incidencia_id: int,
    resolucion: str = Form(""),
    yo: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    i = sesion.get(Incidencia, incidencia_id)
    if i is None:
        raise HTTPException(404, "Incidencia no encontrada")
    try:
        resolver(sesion, yo, i, resolucion)
        sesion.commit()
        avisar(request, f"Problema #{i.id} resuelto.")
    except ErrorPiloto as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return RedirectResponse("/incidencias", status_code=303)
