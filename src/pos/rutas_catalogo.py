"""Pantallas y API del catálogo.

Pantallas (HTML, sin JavaScript): /catalogo, /catalogo/nuevo, /catalogo/{id}/editar,
/catalogo/importar, /catalogo/plantilla.csv
API (JSON): /api/productos, /api/productos/codigo/{codigo}, /api/productos/{id}

Permisos: consultar requiere sesión (dueño o cajero); crear, editar e importar, solo el dueño.
"""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from pos.catalogo import (
    COLUMNAS_CSV,
    ErrorCatalogo,
    ProductoEntrada,
    actualizar_producto,
    buscar_productos,
    contar_sin_confirmar,
    crear_producto,
    decodificar,
    errores_legibles,
    importar_csv,
    plantilla_csv,
    por_codigo,
)
from pos.deps import avisar, requiere_dueno, sesion_dep, usuario_actual
from pos.dinero import a_decimal, a_texto
from pos.modelos import CambioProducto, Producto, Usuario
from pos.plantillas import PLANTILLAS

router = APIRouter()

CASILLAS = ("tasa_confirmada", "activo", "boton_rapido")


def producto_a_dict(p: Producto) -> dict:
    return {
        "id": p.id,
        "nombre": p.nombre,
        "codigo_barras": p.codigo_barras,
        "codigo_interno": p.codigo_interno,
        "categoria": p.categoria.nombre if p.categoria else None,
        "unidad_venta": p.unidad_venta,
        "precio_centavos": p.precio_centavos,
        "precio": a_texto(p.precio_centavos),
        "costo_centavos": p.costo_centavos,
        "tasa_iva": p.tasa_iva,
        "tasa_confirmada": p.tasa_confirmada,
        "clave_prod_serv": p.clave_prod_serv,
        "clave_unidad": p.clave_unidad,
        "unidades_por_caja": p.unidades_por_caja,
        "activo": p.activo,
        "boton_rapido": p.boton_rapido,
    }


def producto_a_form(p: Producto) -> dict:
    return {
        "nombre": p.nombre,
        "codigo_barras": p.codigo_barras or "",
        "codigo_interno": p.codigo_interno or "",
        "categoria": p.categoria.nombre if p.categoria else "",
        "unidad_venta": p.unidad_venta,
        "precio": str(a_decimal(p.precio_centavos)),
        "costo": "" if p.costo_centavos is None else str(a_decimal(p.costo_centavos)),
        "tasa_iva": p.tasa_iva,
        "tasa_confirmada": p.tasa_confirmada,
        "clave_prod_serv": p.clave_prod_serv or "",
        "clave_unidad": p.clave_unidad or "",
        "unidades_por_caja": "" if p.unidades_por_caja is None else str(p.unidades_por_caja),
        "activo": p.activo,
        "boton_rapido": p.boton_rapido,
    }


async def _leer_formulario(request: Request) -> dict:
    form = await request.form()
    datos = {k: v for k, v in form.items() if isinstance(v, str)}
    # Las casillas desmarcadas no llegan en el formulario.
    for casilla in CASILLAS:
        datos[casilla] = casilla in form
    return datos


def _form(
    request: Request,
    valores: dict,
    errores: list[str],
    producto: Producto | None,
    status: int = 200,
    cambios: list[CambioProducto] | None = None,
):
    return PLANTILLAS.TemplateResponse(
        request,
        "catalogo/form.html",
        {"v": valores, "errores": errores, "producto": producto, "cambios": cambios or []},
        status_code=status,
    )


# --- Pantallas ------------------------------------------------------------------------------


@router.get("/catalogo", response_class=HTMLResponse)
def lista(
    request: Request,
    q: str = "",
    sin_confirmar: bool = False,
    inactivos: bool = False,
    u: Usuario = Depends(usuario_actual),
    sesion: Session = Depends(sesion_dep),
):
    productos = buscar_productos(
        sesion, q, solo_sin_confirmar=sin_confirmar, incluir_inactivos=inactivos
    )
    return PLANTILLAS.TemplateResponse(
        request,
        "catalogo/lista.html",
        {
            "productos": productos,
            "q": q,
            "sin_confirmar": sin_confirmar,
            "inactivos": inactivos,
            "pendientes": contar_sin_confirmar(sesion),
        },
    )


@router.get("/catalogo/nuevo", response_class=HTMLResponse)
def nuevo(request: Request, u: Usuario = Depends(requiere_dueno)):
    return _form(request, {"activo": True, "unidad_venta": "pieza"}, [], None)


@router.post("/catalogo/nuevo", response_class=HTMLResponse)
async def crear(
    request: Request, u: Usuario = Depends(requiere_dueno), sesion: Session = Depends(sesion_dep)
):
    datos = await _leer_formulario(request)
    try:
        p = crear_producto(sesion, ProductoEntrada.model_validate(datos))
        sesion.commit()
    except ValidationError as e:
        return _form(request, datos, errores_legibles(e), None, 422)
    except ErrorCatalogo as e:
        sesion.rollback()
        return _form(request, datos, [str(e)], None, 409)
    avisar(request, f"Producto «{p.nombre}» creado.")
    return RedirectResponse("/catalogo", status_code=303)


@router.get("/catalogo/{producto_id}/editar", response_class=HTMLResponse)
def editar(
    request: Request,
    producto_id: int,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    p = sesion.get(Producto, producto_id)
    if p is None:
        raise HTTPException(404, "Producto no encontrado")
    cambios = sesion.scalars(
        select(CambioProducto)
        .where(CambioProducto.producto_id == p.id)
        .order_by(CambioProducto.id.desc())
        .limit(20)
    ).all()
    return _form(request, producto_a_form(p), [], p, cambios=list(cambios))


@router.post("/catalogo/{producto_id}/editar", response_class=HTMLResponse)
async def guardar(
    request: Request,
    producto_id: int,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    p = sesion.get(Producto, producto_id)
    if p is None:
        raise HTTPException(404, "Producto no encontrado")
    datos = await _leer_formulario(request)
    try:
        actualizar_producto(sesion, p, ProductoEntrada.model_validate(datos))
        sesion.commit()
    except ValidationError as e:
        return _form(request, datos, errores_legibles(e), p, 422)
    except ErrorCatalogo as e:
        sesion.rollback()
        return _form(request, datos, [str(e)], p, 409)
    avisar(request, f"Producto «{p.nombre}» guardado.")
    return RedirectResponse("/catalogo", status_code=303)


@router.get("/catalogo/plantilla.csv")
def plantilla(u: Usuario = Depends(usuario_actual)):
    # BOM para que Excel en español abra bien los acentos.
    return Response(
        "﻿" + plantilla_csv(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="plantilla_catalogo.csv"'},
    )


@router.get("/catalogo/importar", response_class=HTMLResponse)
def importar_form(request: Request, u: Usuario = Depends(requiere_dueno)):
    return PLANTILLAS.TemplateResponse(
        request, "catalogo/importar.html", {"resultado": None, "columnas": COLUMNAS_CSV}
    )


@router.post("/catalogo/importar", response_class=HTMLResponse)
async def importar(
    request: Request, u: Usuario = Depends(requiere_dueno), sesion: Session = Depends(sesion_dep)
):
    form = await request.form()
    archivo = form.get("archivo")
    if isinstance(archivo, UploadFile) and archivo.filename:
        texto = decodificar(await archivo.read())
    else:
        texto = str(form.get("contenido") or "")
    aplicar = form.get("aplicar") == "1"
    contexto: dict = {"columnas": COLUMNAS_CSV, "contenido": texto, "resultado": None}
    if not texto.strip():
        contexto["error"] = "Selecciona un archivo CSV."
        return PLANTILLAS.TemplateResponse(request, "catalogo/importar.html", contexto, 422)
    try:
        resultado = importar_csv(sesion, texto, aplicar=aplicar)
        if resultado.aplicado:
            sesion.commit()
        else:
            sesion.rollback()
    except ErrorCatalogo as e:
        sesion.rollback()
        contexto["error"] = str(e)
        return PLANTILLAS.TemplateResponse(request, "catalogo/importar.html", contexto, 422)
    contexto["resultado"] = resultado
    return PLANTILLAS.TemplateResponse(request, "catalogo/importar.html", contexto)


# --- API JSON -------------------------------------------------------------------------------


@router.get("/api/productos")
def api_lista(
    q: str = "", u: Usuario = Depends(usuario_actual), sesion: Session = Depends(sesion_dep)
):
    return [producto_a_dict(p) for p in buscar_productos(sesion, q)]


@router.get("/api/productos/codigo/{codigo}")
def api_por_codigo(
    codigo: str, u: Usuario = Depends(usuario_actual), sesion: Session = Depends(sesion_dep)
):
    p = por_codigo(sesion, codigo)
    if p is None:
        raise HTTPException(404, f"No hay producto activo con código {codigo}")
    return producto_a_dict(p)


@router.post("/api/productos", status_code=201)
async def api_crear(
    request: Request, u: Usuario = Depends(requiere_dueno), sesion: Session = Depends(sesion_dep)
):
    try:
        p = crear_producto(sesion, ProductoEntrada.model_validate(await request.json()))
        sesion.commit()
    except ValidationError as e:
        return JSONResponse({"errores": errores_legibles(e)}, status_code=422)
    except ErrorCatalogo as e:
        sesion.rollback()
        return JSONResponse({"errores": [str(e)]}, status_code=409)
    return producto_a_dict(p)


@router.put("/api/productos/{producto_id}")
async def api_actualizar(
    producto_id: int,
    request: Request,
    u: Usuario = Depends(requiere_dueno),
    sesion: Session = Depends(sesion_dep),
):
    p = sesion.get(Producto, producto_id)
    if p is None:
        raise HTTPException(404, "Producto no encontrado")
    try:
        actualizar_producto(sesion, p, ProductoEntrada.model_validate(await request.json()))
        sesion.commit()
    except ValidationError as e:
        return JSONResponse({"errores": errores_legibles(e)}, status_code=422)
    except ErrorCatalogo as e:
        sesion.rollback()
        return JSONResponse({"errores": [str(e)]}, status_code=409)
    return producto_a_dict(p)
