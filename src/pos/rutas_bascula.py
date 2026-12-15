"""Báscula (fase 11): lectura desde la caja y página de diagnóstico para el dueño."""

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse

from pos.bascula import ErrorBascula, Lectura, puertos_disponibles
from pos.deps import requiere_dueno, usuario_actual
from pos.modelos import Usuario
from pos.plantillas import PLANTILLAS

router = APIRouter()


async def _leer(request: Request) -> Lectura:
    # La lectura espera al puerto serie (hasta unos segundos): fuera del ciclo de eventos.
    return await run_in_threadpool(request.app.state.bascula.leer)


@router.get("/caja/bascula")
async def pesar(request: Request, _u: Usuario = Depends(usuario_actual)):
    """Peso actual para llenar «Cant./kg». No agrega nada al ticket."""
    try:
        lectura = await _leer(request)
    except ErrorBascula as e:
        return JSONResponse({"ok": False, "mensaje": str(e)})
    if lectura.gramos <= 0:
        return JSONResponse({"ok": False, "mensaje": "Pon el producto en la báscula."})
    mensaje = f"Peso leído: {lectura.kg} kg. Revísalo y agrega."
    return JSONResponse({"ok": True, "kg": lectura.kg, "mensaje": mensaje})


def _pagina(request: Request, resultado: dict | None = None) -> HTMLResponse:
    a = request.app.state.ajustes
    return PLANTILLAS.TemplateResponse(
        request,
        "bascula/bascula.html",
        {
            "bascula": request.app.state.bascula,
            "ajustes": a,
            "puertos": puertos_disponibles(),
            "resultado": resultado,
        },
    )


@router.get("/bascula", response_class=HTMLResponse)
def bascula(request: Request, _u: Usuario = Depends(requiere_dueno)):
    return _pagina(request)


@router.post("/bascula/probar", response_class=HTMLResponse)
async def probar(request: Request, _u: Usuario = Depends(requiere_dueno)):
    try:
        lectura = await _leer(request)
        resultado = {
            "ok": True,
            "kg": lectura.kg,
            "estable": {True: "Sí", False: "No", None: "La báscula no lo indica"}[lectura.estable],
            "crudo": lectura.crudo,
        }
    except ErrorBascula as e:
        resultado = {"ok": False, "mensaje": str(e)}
    return _pagina(request, resultado)
