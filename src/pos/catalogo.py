"""Catálogo de productos: validación, alta, edición, búsqueda e importación CSV.

Regla central: la tasa de IVA **siempre** la escribe una persona (la define el contador).
No hay valor por defecto ni se deduce de la categoría o del nombre. Además, cada producto
lleva la marca `tasa_confirmada`, que solo se activa cuando el contador la validó.
"""

import csv
import io
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from pos.dinero import de_texto
from pos.modelos import CambioProducto, Categoria, Producto


class ErrorCatalogo(ValueError):
    """Error de negocio del catálogo (mensaje listo para mostrar)."""


RE_CODIGO = re.compile(r"^[0-9A-Za-z\-]{3,32}$")
RE_CLAVE_PROD = re.compile(r"^\d{8}$")
RE_CLAVE_UNIDAD = re.compile(r"^[A-Z0-9]{2,3}$")

CLAVE_UNIDAD_POR_DEFECTO = {"pieza": "H87", "kg": "KGM"}  # catálogo c_ClaveUnidad del SAT

UNIDADES = {
    "pieza": "pieza",
    "pza": "pieza",
    "pz": "pieza",
    "h87": "pieza",
    "kg": "kg",
    "kilo": "kg",
    "kilogramo": "kg",
    "kgm": "kg",
}

VERDADERO = {"1", "si", "sí", "s", "true", "verdadero", "x", "on", "yes"}
FALSO = {"", "0", "no", "n", "false", "falso", "off"}

OPCIONALES = (
    "codigo_barras",
    "codigo_interno",
    "categoria",
    "costo",
    "clave_prod_serv",
    "clave_unidad",
    "unidades_por_caja",
)

ETIQUETAS = {
    "nombre": "Nombre",
    "codigo_barras": "Código de barras",
    "codigo_interno": "Código interno",
    "categoria": "Categoría",
    "unidad_venta": "Unidad de venta",
    "precio": "Precio",
    "costo": "Costo",
    "tasa_iva": "Tasa de IVA",
    "tasa_confirmada": "Tasa confirmada",
    "clave_prod_serv": "Clave SAT de producto",
    "clave_unidad": "Clave SAT de unidad",
    "unidades_por_caja": "Unidades por caja",
    "activo": "Activo",
    "boton_rapido": "Botón rápido en caja",
}


def _a_bool(v: object) -> bool:
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    t = str(v).strip().lower()
    if t in VERDADERO:
        return True
    if t in FALSO:
        return False
    raise ValueError(f"valor no reconocido: {v!r} (usa sí/no)")


def _monto(v: object) -> int:
    if not isinstance(v, str):
        raise ValueError('escribe el monto como texto en pesos, p. ej. "12.50"')
    try:
        return de_texto(v)
    except ValueError as e:
        raise ValueError(f"monto inválido: {v!r}") from e


class ProductoEntrada(BaseModel):
    """Datos de un producto tal como los captura una persona (formulario, CSV o API).

    `precio` y `costo` entran como texto en pesos ("12.50") y quedan como centavos (int).
    """

    model_config = ConfigDict(str_strip_whitespace=True)

    nombre: str = Field(min_length=1, max_length=120)
    codigo_barras: str | None = None
    codigo_interno: str | None = None
    categoria: str | None = Field(default=None, max_length=60)
    unidad_venta: Literal["pieza", "kg"]
    precio: int
    costo: int | None = None
    tasa_iva: Literal["16", "0"]
    tasa_confirmada: bool = False
    clave_prod_serv: str | None = None
    clave_unidad: str | None = None
    unidades_por_caja: int | None = Field(default=None, ge=1)
    activo: bool = True
    boton_rapido: bool = False

    @field_validator(*OPCIONALES, mode="before")
    @classmethod
    def _vacio_a_none(cls, v: object) -> object:
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator("codigo_barras", "codigo_interno")
    @classmethod
    def _codigo(cls, v: str | None) -> str | None:
        if v is not None and not RE_CODIGO.match(v):
            raise ValueError("solo letras, números y guiones (3 a 32 caracteres)")
        return v

    @field_validator("unidad_venta", mode="before")
    @classmethod
    def _unidad(cls, v: object) -> object:
        if isinstance(v, str):
            t = v.strip().lower()
            if not t:
                raise ValueError("es obligatoria (pieza o kg)")
            if t not in UNIDADES:
                raise ValueError(f"{v!r} no reconocida; usa pieza o kg")
            return UNIDADES[t]
        return v

    @field_validator("precio", mode="before")
    @classmethod
    def _precio(cls, v: object) -> int:
        if v is None or (isinstance(v, str) and not v.strip()):
            raise ValueError("es obligatorio")
        centavos = _monto(v)
        if centavos <= 0:
            raise ValueError("debe ser mayor que cero")
        return centavos

    @field_validator("costo", mode="before")
    @classmethod
    def _costo(cls, v: object) -> int | None:
        # Los validadores "before" corren en orden inverso: aquí aún pueden llegar vacíos.
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        centavos = _monto(v)
        if centavos < 0:
            raise ValueError("no puede ser negativo")
        return centavos

    @field_validator("tasa_iva", mode="before")
    @classmethod
    def _tasa(cls, v: object) -> str:
        if v is None or (isinstance(v, str) and not v.strip()):
            raise ValueError("es obligatoria y la define el contador (16 o 0)")
        if not isinstance(v, str):
            raise ValueError('escríbela como texto: "16" o "0"')
        t = v.strip().lower().replace("%", "").replace(" ", "")
        if t.startswith("exent"):
            raise ValueError("'exento' no aplica en este catálogo; usa 16 o 0 según el contador")
        try:
            d = Decimal(t)
        except InvalidOperation as e:
            raise ValueError(f"{v!r} no reconocida; usa 16 o 0") from e
        if d in (Decimal(16), Decimal("0.16")):
            return "16"
        if d == 0:
            return "0"
        raise ValueError(f"tasa {v!r} no permitida; solo 16 o 0")

    @field_validator("tasa_confirmada", "activo", "boton_rapido", mode="before")
    @classmethod
    def _bool(cls, v: object) -> bool:
        return _a_bool(v)

    @field_validator("clave_prod_serv")
    @classmethod
    def _clave_prod(cls, v: str | None) -> str | None:
        if v is not None and not RE_CLAVE_PROD.match(v):
            raise ValueError("deben ser 8 dígitos (catálogo c_ClaveProdServ del SAT)")
        return v

    @field_validator("clave_unidad")
    @classmethod
    def _clave_unidad(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.upper()
        if not RE_CLAVE_UNIDAD.match(v):
            raise ValueError("2 o 3 caracteres (catálogo c_ClaveUnidad del SAT, p. ej. H87, KGM)")
        return v

    @model_validator(mode="after")
    def _clave_unidad_por_defecto(self) -> "ProductoEntrada":
        if self.clave_unidad is None:
            self.clave_unidad = CLAVE_UNIDAD_POR_DEFECTO[self.unidad_venta]
        return self


def errores_legibles(exc: ValidationError) -> list[str]:
    """Convierte errores de pydantic en mensajes en español."""
    mensajes: list[str] = []
    for err in exc.errors():
        campo = str(err["loc"][0]) if err["loc"] else ""
        etiqueta = ETIQUETAS.get(campo, campo)
        tipo = err["type"]
        if tipo == "missing" or tipo == "string_too_short":
            msg = "es obligatorio"
        elif tipo == "value_error":
            msg = str(err.get("ctx", {}).get("error", err["msg"]))
        elif tipo == "literal_error":
            msg = "valor no permitido"
        elif tipo == "string_too_long":
            msg = "es demasiado largo"
        elif tipo in ("int_parsing", "int_type", "int_from_float"):
            msg = "debe ser un número entero"
        elif tipo == "greater_than_equal":
            msg = "debe ser 1 o mayor"
        else:
            msg = err["msg"]
        mensajes.append(f"{etiqueta}: {msg}")
    return mensajes


# --- Acceso a datos -------------------------------------------------------------------------

# Columna del CSV/entrada -> atributo del modelo (para actualizar solo lo que vino).
CAMPO_A_ATRIBUTO = {
    "nombre": "nombre",
    "codigo_barras": "codigo_barras",
    "codigo_interno": "codigo_interno",
    "categoria": "categoria_id",
    "unidad_venta": "unidad_venta",
    "precio": "precio_centavos",
    "costo": "costo_centavos",
    "tasa_iva": "tasa_iva",
    "tasa_confirmada": "tasa_confirmada",
    "clave_prod_serv": "clave_prod_serv",
    "clave_unidad": "clave_unidad",
    "unidades_por_caja": "unidades_por_caja",
    "activo": "activo",
    "boton_rapido": "boton_rapido",
}

AUDITADOS = ("precio_centavos", "costo_centavos", "tasa_iva", "tasa_confirmada")


def obtener_o_crear_categoria(sesion: Session, nombre: str | None) -> Categoria | None:
    if not nombre:
        return None
    cat = sesion.scalar(select(Categoria).where(func.lower(Categoria.nombre) == nombre.lower()))
    if cat is None:
        cat = Categoria(nombre=nombre)
        sesion.add(cat)
        sesion.flush()
    return cat


def _conflictos(sesion: Session, e: ProductoEntrada, excluir_id: int | None) -> list[str]:
    errores = []
    for campo, etiqueta in (
        ("codigo_barras", "código de barras"),
        ("codigo_interno", "código interno"),
    ):
        valor = getattr(e, campo)
        if valor is None:
            continue
        otro = sesion.scalar(select(Producto).where(getattr(Producto, campo) == valor))
        if otro is not None and otro.id != excluir_id:
            errores.append(f"El {etiqueta} {valor} ya pertenece a «{otro.nombre}» (id {otro.id})")
    return errores


def _valores(sesion: Session, e: ProductoEntrada) -> dict:
    categoria = obtener_o_crear_categoria(sesion, e.categoria)
    return {
        "nombre": e.nombre,
        "codigo_barras": e.codigo_barras,
        "codigo_interno": e.codigo_interno,
        "categoria_id": categoria.id if categoria else None,
        "unidad_venta": e.unidad_venta,
        "precio_centavos": e.precio,
        "costo_centavos": e.costo,
        "tasa_iva": e.tasa_iva,
        "tasa_confirmada": e.tasa_confirmada,
        "clave_prod_serv": e.clave_prod_serv,
        "clave_unidad": e.clave_unidad,
        "unidades_por_caja": e.unidades_por_caja,
        "activo": e.activo,
        "boton_rapido": e.boton_rapido,
    }


def crear_producto(sesion: Session, e: ProductoEntrada, origen: str = "manual") -> Producto:
    if errores := _conflictos(sesion, e, excluir_id=None):
        raise ErrorCatalogo("; ".join(errores))
    p = Producto(**_valores(sesion, e))
    sesion.add(p)
    sesion.flush()
    return p


def actualizar_producto(
    sesion: Session,
    p: Producto,
    e: ProductoEntrada,
    origen: str = "manual",
    campos: set[str] | None = None,
) -> Producto:
    """Actualiza `p`. Si `campos` viene, solo toca esas columnas de entrada (importación CSV)."""
    if errores := _conflictos(sesion, e, excluir_id=p.id):
        raise ErrorCatalogo("; ".join(errores))
    nuevos = _valores(sesion, e)
    if campos is not None:
        permitidos = {CAMPO_A_ATRIBUTO[c] for c in campos if c in CAMPO_A_ATRIBUTO}
        nuevos = {k: v for k, v in nuevos.items() if k in permitidos}
    for atributo, nuevo in nuevos.items():
        anterior = getattr(p, atributo)
        if atributo in AUDITADOS and anterior != nuevo:
            sesion.add(
                CambioProducto(
                    producto_id=p.id,
                    campo=atributo,
                    valor_anterior=None if anterior is None else str(anterior),
                    valor_nuevo=None if nuevo is None else str(nuevo),
                    origen=origen,
                )
            )
        setattr(p, atributo, nuevo)
    sesion.flush()
    return p


def buscar_productos(
    sesion: Session,
    q: str = "",
    solo_sin_confirmar: bool = False,
    incluir_inactivos: bool = False,
    limite: int = 200,
) -> list[Producto]:
    stmt = select(Producto)
    if not incluir_inactivos:
        stmt = stmt.where(Producto.activo.is_(True))
    if solo_sin_confirmar:
        stmt = stmt.where(Producto.tasa_confirmada.is_(False))
    q = q.strip()
    if q:
        stmt = stmt.where(
            or_(
                Producto.nombre.ilike(f"%{q}%"),
                Producto.codigo_barras == q,
                func.lower(Producto.codigo_interno) == q.lower(),
            )
        )
    return list(sesion.scalars(stmt.order_by(Producto.nombre).limit(limite)).unique())


def contar_sin_confirmar(sesion: Session) -> int:
    return sesion.scalar(
        select(func.count())
        .select_from(Producto)
        .where(Producto.activo.is_(True), Producto.tasa_confirmada.is_(False))
    )


def por_codigo(sesion: Session, codigo: str) -> Producto | None:
    """Producto activo por código de barras o código interno (este sin distinguir mayúsculas)."""
    codigo = codigo.strip()
    if not codigo:
        return None
    return sesion.scalar(
        select(Producto).where(
            Producto.activo.is_(True),
            or_(
                Producto.codigo_barras == codigo,
                func.lower(Producto.codigo_interno) == codigo.lower(),
            ),
        )
    )


# --- Importación CSV ------------------------------------------------------------------------

COLUMNAS_CSV = list(ETIQUETAS.keys())
OBLIGATORIAS_CSV = ("nombre", "unidad_venta", "precio", "tasa_iva")


@dataclass
class FilaImportacion:
    numero: int  # línea del archivo (el encabezado es la 1)
    nombre: str
    accion: Literal["crear", "actualizar", "error"] = "error"
    errores: list[str] = field(default_factory=list)
    entrada: ProductoEntrada | None = None
    producto_id: int | None = None


@dataclass
class ResultadoImportacion:
    filas: list[FilaImportacion]
    columnas: list[str]
    ignoradas: list[str]
    aplicado: bool = False

    @property
    def creados(self) -> int:
        return sum(f.accion == "crear" for f in self.filas)

    @property
    def actualizados(self) -> int:
        return sum(f.accion == "actualizar" for f in self.filas)

    @property
    def con_error(self) -> int:
        return sum(f.accion == "error" for f in self.filas)


def decodificar(contenido: bytes) -> str:
    """UTF-8 (con o sin BOM) y, si falla, Windows-1252 (CSV guardado desde Excel en español)."""
    try:
        return contenido.decode("utf-8-sig")
    except UnicodeDecodeError:
        return contenido.decode("cp1252")


def _leer_csv(texto: str) -> tuple[list[str], list[str], list[tuple[int, dict]]]:
    muestra = texto[:4096]
    try:
        dialecto = csv.Sniffer().sniff(muestra, delimiters=",;")
        delimitador = dialecto.delimiter
    except csv.Error:
        delimitador = ","
    lector = csv.reader(io.StringIO(texto), delimiter=delimitador)
    try:
        encabezado = next(lector)
    except StopIteration as e:
        raise ErrorCatalogo("El archivo está vacío.") from e
    encabezado = [h.strip().lower().replace(" ", "_") for h in encabezado]
    faltan = [c for c in OBLIGATORIAS_CSV if c not in encabezado]
    if faltan:
        raise ErrorCatalogo("Faltan columnas obligatorias: " + ", ".join(faltan))
    conocidas = [h for h in encabezado if h in COLUMNAS_CSV]
    ignoradas = [h for h in encabezado if h and h not in COLUMNAS_CSV]
    filas = []
    for numero, valores in enumerate(lector, start=2):
        if not any(v.strip() for v in valores):
            continue  # línea vacía
        crudo = {h: (valores[i] if i < len(valores) else "") for i, h in enumerate(encabezado)}
        filas.append((numero, {h: crudo[h] for h in conocidas}))
    return conocidas, ignoradas, filas


def _buscar_existente(sesion: Session, e: ProductoEntrada) -> Producto | None:
    if e.codigo_barras:
        p = sesion.scalar(select(Producto).where(Producto.codigo_barras == e.codigo_barras))
        if p:
            return p
    if e.codigo_interno:
        p = sesion.scalar(select(Producto).where(Producto.codigo_interno == e.codigo_interno))
        if p:
            return p
    if not e.codigo_barras and not e.codigo_interno:
        return sesion.scalar(
            select(Producto).where(func.lower(Producto.nombre) == e.nombre.lower())
        )
    return None


def importar_csv(
    sesion: Session, contenido: bytes | str, aplicar: bool = False
) -> ResultadoImportacion:
    """Valida todo el archivo. Si `aplicar` y no hay errores, crea/actualiza (todo o nada).

    Empata con productos existentes por código de barras, luego código interno y, si la fila
    no trae códigos, por nombre exacto. En actualizaciones solo se tocan las columnas que
    vienen en el archivo. El commit lo hace quien llama.
    """
    texto = contenido if isinstance(contenido, str) else decodificar(contenido)
    columnas, ignoradas, crudas = _leer_csv(texto)
    filas: list[FilaImportacion] = []
    vistos: dict[str, dict[str, int]] = {"codigo_barras": {}, "codigo_interno": {}, "nombre": {}}

    for numero, crudo in crudas:
        fila = FilaImportacion(numero=numero, nombre=(crudo.get("nombre") or "").strip())
        filas.append(fila)
        try:
            e = ProductoEntrada.model_validate(crudo)
        except ValidationError as exc:
            fila.errores = errores_legibles(exc)
            continue
        fila.entrada = e
        fila.nombre = e.nombre

        claves = [("codigo_barras", e.codigo_barras), ("codigo_interno", e.codigo_interno)]
        if not e.codigo_barras and not e.codigo_interno:
            claves.append(("nombre", e.nombre.lower()))
        for tipo, valor in claves:
            if valor is None:
                continue
            if valor in vistos[tipo]:
                linea = vistos[tipo][valor]
                fila.errores.append(
                    f"{ETIQUETAS[tipo]} repetido en el archivo (también en la línea {linea})"
                )
            else:
                vistos[tipo][valor] = numero

        existente = _buscar_existente(sesion, e)
        fila.errores += _conflictos(sesion, e, excluir_id=existente.id if existente else None)
        if (
            existente is not None
            and existente.codigo_barras
            and e.codigo_barras
            and existente.codigo_barras != e.codigo_barras
        ):
            fila.errores.append(
                f"El código interno {e.codigo_interno} es de «{existente.nombre}», que ya tiene "
                f"el código de barras {existente.codigo_barras}; no se reemplaza desde un CSV"
            )
        if not fila.errores:
            fila.accion = "actualizar" if existente else "crear"
            fila.producto_id = existente.id if existente else None

    resultado = ResultadoImportacion(filas=filas, columnas=columnas, ignoradas=ignoradas)
    if aplicar and filas and resultado.con_error == 0:
        for fila in filas:
            assert fila.entrada is not None
            if fila.accion == "crear":
                crear_producto(sesion, fila.entrada, origen="csv")
            else:
                p = sesion.get(Producto, fila.producto_id)
                actualizar_producto(sesion, p, fila.entrada, origen="csv", campos=set(columnas))
        resultado.aplicado = True
    return resultado


def plantilla_csv() -> str:
    # Filas de EJEMPLO: códigos ficticios; la tasa real de cada producto la confirma el contador.
    ejemplos = [
        {
            "nombre": "Refresco cola 600 ml (ejemplo)",
            "codigo_barras": "7500000000001",
            "categoria": "Refrescos",
            "unidad_venta": "pieza",
            "precio": "18.00",
            "costo": "12.50",
            "tasa_iva": "16",
            "tasa_confirmada": "no",
            "clave_unidad": "H87",
            "unidades_por_caja": "24",
            "activo": "sí",
        },
        {
            "nombre": "Jitomate (ejemplo)",
            "codigo_interno": "JIT",
            "categoria": "Frutas y verduras",
            "unidad_venta": "kg",
            "precio": "32.00",
            "tasa_iva": "0",
            "tasa_confirmada": "no",
            "clave_unidad": "KGM",
            "activo": "sí",
        },
    ]
    salida = io.StringIO()
    escritor = csv.DictWriter(salida, fieldnames=COLUMNAS_CSV, lineterminator="\n", restval="")
    escritor.writeheader()
    escritor.writerows(ejemplos)
    return salida.getvalue()
