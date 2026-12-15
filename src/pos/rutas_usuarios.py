"""Entrar/salir con PIN, configuración inicial (primer dueño) y administración de usuarios."""

import sys

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from pos.bitacora import anotar
from pos.deps import avisar, requiere_dueno, sesion_dep
from pos.modelos import Usuario
from pos.plantillas import PLANTILLAS
from pos.red import es_remoto, escucha_en_red, ips_de_la_red
from pos.usuarios import (
    CONTRASENA_MIN,
    ROLES,
    ErrorUsuario,
    autenticar,
    cambiar_activo,
    cambiar_pin,
    crear_usuario,
    hay_usuarios,
    poner_contrasena,
    quitar_contrasena,
    todos,
    usuarios_activos,
)

router = APIRouter()


def _siguiente_seguro(siguiente: str | None) -> str:
    # Solo rutas locales: evita redirecciones a otros sitios.
    if siguiente and siguiente.startswith("/") and not siguiente.startswith("//"):
        return siguiente
    return "/caja"


@router.get("/configuracion-inicial", response_class=HTMLResponse)
def inicial_form(request: Request, sesion: Session = Depends(sesion_dep)):
    if hay_usuarios(sesion):
        return RedirectResponse("/entrar", status_code=303)
    return PLANTILLAS.TemplateResponse(request, "usuarios/inicial.html", {"error": None})


@router.post("/configuracion-inicial", response_class=HTMLResponse)
def inicial(
    request: Request,
    nombre: str = Form(""),
    pin: str = Form(""),
    pin2: str = Form(""),
    sesion: Session = Depends(sesion_dep),
):
    if hay_usuarios(sesion):
        return RedirectResponse("/entrar", status_code=303)
    try:
        if pin != pin2:
            raise ErrorUsuario("Los PIN no coinciden.")
        u = crear_usuario(sesion, nombre, "dueno", pin)
        sesion.commit()
    except ErrorUsuario as e:
        sesion.rollback()
        return PLANTILLAS.TemplateResponse(
            request, "usuarios/inicial.html", {"error": str(e), "nombre": nombre}, 422
        )
    request.session.clear()
    request.session["uid"] = u.id
    avisar(request, f"Bienvenido, {u.nombre}. Ya puedes cargar el catálogo y cobrar.")
    return RedirectResponse("/", status_code=303)


@router.get("/entrar", response_class=HTMLResponse)
def entrar_form(request: Request, siguiente: str = "", sesion: Session = Depends(sesion_dep)):
    if not hay_usuarios(sesion):
        return RedirectResponse("/configuracion-inicial", status_code=303)
    return PLANTILLAS.TemplateResponse(
        request,
        "usuarios/entrar.html",
        {"usuarios": usuarios_activos(sesion), "siguiente": siguiente, "error": None},
    )


@router.post("/entrar", response_class=HTMLResponse)
def entrar(
    request: Request,
    usuario_id: int = Form(0),
    pin: str = Form(""),
    siguiente: str = Form(""),
    sesion: Session = Depends(sesion_dep),
):
    try:
        u = autenticar(sesion, usuario_id, pin, request.app.state.bloqueos)
    except ErrorUsuario as e:
        intento = sesion.get(Usuario, usuario_id) if usuario_id else None
        if intento is not None:
            request.state.bitacora_uid = intento.id
        anotar(request, f"{intento.nombre if intento else 'Usuario no válido'}: {e}")
        return PLANTILLAS.TemplateResponse(
            request,
            "usuarios/entrar.html",
            {
                "usuarios": usuarios_activos(sesion),
                "siguiente": siguiente,
                "error": str(e),
                "elegido": usuario_id,
            },
            401,
        )
    request.session.clear()  # evita fijación de sesión
    request.session["uid"] = u.id
    anotar(request, u.nombre)
    return RedirectResponse(_siguiente_seguro(siguiente), status_code=303)


@router.post("/salir")
def salir(request: Request):
    movil = request.session.get("movil") or es_remoto(request)
    request.session.clear()
    return RedirectResponse("/m/entrar" if movil else "/entrar", status_code=303)


@router.get("/usuarios", response_class=HTMLResponse)
def lista(
    request: Request, yo: Usuario = Depends(requiere_dueno), sesion: Session = Depends(sesion_dep)
):
    puerto = request.url.port or 80
    ips = ips_de_la_red()
    return PLANTILLAS.TemplateResponse(
        request,
        "usuarios/lista.html",
        {
            "usuarios": todos(sesion),
            "roles": ROLES,
            "direcciones": [f"http://{ip}:{puerto}/m" for ip in ips],
            "en_red": escucha_en_red(ips[0], puerto) if ips else False,
            "puerto": puerto,
            "windows": sys.platform == "win32",
            "contrasena_min": CONTRASENA_MIN,
        },
    )


@router.post("/usuarios")
def crear(
    request: Request,
    nombre: str = Form(""),
    rol: str = Form("cajero"),
    pin: str = Form(""),
    yo: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    try:
        u = crear_usuario(sesion, nombre, rol, pin)
        sesion.commit()
        avisar(request, f"Usuario «{u.nombre}» creado.")
    except ErrorUsuario as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return RedirectResponse("/usuarios", status_code=303)


@router.post("/usuarios/{usuario_id}/pin")
def nuevo_pin(
    request: Request,
    usuario_id: int,
    pin: str = Form(""),
    yo: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    u = sesion.get(Usuario, usuario_id)
    try:
        if u is None:
            raise ErrorUsuario("Usuario no encontrado.")
        cambiar_pin(sesion, u, pin)
        sesion.commit()
        avisar(request, f"PIN de «{u.nombre}» actualizado.")
    except ErrorUsuario as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return RedirectResponse("/usuarios", status_code=303)


@router.post("/usuarios/{usuario_id}/activo")
def activo(
    request: Request,
    usuario_id: int,
    activo: str = Form("0"),
    yo: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    u = sesion.get(Usuario, usuario_id)
    try:
        if u is None:
            raise ErrorUsuario("Usuario no encontrado.")
        cambiar_activo(sesion, u, activo == "1")
        sesion.commit()
        avisar(request, f"«{u.nombre}» {'activado' if u.activo else 'desactivado'}.")
    except ErrorUsuario as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return RedirectResponse("/usuarios", status_code=303)


@router.post("/usuarios/{usuario_id}/contrasena")
def contrasena_movil(
    request: Request,
    usuario_id: int,
    contrasena: str = Form(""),
    contrasena2: str = Form(""),
    quitar: str = Form(""),
    yo: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    u = sesion.get(Usuario, usuario_id)
    try:
        if u is None:
            raise ErrorUsuario("Usuario no encontrado.")
        if quitar:
            quitar_contrasena(sesion, u)
            mensaje = f"«{u.nombre}» ya no puede entrar desde el celular."
        else:
            poner_contrasena(sesion, u, contrasena, contrasena2)
            mensaje = f"Contraseña para el celular de «{u.nombre}» guardada."
        sesion.commit()
        avisar(request, mensaje)
    except ErrorUsuario as e:
        sesion.rollback()
        avisar(request, str(e), "error")
    return RedirectResponse("/usuarios", status_code=303)
