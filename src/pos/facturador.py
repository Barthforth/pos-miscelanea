"""Timbrado de la factura global con un proveedor (fase 16).

`FacturadorBase` es el contrato. Implementaciones:
- `FacturadorSinConexion`: nunca sale a internet (lo que hay si no se configura nada).
- `FacturadorSimulado`: tampoco sale a internet; inventa un UUID para practicar. Su XML dice
  SIMULADO y no es un comprobante fiscal.
- `FacturadorFacturama`: API Web de Facturama (un solo emisor: la cuenta del dueño, con su CSD
  cargado en el panel de Facturama). Con el sandbox los CFDI son de prueba, sin validez.

Reglas que protegen al dueño:
- Solo se envían los montos **ya congelados** de cada ticket (D-012); aquí no se calcula IVA.
- Si la conexión se corta **después** de enviar, la global queda «por verificar»: antes de
  volver a enviar se busca la serie-folio en el proveedor, para no timbrar dos veces.
- Si el proveedor rechaza el comprobante, no se timbró: la global sigue preparada, con el error.
"""

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
import uuid as uuidlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from pos.dinero import a_decimal
from pos.factura_global import (
    AVISO,
    NOMBRE_PUBLICO,
    RFC_PUBLICO,
    ErrorFacturaGlobal,
    Prefactura,
    canceladas_despues,
    prefactura_de,
    xml_sin_timbrar,
)
from pos.modelos import FacturaGlobal, Usuario, ahora_utc

URL_PRUEBAS = "https://apisandbox.facturama.mx"
URL_PRODUCCION = "https://api.facturama.mx"
# Motivos de cancelación del SAT (CFDI 4.0) que ofrece el POS. El 01 (con sustitución) no está:
# pide timbrar primero la global que la reemplaza (propuesta D-083, confirmar con el contador).
MOTIVOS_CANCELACION = {"02": "Comprobante emitido con errores sin relación"}
TEXTO_FALTA_XML = "Falta bajar el XML timbrado (usa «Bajar XML del proveedor»)."


class ErrorFacturador(Exception):
    """El proveedor rechazó la petición: **no** se timbró ni se canceló."""


class ErrorConexion(ErrorFacturador):
    """No hubo respuesta completa del proveedor.

    `incierto` es verdadero si la petición pudo haber llegado (se cortó al esperar la
    respuesta): entonces el comprobante quizá sí se timbró.
    """

    def __init__(self, mensaje: str, incierto: bool):
        super().__init__(mensaje)
        self.incierto = incierto


class ErrorVerificacion(ErrorFacturador):
    """No se pudo confirmar si un intento anterior se timbró; no se vuelve a enviar."""


@dataclass(frozen=True)
class Comprobante:
    """La factura global lista para timbrar (montos congelados)."""

    pf: Prefactura
    serie: str
    folio: int
    fecha: datetime  # hora local de emisión


@dataclass(frozen=True)
class ResultadoTimbrado:
    uuid: str
    pac_id: str
    total_centavos: int | None = None  # el total que reporta el proveedor, para cotejar
    xml: bytes | None = None  # None si se timbró pero no se pudo bajar el XML todavía


@dataclass(frozen=True)
class ResultadoCancelacion:
    cancelada: bool  # False: el SAT aún no la confirma
    estado: str  # como lo reporta el proveedor
    acuse: bytes | None = None


class FacturadorBase(ABC):
    nombre: str = "base"
    conectado: bool = False
    pruebas: bool = False  # sus CFDI no tienen validez fiscal
    descripcion: str = ""

    @abstractmethod
    def timbrar(self, c: Comprobante) -> ResultadoTimbrado:
        """Sella y timbra. Lanza `ErrorFacturador` (rechazo) o `ErrorConexion`."""

    def buscar(self, serie: str, folio: int) -> ResultadoTimbrado | None:
        """El comprobante vigente con esa serie-folio, si ya se timbró."""
        raise ErrorFacturador(f"{self.nombre}: no puede buscar comprobantes.")

    def descargar_xml(self, pac_id: str) -> bytes:
        raise ErrorFacturador(f"{self.nombre}: no puede descargar el XML.")

    def cancelar(self, pac_id: str, uuid: str, motivo: str) -> ResultadoCancelacion:
        raise ErrorFacturador(f"{self.nombre}: no puede cancelar.")


class FacturadorSinConexion(FacturadorBase):
    nombre = "sin conexión"
    conectado = False

    def __init__(self, descripcion: str = ""):
        self.descripcion = descripcion or (
            "El timbrado no está configurado (POS_FACTURADOR vacío). Mientras, descarga el XML "
            "sin timbrar para revisarlo con el contador."
        )

    def timbrar(self, c: Comprobante) -> ResultadoTimbrado:
        raise ErrorFacturador(self.descripcion)


# --- Simulado ---------------------------------------------------------------------------------


AVISO_SIMULADO = "SIMULADO: no es un CFDI, no se envió al SAT ni a ningún proveedor."


class FacturadorSimulado(FacturadorBase):
    """Para practicar sin internet. `falla`: None, "sin_internet" (nunca llega) o "incierto"
    (sí «timbra», pero se corta antes de responder)."""

    nombre = "simulado"
    conectado = True
    pruebas = True

    def __init__(self, falla: str | None = None):
        self.falla = falla
        self.emitidos: dict[tuple[str, int], ResultadoTimbrado] = {}
        self.cancelados: set[str] = set()
        self.descripcion = "Simulado: no sale a internet; los UUID son inventados." + (
            " Configurado para fallar como si no hubiera internet." if falla else ""
        )

    def timbrar(self, c: Comprobante) -> ResultadoTimbrado:
        if self.falla == "sin_internet":
            raise ErrorConexion("No hay conexión a internet (simulado).", incierto=False)
        uuid = str(uuidlib.uuid4()).upper()
        xml = xml_sin_timbrar(c.pf, c.serie, c.folio, c.fecha)
        xml = xml.replace(
            f"{AVISO} Falta sello, certificado y timbre fiscal digital.", AVISO_SIMULADO
        )
        xml = xml.replace(
            "</cfdi:Comprobante>",
            f'  <cfdi:Complemento><Simulado UUID="{uuid}" /></cfdi:Complemento>\n'
            "</cfdi:Comprobante>",
        )
        r = ResultadoTimbrado(uuid, f"SIM-{uuid[:8]}", c.pf.total, xml.encode("utf-8"))
        self.emitidos[(c.serie, c.folio)] = r
        if self.falla == "incierto":
            raise ErrorConexion("Se cortó la conexión esperando la respuesta (simulado).", True)
        return r

    def buscar(self, serie: str, folio: int) -> ResultadoTimbrado | None:
        if self.falla == "sin_internet":
            raise ErrorConexion("No hay conexión a internet (simulado).", incierto=False)
        r = self.emitidos.get((serie, folio))
        return r if r and r.uuid not in self.cancelados else None

    def descargar_xml(self, pac_id: str) -> bytes:
        for r in self.emitidos.values():
            if r.pac_id == pac_id and r.xml:
                return r.xml
        raise ErrorFacturador("No existe ese comprobante (simulado).")

    def cancelar(self, pac_id: str, uuid: str, motivo: str) -> ResultadoCancelacion:
        if self.falla == "sin_internet":
            raise ErrorConexion("No hay conexión a internet (simulado).", incierto=False)
        self.cancelados.add(uuid)
        return ResultadoCancelacion(True, "canceled", f"<Acuse simulado UUID='{uuid}'/>".encode())


# --- Facturama --------------------------------------------------------------------------------


def _numero(centavos: int) -> float:
    """Monto para el JSON. Con dos decimales, el float se escribe exacto (p. ej. 15.52)."""
    return float(a_decimal(centavos))


def _impuesto(base: int, tasa: float, importe: int) -> dict:
    return {
        "Name": "IVA",
        "Base": _numero(base),
        "Rate": tasa,
        "Total": _numero(importe),
        "IsRetention": False,
    }


def _impuestos(base16: int, iva16: int, base0: int) -> list[dict]:
    t = []
    if base16:
        t.append(_impuesto(base16, 0.16, iva16))
    if base0:
        t.append(_impuesto(base0, 0.0, 0))  # tasa 0%: siempre «Tasa», nunca «Exento»
    return t


def json_global(c: Comprobante) -> dict:
    """Cuerpo para POST /3/cfdis (API Web, CFDI 4.0). Mismos datos que `xml_sin_timbrar`."""
    pf, cfg, p = c.pf, c.pf.cfg, c.pf.periodo
    return {
        "NameId": "1",  # «Factura»
        "Serie": c.serie,
        "Folio": str(c.folio),
        "Date": c.fecha.strftime("%Y-%m-%dT%H:%M:%S"),
        "CfdiType": "I",
        "Currency": "MXN",
        "PaymentForm": pf.forma_pago,
        "PaymentMethod": "PUE",
        "ExpeditionPlace": cfg.cp,
        "Exportation": "01",
        "GlobalInformation": {
            "Periodicity": p.periodicidad,
            "Months": f"{p.mes:02d}",
            "Year": str(p.anio),
        },
        "Receiver": {
            "Rfc": RFC_PUBLICO,
            "Name": NOMBRE_PUBLICO,
            "CfdiUse": "S01",
            "FiscalRegime": "616",
            "TaxZipCode": cfg.cp,
        },
        "Items": [
            {
                "ProductCode": "01010101",
                "IdentificationNumber": str(x.venta_id),
                "Description": "Venta",
                "Unit": "Actividad",
                "UnitCode": "ACT",
                "Quantity": 1,
                "UnitPrice": _numero(x.importe),
                "Subtotal": _numero(x.importe),
                "TaxObject": "02",
                "Taxes": _impuestos(x.base16, x.iva16, x.base0),
                "Total": _numero(x.importe + x.iva16),
            }
            for x in pf.conceptos
        ],
    }


def _mensaje_error(cuerpo: bytes) -> str:
    """Facturama responde {"Message": ..., "ModelState": {campo: [errores]}} (o texto)."""
    try:
        datos = json.loads(cuerpo.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return cuerpo.decode("utf-8", "replace").strip()[:300] or "sin detalle"
    if not isinstance(datos, dict):
        return str(datos)[:300]
    partes = [str(datos.get("Message") or "").strip()]
    for errores in (datos.get("ModelState") or {}).values():
        partes.extend(str(e) for e in (errores if isinstance(errores, list) else [errores]))
    return " ".join(p for p in partes if p)[:600] or "sin detalle"


def _centavos(valor) -> int | None:
    if valor is None:
        return None
    try:
        return int((Decimal(str(valor)) * 100).quantize(Decimal(1)))
    except (ArithmeticError, ValueError, TypeError):
        return None


class FacturadorFacturama(FacturadorBase):
    """API Web de Facturama (HTTP Basic con el usuario y la contraseña de la cuenta).

    Confirmado en la documentación: POST /3/cfdis y su respuesta (Id, Total,
    Complement.TaxStamp.Uuid). Tomado del SDK oficial y **por confirmar en el sandbox**:
    GET /cfdi/xml/issued/{id}, GET /cfdi?type=issued (búsqueda) y DELETE /cfdi/{id} (D-082).
    """

    conectado = True

    def __init__(
        self,
        usuario: str,
        contrasena: str,
        pruebas: bool = True,
        segundos: float = 40.0,
        abrir=urllib.request.urlopen,
    ):
        self.url = URL_PRUEBAS if pruebas else URL_PRODUCCION
        self.pruebas = pruebas
        self.nombre = "Facturama (pruebas)" if pruebas else "Facturama"
        self.descripcion = (
            "Facturama en modo de pruebas (sandbox): los CFDI no tienen validez fiscal."
            if pruebas
            else "Facturama en producción: los CFDI son reales y se reportan al SAT."
        )
        credencial = base64.b64encode(f"{usuario}:{contrasena}".encode()).decode("ascii")
        self._auth = f"Basic {credencial}"
        self.segundos = segundos
        self._abrir = abrir

    def _peticion(self, metodo: str, ruta: str, cuerpo: dict | None = None, **params):
        url = self.url + ruta
        if params:
            url += "?" + urllib.parse.urlencode(params)
        datos = json.dumps(cuerpo).encode("utf-8") if cuerpo is not None else None
        req = urllib.request.Request(url, data=datos, method=metodo)
        req.add_header("Authorization", self._auth)
        req.add_header("Accept", "application/json")
        if datos is not None:
            req.add_header("Content-Type", "application/json; charset=utf-8")
        try:
            with self._abrir(req, timeout=self.segundos) as r:
                crudo = r.read()
        except urllib.error.HTTPError as e:
            detalle = _mensaje_error(e.read() or b"")
            if e.code == 401:
                raise ErrorFacturador(
                    "Facturama rechazó el usuario o la contraseña (revisa el .env)."
                ) from e
            if e.code >= 500:
                raise ErrorConexion(
                    f"Facturama tuvo un error ({e.code}): {detalle}", incierto=metodo != "GET"
                ) from e
            raise ErrorFacturador(f"Facturama rechazó la petición ({e.code}): {detalle}") from e
        except urllib.error.URLError as e:
            # No se pudo ni conectar (sin internet, DNS, conexión rechazada): no llegó nada.
            raise ErrorConexion(f"No hay conexión con Facturama ({e.reason}).", False) from e
        except (TimeoutError, OSError) as e:
            # Se conectó y se cortó esperando la respuesta: pudo haber llegado.
            raise ErrorConexion(f"Se cortó la conexión con Facturama ({e}).", True) from e
        if not crudo.strip():
            return {}
        try:
            return json.loads(crudo.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            raise ErrorConexion("Facturama respondió algo que no se entiende.", True) from e

    def timbrar(self, c: Comprobante) -> ResultadoTimbrado:
        r = self._peticion("POST", "/3/cfdis", json_global(c))
        try:
            pac_id = str(r["Id"])
            uuid = str(r["Complement"]["TaxStamp"]["Uuid"]).upper()
        except (KeyError, TypeError) as e:
            raise ErrorConexion(
                "Facturama respondió sin UUID; puede que sí se haya timbrado.", incierto=True
            ) from e
        return ResultadoTimbrado(uuid, pac_id, _centavos(r.get("Total")), self._xml_o_nada(pac_id))

    def _xml_o_nada(self, pac_id: str) -> bytes | None:
        try:
            return self.descargar_xml(pac_id)
        except ErrorFacturador:
            return None  # ya está timbrado: el XML se baja después con el botón

    def descargar_xml(self, pac_id: str) -> bytes:
        r = self._peticion("GET", f"/cfdi/xml/issued/{urllib.parse.quote(pac_id, safe='')}")
        try:
            return base64.b64decode(r["Content"])
        except (KeyError, TypeError, ValueError) as e:
            raise ErrorFacturador("Facturama no regresó el XML.") from e

    def buscar(self, serie: str, folio: int) -> ResultadoTimbrado | None:
        r = self._peticion(
            "GET", "/cfdi", type="issued", folioStart=str(folio), folioEnd=str(folio)
        )
        if not isinstance(r, list):
            raise ErrorVerificacion("Facturama no regresó la lista de comprobantes.")
        for x in r:
            if not isinstance(x, dict):
                continue
            if str(x.get("Serie", "")) != serie or str(x.get("Folio", "")) != str(folio):
                continue
            if str(x.get("Status", "")).lower() in ("canceled", "cancelado", "cancelada"):
                continue
            pac_id, uuid = x.get("Id"), x.get("Uuid")
            if not pac_id or not uuid:
                raise ErrorVerificacion("Facturama encontró el folio pero sin UUID.")
            return ResultadoTimbrado(
                str(uuid).upper(),
                str(pac_id),
                _centavos(x.get("Total")),
                self._xml_o_nada(str(pac_id)),
            )
        return None

    def cancelar(self, pac_id: str, uuid: str, motivo: str) -> ResultadoCancelacion:
        r = self._peticion(
            "DELETE",
            f"/cfdi/{urllib.parse.quote(pac_id, safe='')}",
            type="issued",
            motive=motivo,
        )
        r = r if isinstance(r, dict) else {}
        estado = str(r.get("Status") or "")
        acuse = None
        if r.get("AcuseXmlBase64"):
            try:
                acuse = base64.b64decode(r["AcuseXmlBase64"])
            except ValueError:
                acuse = None
        cancelada = estado.lower() in ("canceled", "cancelado", "cancelada")
        return ResultadoCancelacion(cancelada, estado or "sin estado", acuse)


def crear_facturador(ajustes) -> FacturadorBase:
    modo = (ajustes.facturador or "").strip().lower()
    if not modo:
        return FacturadorSinConexion()
    if modo == "simulado":
        return FacturadorSimulado()
    if modo == "simulado-sin-internet":
        return FacturadorSimulado(falla="sin_internet")
    if modo in ("facturama-pruebas", "facturama"):
        usuario = ajustes.facturama_usuario.strip()
        contrasena = ajustes.facturama_contrasena.get_secret_value()
        if not usuario or not contrasena:
            return FacturadorSinConexion(
                "Falta POS_FACTURAMA_USUARIO o POS_FACTURAMA_CONTRASENA en el .env: "
                "el timbrado queda sin conexión."
            )
        return FacturadorFacturama(
            usuario, contrasena, modo == "facturama-pruebas", ajustes.facturador_segundos
        )
    return FacturadorSinConexion(
        f"POS_FACTURADOR={ajustes.facturador!r} no se reconoce (usa facturama-pruebas, "
        "facturama o simulado): el timbrado queda sin conexión."
    )


# --- Operaciones sobre la factura global ------------------------------------------------------


def _carpeta(fg: FacturaGlobal, pruebas: bool) -> Path:
    # Los de prueba van aparte para que nunca se confundan con los CFDI reales.
    return Path("cfdi_pruebas" if pruebas else "cfdi_emitidos") / str(fg.anio)


def _guardar_xml(fg: FacturaGlobal, xml: bytes, data_dir: Path) -> None:
    rel = _carpeta(fg, fg.timbrado_pruebas) / f"{fg.uuid}.xml"
    destino = data_dir / rel
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(xml)
    fg.archivo_xml = rel.as_posix()


def _registrar_timbrado(
    fg: FacturaGlobal, r: ResultadoTimbrado, pruebas: bool, data_dir: Path
) -> None:
    fg.estado = "timbrada"
    fg.uuid = r.uuid.upper()
    fg.pac_id = r.pac_id
    fg.timbrada_en = ahora_utc()
    fg.timbrado_pruebas = pruebas
    fg.por_verificar = False
    avisos = []
    if r.xml:
        _guardar_xml(fg, r.xml, data_dir)
    else:
        avisos.append(TEXTO_FALTA_XML)
    if r.total_centavos is not None and r.total_centavos != fg.total_centavos:
        avisos.append(
            f"El total timbrado (${a_decimal(r.total_centavos)}) no coincide con el preparado "
            f"(${a_decimal(fg.total_centavos)}): revísalo con el contador."
        )
    fg.error_timbrado = " ".join(avisos) or None


def timbrar_global(
    sesion: Session,
    fg: FacturaGlobal,
    facturador: FacturadorBase,
    usuario: Usuario,
    data_dir: Path,
    zona: str,
    forzar: bool = False,
) -> FacturaGlobal:
    """Timbra una global preparada.

    Errores de reglas → `ErrorFacturaGlobal` sin tocar nada. Errores del proveedor →
    `ErrorFacturador` **después** de anotar el intento en la global (el que llama debe hacer
    commit para que la cola guarde el intento). `forzar` envía aunque esté «por verificar»: solo
    cuando el dueño ya revisó en el panel del proveedor que esa serie-folio no existe.
    """
    if not usuario.es_dueno:
        raise ErrorFacturaGlobal("Solo el dueño timbra.")
    if fg.estado != "preparada":
        raise ErrorFacturaGlobal("Solo se timbra una factura global preparada.")
    if canceladas_despues(fg):
        raise ErrorFacturaGlobal(
            "Hay ventas canceladas después de preparar: descarta y vuelve a preparar."
        )
    pf = prefactura_de(sesion, fg)
    if not pf.lista:
        raise ErrorFacturaGlobal(" ".join(pf.errores))
    if pf.total != fg.total_centavos:
        raise ErrorFacturaGlobal(
            "Los tickets ya no suman lo que se preparó: descarta y vuelve a preparar."
        )
    if not facturador.conectado:
        raise ErrorFacturador(facturador.descripcion)

    fg.intentos_timbrado += 1
    fg.intento_timbrado_en = ahora_utc()
    r = None
    if fg.por_verificar and not forzar:
        try:
            r = facturador.buscar(fg.serie, fg.folio)
        except ErrorFacturador as e:
            fg.error_timbrado = f"No se pudo verificar el intento anterior: {e}"
            raise ErrorVerificacion(
                f"No se pudo verificar si el intento anterior sí se timbró ({e}). No se volvió "
                f"a enviar. Busca la serie-folio {fg.serie}-{fg.folio} en el panel del "
                "proveedor; si no aparece, usa «Timbrar de todos modos»."
            ) from e
    if r is None:
        c = Comprobante(pf, fg.serie, fg.folio, datetime.now(ZoneInfo(zona)))
        try:
            r = facturador.timbrar(c)
        except ErrorConexion as e:
            fg.error_timbrado = str(e)
            fg.por_verificar = fg.por_verificar or e.incierto
            raise
        except ErrorFacturador as e:
            fg.error_timbrado = str(e)
            raise
    _registrar_timbrado(fg, r, facturador.pruebas, data_dir)
    sesion.flush()
    return fg


def bajar_xml(fg: FacturaGlobal, facturador: FacturadorBase, data_dir: Path) -> None:
    """Para una global timbrada cuyo XML no se pudo bajar al momento."""
    if fg.estado != "timbrada" or not fg.pac_id:
        raise ErrorFacturaGlobal("Solo una factura global timbrada tiene XML en el proveedor.")
    if fg.archivo_xml:
        raise ErrorFacturaGlobal("El XML ya está guardado.")
    if fg.timbrado_pruebas != facturador.pruebas or not facturador.conectado:
        raise ErrorFacturaGlobal("Se timbró con otro proveedor o modo; no se puede bajar aquí.")
    _guardar_xml(fg, facturador.descargar_xml(fg.pac_id), data_dir)
    if fg.error_timbrado:
        fg.error_timbrado = fg.error_timbrado.replace(TEXTO_FALTA_XML, "").strip() or None


def cancelar_global(
    sesion: Session,
    fg: FacturaGlobal,
    facturador: FacturadorBase,
    usuario: Usuario,
    motivo: str,
    nota: str,
    data_dir: Path,
) -> list[int]:
    """Cancela ante el SAT una global timbrada y libera sus ventas (para prepararlas de nuevo).

    Una global timbrada **de prueba** (sandbox o simulado) no existe ante el SAT: se cancela solo
    en el POS. Devuelve los tickets liberados.
    """
    if not usuario.es_dueno:
        raise ErrorFacturaGlobal("Solo el dueño cancela.")
    if fg.estado != "timbrada":
        raise ErrorFacturaGlobal("Solo se cancela una factura global timbrada.")
    if fg.cancelada_en is not None:
        raise ErrorFacturaGlobal("Ya está cancelada.")
    if motivo not in MOTIVOS_CANCELACION:
        raise ErrorFacturaGlobal("Elige el motivo de cancelación.")
    nota = " ".join((nota or "").split())
    if len(nota) < 3:
        raise ErrorFacturaGlobal("Escribe por qué se cancela.")
    acuse = None
    if not fg.timbrado_pruebas:
        if facturador.pruebas or not facturador.conectado:
            raise ErrorFacturaGlobal(
                "Esta factura es real: se cancela con Facturama en producción "
                "(POS_FACTURADOR=facturama)."
            )
        r = facturador.cancelar(fg.pac_id or "", fg.uuid or "", motivo)
        if not r.cancelada:
            raise ErrorFacturador(
                f"El SAT aún no confirma la cancelación (estado: {r.estado}). Vuelve a intentar "
                "más tarde; mientras, la factura sigue vigente."
            )
        acuse = r.acuse
    if acuse:
        rel = _carpeta(fg, fg.timbrado_pruebas) / f"{fg.uuid}_cancelacion.xml"
        (data_dir / rel).parent.mkdir(parents=True, exist_ok=True)
        (data_dir / rel).write_bytes(acuse)
        fg.acuse_cancelacion = rel.as_posix()
    liberadas = [v.id for v in fg.ventas]
    for v in list(fg.ventas):
        v.factura_global_id = None
    fg.cancelada_en = ahora_utc()
    fg.cancelada_por_id = usuario.id
    fg.motivo_cancelacion = motivo
    fg.nota_cancelacion = nota[:300]
    fg.ventas_liberadas = ",".join(str(i) for i in liberadas)
    sesion.flush()
    return liberadas
