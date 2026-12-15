"""Modelos ORM. Deben coincidir con las migraciones (lo verifica tests/test_modelos.py).

Convenciones:
- Dinero en centavos (`*_centavos`, INTEGER).
- `precio_centavos` es el precio al público **con IVA incluido**.
- `costo_centavos` es el costo unitario **sin IVA** (el IVA de compras es acreditable).
- `tasa_iva` es '16' o '0'. No tiene valor por defecto: el sistema nunca la adivina.
"""

from datetime import UTC, date, datetime

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Index, String, Text, func, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def ahora_utc() -> datetime:
    """Marca de tiempo UTC sin zona (así la guarda SQLite). Se convierte a local al mostrar."""
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Configuracion(Base):
    __tablename__ = "configuracion"

    clave: Mapped[str] = mapped_column(String(80), primary_key=True)
    valor: Mapped[str] = mapped_column(Text)
    descripcion: Mapped[str | None] = mapped_column(Text)
    actualizado_en: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.current_timestamp()
    )


class Categoria(Base):
    __tablename__ = "categorias"

    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(60), unique=True)


class Producto(Base):
    __tablename__ = "productos"
    __table_args__ = (
        CheckConstraint("unidad_venta IN ('pieza', 'kg')", name="ck_productos_unidad_venta"),
        CheckConstraint("tasa_iva IN ('16', '0')", name="ck_productos_tasa_iva"),
        CheckConstraint("precio_centavos > 0", name="ck_productos_precio_positivo"),
        CheckConstraint("costo_centavos IS NULL OR costo_centavos >= 0", name="ck_productos_costo"),
        CheckConstraint(
            "unidades_por_caja IS NULL OR unidades_por_caja >= 1",
            name="ck_productos_unidades_caja",
        ),
        CheckConstraint(
            "clave_prod_serv IS NULL OR length(clave_prod_serv) = 8",
            name="ck_productos_clave_prod_serv",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    codigo_barras: Mapped[str | None] = mapped_column(String(32), unique=True)
    codigo_interno: Mapped[str | None] = mapped_column(String(32), unique=True)
    nombre: Mapped[str] = mapped_column(String(120), index=True)
    categoria_id: Mapped[int | None] = mapped_column(
        ForeignKey("categorias.id", ondelete="SET NULL")
    )
    unidad_venta: Mapped[str] = mapped_column(String(10))
    precio_centavos: Mapped[int]
    costo_centavos: Mapped[int | None]
    tasa_iva: Mapped[str] = mapped_column(String(3))
    tasa_confirmada: Mapped[bool] = mapped_column(default=False)
    clave_prod_serv: Mapped[str | None] = mapped_column(String(8))
    clave_unidad: Mapped[str | None] = mapped_column(String(3))
    unidades_por_caja: Mapped[int | None]
    activo: Mapped[bool] = mapped_column(default=True)
    boton_rapido: Mapped[bool] = mapped_column(default=False)
    # Existencia en milésimas (piezas × 1000 o gramos). Puede quedar negativa: la caja nunca
    # se bloquea por falta de existencia; el inventario lo señala para revisarlo.
    existencia_milesimas: Mapped[int] = mapped_column(default=0, server_default="0")
    minimo_milesimas: Mapped[int | None]
    creado_en: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())
    actualizado_en: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.current_timestamp(), onupdate=func.current_timestamp()
    )

    categoria: Mapped[Categoria | None] = relationship(lazy="joined")

    @property
    def por_acabarse(self) -> bool:
        if self.minimo_milesimas is None:
            return False
        return self.existencia_milesimas <= self.minimo_milesimas


class CambioProducto(Base):
    """Bitácora de cambios sensibles: precio, costo, tasa de IVA y su confirmación."""

    __tablename__ = "cambios_producto"

    id: Mapped[int] = mapped_column(primary_key=True)
    producto_id: Mapped[int] = mapped_column(
        ForeignKey("productos.id", ondelete="CASCADE"), index=True
    )
    campo: Mapped[str] = mapped_column(String(30))
    valor_anterior: Mapped[str | None] = mapped_column(Text)
    valor_nuevo: Mapped[str | None] = mapped_column(Text)
    origen: Mapped[str] = mapped_column(String(20))
    cambiado_en: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())


class Usuario(Base):
    __tablename__ = "usuarios"
    __table_args__ = (CheckConstraint("rol IN ('dueno', 'cajero')", name="ck_usuarios_rol"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(40), unique=True)
    rol: Mapped[str] = mapped_column(String(10))
    pin_hash: Mapped[str] = mapped_column(String(200))
    # Contraseña para entrar desde el celular (red local). NULL = sin acceso móvil.
    contrasena_hash: Mapped[str | None] = mapped_column(String(200))
    activo: Mapped[bool] = mapped_column(default=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())

    @property
    def es_dueno(self) -> bool:
        return self.rol == "dueno"

    @property
    def acceso_movil(self) -> bool:
        return self.contrasena_hash is not None


class Venta(Base):
    """Ticket. Estados: abierta -> (en_espera <-> abierta) -> pagada -> cancelada.

    Los totales y el desglose de IVA se calculan y congelan al cobrar.
    """

    __tablename__ = "ventas"
    __table_args__ = (
        CheckConstraint(
            "estado IN ('abierta', 'en_espera', 'pagada', 'cancelada')", name="ck_ventas_estado"
        ),
        CheckConstraint(
            "estado NOT IN ('pagada', 'cancelada') OR pagada_en IS NOT NULL",
            name="ck_ventas_pagada_en",
        ),
        CheckConstraint(
            "estado <> 'cancelada' OR (cancelada_en IS NOT NULL AND cancelada_por_id IS NOT NULL)",
            name="ck_ventas_cancelada",
        ),
        CheckConstraint(
            "total_centavos = total16_centavos + total0_centavos", name="ck_ventas_total"
        ),
        CheckConstraint(
            "total16_centavos = base16_centavos + iva16_centavos", name="ck_ventas_total16"
        ),
        Index("ix_ventas_estado_pagada_en", "estado", "pagada_en"),
        Index("ix_ventas_factura_global_id", "factura_global_id"),
        Index("ix_ventas_cliente_id", "cliente_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    estado: Mapped[str] = mapped_column(String(12), default="abierta")
    etiqueta: Mapped[str | None] = mapped_column(String(60))
    creada_en: Mapped[datetime] = mapped_column(
        DateTime, default=ahora_utc, server_default=func.current_timestamp()
    )
    pagada_en: Mapped[datetime | None] = mapped_column(DateTime)
    total_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    total16_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    base16_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    iva16_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    total0_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    cancelada_en: Mapped[datetime | None] = mapped_column(DateTime)
    cancelada_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    motivo_cancelacion: Mapped[str | None] = mapped_column(Text)
    # Turno en que se cobró y, si se canceló, turno de cuya caja salió la devolución.
    turno_id: Mapped[int | None] = mapped_column(ForeignKey("turnos.id"))
    turno_cancelacion_id: Mapped[int | None] = mapped_column(ForeignKey("turnos.id"))
    # Factura global que la incluye; o marca de que se facturó aparte (no va en la global).
    factura_global_id: Mapped[int | None] = mapped_column(ForeignKey("facturas_globales.id"))
    facturada_aparte: Mapped[bool] = mapped_column(default=False, server_default=text("0"))
    referencia_factura: Mapped[str | None] = mapped_column(String(120))
    # Fiado (fase 12): cliente al que se fió el ticket completo y cuándo terminó de pagarlo.
    cliente_id: Mapped[int | None] = mapped_column(ForeignKey("clientes.id"))
    liquidada_en: Mapped[datetime | None] = mapped_column(DateTime)
    # Veces que se imprimió el ticket (fase 15): de la segunda en adelante dice REIMPRESIÓN.
    impresiones: Mapped[int] = mapped_column(default=0, server_default="0")

    usuario: Mapped[Usuario] = relationship(foreign_keys=[usuario_id])
    cancelada_por: Mapped[Usuario | None] = relationship(foreign_keys=[cancelada_por_id])
    lineas: Mapped[list["VentaLinea"]] = relationship(
        back_populates="venta", cascade="all, delete-orphan", order_by="VentaLinea.id"
    )
    pagos: Mapped[list["Pago"]] = relationship(
        back_populates="venta", cascade="all, delete-orphan", order_by="Pago.id"
    )
    factura_global: Mapped["FacturaGlobal | None"] = relationship(back_populates="ventas")
    cliente: Mapped["Cliente | None"] = relationship(back_populates="ventas")
    aplicaciones: Mapped[list["AplicacionAbono"]] = relationship(
        back_populates="venta", order_by="AplicacionAbono.id"
    )

    @property
    def es_fiado(self) -> bool:
        return self.cliente_id is not None


class VentaLinea(Base):
    """Renglón del ticket. Nombre, precio y tasa se copian del producto al agregarlo."""

    __tablename__ = "venta_lineas"
    __table_args__ = (
        CheckConstraint("cantidad_milesimas > 0", name="ck_venta_lineas_cantidad"),
        CheckConstraint("precio_unitario_centavos > 0", name="ck_venta_lineas_precio"),
        CheckConstraint("tasa_iva IN ('16', '0')", name="ck_venta_lineas_tasa"),
        CheckConstraint("importe_centavos >= 0", name="ck_venta_lineas_importe"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    venta_id: Mapped[int] = mapped_column(ForeignKey("ventas.id", ondelete="CASCADE"), index=True)
    producto_id: Mapped[int] = mapped_column(ForeignKey("productos.id"))
    descripcion: Mapped[str] = mapped_column(String(120))
    unidad_venta: Mapped[str] = mapped_column(String(10))
    cantidad_milesimas: Mapped[int]
    precio_unitario_centavos: Mapped[int]
    tasa_iva: Mapped[str] = mapped_column(String(3))
    importe_centavos: Mapped[int]
    # Costo (sin IVA) del producto al cobrar; NULL si el producto no tenía costo.
    costo_unitario_centavos: Mapped[int | None]

    venta: Mapped[Venta] = relationship(back_populates="lineas")


class Pago(Base):
    __tablename__ = "pagos"
    __table_args__ = (
        CheckConstraint(
            "forma IN ('efectivo', 'tarjeta', 'transferencia', 'fiado')", name="ck_pagos_forma"
        ),
        CheckConstraint("monto_centavos > 0", name="ck_pagos_monto"),
        CheckConstraint("cambio_centavos >= 0", name="ck_pagos_cambio"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    venta_id: Mapped[int] = mapped_column(ForeignKey("ventas.id", ondelete="CASCADE"), index=True)
    forma: Mapped[str] = mapped_column(String(15))
    # monto = lo que se aplica al ticket; en efectivo, recibido = monto + cambio.
    monto_centavos: Mapped[int]
    recibido_centavos: Mapped[int | None]
    cambio_centavos: Mapped[int] = mapped_column(default=0, server_default="0")

    venta: Mapped[Venta] = relationship(back_populates="pagos")


# --- Turnos y corte de caja (fase 6) ---------------------------------------------------------


class Turno(Base):
    """Turno de la caja (hay una sola caja). Solo puede haber un turno abierto.

    Al cerrar se congelan los montos esperados y lo contado; un turno cerrado no se modifica.
    """

    __tablename__ = "turnos"
    __table_args__ = (
        CheckConstraint("estado IN ('abierto', 'cerrado')", name="ck_turnos_estado"),
        CheckConstraint("fondo_centavos >= 0", name="ck_turnos_fondo"),
        CheckConstraint(
            "estado <> 'cerrado' OR (cerrado_en IS NOT NULL AND cerrado_por_id IS NOT NULL "
            "AND efectivo_contado_centavos IS NOT NULL "
            "AND efectivo_esperado_centavos IS NOT NULL)",
            name="ck_turnos_cerrado",
        ),
        CheckConstraint(
            "efectivo_contado_centavos IS NULL OR efectivo_contado_centavos >= 0",
            name="ck_turnos_contado",
        ),
        CheckConstraint(
            "tarjeta_terminal_centavos IS NULL OR tarjeta_terminal_centavos >= 0",
            name="ck_turnos_terminal",
        ),
        Index("ux_turnos_abierto", "estado", unique=True, sqlite_where=text("estado = 'abierto'")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    estado: Mapped[str] = mapped_column(String(8), default="abierto")
    abierto_por_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    abierto_en: Mapped[datetime] = mapped_column(
        DateTime, default=ahora_utc, server_default=func.current_timestamp()
    )
    fondo_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    # True si lo abrió el sistema al cobrar sin turno (fondo 0): conviene revisarlo.
    automatico: Mapped[bool] = mapped_column(default=False, server_default="0")
    cerrado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    cerrado_en: Mapped[datetime | None] = mapped_column(DateTime)
    efectivo_esperado_centavos: Mapped[int | None]
    efectivo_contado_centavos: Mapped[int | None]
    tarjeta_esperada_centavos: Mapped[int | None]
    tarjeta_terminal_centavos: Mapped[int | None]
    transferencia_esperada_centavos: Mapped[int | None]
    notas: Mapped[str | None] = mapped_column(Text)

    abierto_por: Mapped[Usuario] = relationship(foreign_keys=[abierto_por_id])
    cerrado_por: Mapped[Usuario | None] = relationship(foreign_keys=[cerrado_por_id])
    movimientos: Mapped[list["MovimientoCaja"]] = relationship(
        back_populates="turno", order_by="MovimientoCaja.id"
    )

    @property
    def diferencia_efectivo(self) -> int | None:
        """Contado − esperado: positivo = sobrante, negativo = faltante."""
        if self.efectivo_contado_centavos is None or self.efectivo_esperado_centavos is None:
            return None
        return self.efectivo_contado_centavos - self.efectivo_esperado_centavos

    @property
    def diferencia_tarjeta(self) -> int | None:
        if self.tarjeta_terminal_centavos is None or self.tarjeta_esperada_centavos is None:
            return None
        return self.tarjeta_terminal_centavos - self.tarjeta_esperada_centavos


TIPOS_MOVIMIENTO_CAJA = {"entrada": "Entrada de efectivo", "retiro": "Retiro de efectivo"}


class MovimientoCaja(Base):
    """Entrada (p. ej. más cambio) o retiro (pago a un repartidor, depósito) de efectivo."""

    __tablename__ = "movimientos_caja"
    __table_args__ = (
        CheckConstraint("tipo IN ('entrada', 'retiro')", name="ck_movimientos_caja_tipo"),
        CheckConstraint("monto_centavos > 0", name="ck_movimientos_caja_monto"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    turno_id: Mapped[int] = mapped_column(ForeignKey("turnos.id"), index=True)
    tipo: Mapped[str] = mapped_column(String(8))
    monto_centavos: Mapped[int]
    motivo: Mapped[str] = mapped_column(Text)
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado_en: Mapped[datetime] = mapped_column(
        DateTime, default=ahora_utc, server_default=func.current_timestamp()
    )

    turno: Mapped[Turno] = relationship(back_populates="movimientos")
    usuario: Mapped[Usuario] = relationship()


# --- Inventario y compras (fase 5) ------------------------------------------------------------

TIPOS_MOVIMIENTO = (
    "venta",
    "cancelacion_venta",
    "compra",
    "cancelacion_compra",
    "merma",
    "ajuste",
)
CAUSAS_MERMA = {
    "caducado": "Caducado",
    "danado": "Dañado / roto",
    "consumo": "Consumo propio",
    "robo": "Robo / faltante",
    "otro": "Otro",
}


class MovimientoInventario(Base):
    """Kárdex: cada cambio de existencia queda aquí, con el saldo que dejó."""

    __tablename__ = "movimientos_inventario"
    __table_args__ = (
        CheckConstraint(
            "tipo IN ('venta', 'cancelacion_venta', 'compra', 'cancelacion_compra', "
            "'merma', 'ajuste')",
            name="ck_movimientos_tipo",
        ),
        CheckConstraint(
            "(tipo IN ('compra', 'cancelacion_venta') AND cantidad_milesimas > 0) OR "
            "(tipo IN ('venta', 'cancelacion_compra', 'merma') AND cantidad_milesimas < 0) OR "
            "(tipo = 'ajuste' AND cantidad_milesimas <> 0)",
            name="ck_movimientos_signo",
        ),
        CheckConstraint(
            "(tipo = 'merma') = (causa IS NOT NULL)", name="ck_movimientos_causa_merma"
        ),
        CheckConstraint(
            "causa IS NULL OR causa IN ('caducado', 'danado', 'consumo', 'robo', 'otro')",
            name="ck_movimientos_causa",
        ),
        Index("ix_movimientos_producto", "producto_id", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    producto_id: Mapped[int] = mapped_column(ForeignKey("productos.id"))
    tipo: Mapped[str] = mapped_column(String(20))
    cantidad_milesimas: Mapped[int]
    existencia_resultante_milesimas: Mapped[int]
    costo_unitario_centavos: Mapped[int | None]
    causa: Mapped[str | None] = mapped_column(String(10))
    motivo: Mapped[str | None] = mapped_column(Text)
    venta_id: Mapped[int | None] = mapped_column(ForeignKey("ventas.id"))
    compra_id: Mapped[int | None] = mapped_column(ForeignKey("compras.id"))
    usuario_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado_en: Mapped[datetime] = mapped_column(
        DateTime, default=ahora_utc, server_default=func.current_timestamp()
    )

    producto: Mapped[Producto] = relationship()
    usuario: Mapped[Usuario | None] = relationship()


class Proveedor(Base):
    __tablename__ = "proveedores"

    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(200))
    rfc: Mapped[str | None] = mapped_column(String(13), unique=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())


class Compra(Base):
    """Compra a proveedor. `con_cfdi` = viene de un XML timbrado (solo así cuenta para el IVA
    acreditable en la fase 7). Las compras manuales son sin factura (p. ej. central de abastos).

    Estados: borrador (solo manuales, mientras se capturan) -> registrada -> cancelada.
    Montos del CFDI tal como vienen en el XML (nivel comprobante), en centavos.
    """

    __tablename__ = "compras"
    __table_args__ = (
        CheckConstraint(
            "estado IN ('borrador', 'registrada', 'cancelada')", name="ck_compras_estado"
        ),
        CheckConstraint("NOT con_cfdi OR uuid IS NOT NULL", name="ck_compras_uuid"),
        CheckConstraint("total_centavos >= 0", name="ck_compras_total"),
        CheckConstraint(
            "estado <> 'cancelada' OR (cancelada_en IS NOT NULL AND cancelada_por_id IS NOT NULL)",
            name="ck_compras_cancelada",
        ),
        # Un CFDI vivo por UUID; si se cancela la compra se puede volver a importar.
        Index(
            "ux_compras_uuid_vivo",
            "uuid",
            unique=True,
            sqlite_where=text("estado <> 'cancelada'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    proveedor_id: Mapped[int | None] = mapped_column(ForeignKey("proveedores.id"))
    estado: Mapped[str] = mapped_column(String(12), default="borrador")
    con_cfdi: Mapped[bool] = mapped_column(default=False)
    uuid: Mapped[str | None] = mapped_column(String(36))
    serie: Mapped[str | None] = mapped_column(String(25))
    folio: Mapped[str | None] = mapped_column(String(40))
    fecha: Mapped[date] = mapped_column(Date)
    fecha_pago: Mapped[date | None] = mapped_column(Date)
    forma_pago: Mapped[str | None] = mapped_column(String(2))  # c_FormaPago del SAT
    metodo_pago: Mapped[str | None] = mapped_column(String(3))  # PUE / PPD
    receptor_rfc: Mapped[str | None] = mapped_column(String(13))
    a_nombre_del_negocio: Mapped[bool | None]
    subtotal_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    descuento_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    ieps_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    base16_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    iva16_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    base0_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    exento_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    retenciones_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    total_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    archivo_xml: Mapped[str | None] = mapped_column(String(200))
    notas: Mapped[str | None] = mapped_column(Text)
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creada_en: Mapped[datetime] = mapped_column(
        DateTime, default=ahora_utc, server_default=func.current_timestamp()
    )
    registrada_en: Mapped[datetime | None] = mapped_column(DateTime)
    cancelada_en: Mapped[datetime | None] = mapped_column(DateTime)
    cancelada_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    motivo_cancelacion: Mapped[str | None] = mapped_column(Text)

    proveedor: Mapped[Proveedor | None] = relationship()
    usuario: Mapped[Usuario] = relationship(foreign_keys=[usuario_id])
    cancelada_por: Mapped[Usuario | None] = relationship(foreign_keys=[cancelada_por_id])
    lineas: Mapped[list["CompraLinea"]] = relationship(
        back_populates="compra", cascade="all, delete-orphan", order_by="CompraLinea.id"
    )


class CompraLinea(Base):
    """Renglón de compra. Sin producto = no va a inventario (bolsas, fletes, servicios).

    `importe_centavos` es lo que cuesta el renglón para inventario: sin el IVA acreditable
    y con el IEPS (que para este negocio es costo).
    """

    __tablename__ = "compra_lineas"
    __table_args__ = (
        CheckConstraint(
            "producto_id IS NULL OR (cantidad_milesimas > 0 AND factor_milesimas > 0)",
            name="ck_compra_lineas_cantidad",
        ),
        CheckConstraint("importe_centavos >= 0", name="ck_compra_lineas_importe"),
        CheckConstraint(
            "tasa_iva IS NULL OR tasa_iva IN ('16', '0', 'exento', 'ninguno')",
            name="ck_compra_lineas_tasa",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    compra_id: Mapped[int] = mapped_column(ForeignKey("compras.id", ondelete="CASCADE"), index=True)
    producto_id: Mapped[int | None] = mapped_column(ForeignKey("productos.id"))
    descripcion: Mapped[str] = mapped_column(String(300))
    no_identificacion: Mapped[str | None] = mapped_column(String(100))
    clave_prod_serv: Mapped[str | None] = mapped_column(String(8))
    clave_unidad: Mapped[str | None] = mapped_column(String(3))
    cantidad_documento: Mapped[str | None] = mapped_column(String(30))
    factor_milesimas: Mapped[int | None]
    cantidad_milesimas: Mapped[int | None]
    importe_centavos: Mapped[int]
    tasa_iva: Mapped[str | None] = mapped_column(String(8))
    iva_centavos: Mapped[int] = mapped_column(default=0, server_default="0")

    compra: Mapped[Compra] = relationship(back_populates="lineas")
    producto: Mapped[Producto | None] = relationship()


class EquivalenciaProveedor(Base):
    """Recuerda qué producto es cada concepto de un proveedor y cuántas unidades trae.

    `clave` es el NoIdentificacion del XML o, si no trae, «desc:» + la descripción.
    Sin producto = «no es inventario» (se recuerda para no volver a preguntar).
    """

    __tablename__ = "equivalencias_proveedor"
    __table_args__ = (
        CheckConstraint(
            "producto_id IS NULL OR factor_milesimas > 0", name="ck_equivalencias_factor"
        ),
        Index("ux_equivalencias", "proveedor_id", "clave", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    proveedor_id: Mapped[int] = mapped_column(ForeignKey("proveedores.id", ondelete="CASCADE"))
    clave: Mapped[str] = mapped_column(String(320))
    producto_id: Mapped[int | None] = mapped_column(ForeignKey("productos.id", ondelete="CASCADE"))
    factor_milesimas: Mapped[int | None]
    actualizado_en: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.current_timestamp(), onupdate=func.current_timestamp()
    )


# --- Módulo fiscal (fase 7) -------------------------------------------------------------------


class PagoCompra(Base):
    """Pago de una compra con CFDI. Su IVA es acreditable en el mes del pago.

    - PUE: se crea uno al importar la factura (pagada al emitirse).
    - PPD: uno por cada factura que relaciona un complemento de pago (CFDI tipo P).
    Si la compra se cancela, sus pagos dejan de contar (el cálculo exige compra registrada).
    """

    __tablename__ = "pagos_compra"
    __table_args__ = (
        CheckConstraint("origen IN ('pue', 'complemento')", name="ck_pagos_compra_origen"),
        CheckConstraint("estado IN ('vigente', 'anulado')", name="ck_pagos_compra_estado"),
        CheckConstraint("monto_centavos > 0", name="ck_pagos_compra_monto"),
        CheckConstraint(
            "origen = 'pue' OR uuid_complemento IS NOT NULL", name="ck_pagos_compra_uuid"
        ),
        CheckConstraint(
            "estado <> 'anulado' OR (anulado_en IS NOT NULL AND anulado_por_id IS NOT NULL)",
            name="ck_pagos_compra_anulado",
        ),
        Index(
            "ux_pagos_compra_complemento",
            "uuid_complemento",
            "compra_id",
            unique=True,
            sqlite_where=text("estado = 'vigente'"),
        ),
        Index("ix_pagos_compra_fecha", "fecha_pago"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    compra_id: Mapped[int] = mapped_column(ForeignKey("compras.id"), index=True)
    origen: Mapped[str] = mapped_column(String(12))
    estado: Mapped[str] = mapped_column(String(8), default="vigente", server_default="vigente")
    uuid_complemento: Mapped[str | None] = mapped_column(String(36))
    num_parcialidad: Mapped[int | None]
    fecha_pago: Mapped[date] = mapped_column(Date)
    forma_pago: Mapped[str | None] = mapped_column(String(2))
    monto_centavos: Mapped[int]
    base16_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    iva16_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    # True si el IVA se calculó en proporción (complemento Pagos 1.0 sin desglose).
    iva_proporcional: Mapped[bool] = mapped_column(default=False, server_default="0")
    archivo_xml: Mapped[str | None] = mapped_column(String(200))
    usuario_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    registrado_en: Mapped[datetime] = mapped_column(
        DateTime, default=ahora_utc, server_default=func.current_timestamp()
    )
    anulado_en: Mapped[datetime | None] = mapped_column(DateTime)
    anulado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    motivo_anulacion: Mapped[str | None] = mapped_column(Text)

    compra: Mapped[Compra] = relationship()


class NotaCredito(Base):
    """CFDI de egreso de un proveedor (devolución, descuento o bonificación).

    Disminuye el IVA acreditable en el mes de su fecha. No mueve inventario: si fue una
    devolución de mercancía, se registra aparte con un ajuste.
    """

    __tablename__ = "notas_credito"
    __table_args__ = (
        CheckConstraint("estado IN ('registrada', 'cancelada')", name="ck_notas_credito_estado"),
        CheckConstraint("total_centavos >= 0", name="ck_notas_credito_total"),
        CheckConstraint(
            "estado <> 'cancelada' OR (cancelada_en IS NOT NULL AND cancelada_por_id IS NOT NULL)",
            name="ck_notas_credito_cancelada",
        ),
        Index(
            "ux_notas_credito_uuid_vivo",
            "uuid",
            unique=True,
            sqlite_where=text("estado <> 'cancelada'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    proveedor_id: Mapped[int] = mapped_column(ForeignKey("proveedores.id"))
    estado: Mapped[str] = mapped_column(String(10), default="registrada")
    uuid: Mapped[str] = mapped_column(String(36))
    serie: Mapped[str | None] = mapped_column(String(25))
    folio: Mapped[str | None] = mapped_column(String(40))
    fecha: Mapped[date] = mapped_column(Date)
    tipo_relacion: Mapped[str | None] = mapped_column(String(2))
    uuids_relacionados: Mapped[str | None] = mapped_column(Text)  # separados por coma
    compra_id: Mapped[int | None] = mapped_column(ForeignKey("compras.id"))
    forma_pago: Mapped[str | None] = mapped_column(String(2))
    subtotal_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    base16_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    iva16_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    base0_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    exento_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    total_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    archivo_xml: Mapped[str | None] = mapped_column(String(200))
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    registrada_en: Mapped[datetime] = mapped_column(
        DateTime, default=ahora_utc, server_default=func.current_timestamp()
    )
    cancelada_en: Mapped[datetime | None] = mapped_column(DateTime)
    cancelada_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    motivo_cancelacion: Mapped[str | None] = mapped_column(Text)

    proveedor: Mapped[Proveedor] = relationship()
    compra: Mapped[Compra | None] = relationship()


class DepositoTerminal(Base):
    """Depósito de la terminal bancaria (del estado de cuenta) para cuadrar ventas con tarjeta."""

    __tablename__ = "depositos_terminal"
    __table_args__ = (
        CheckConstraint("monto_centavos > 0", name="ck_depositos_monto"),
        CheckConstraint("comision_centavos >= 0", name="ck_depositos_comision"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    fecha: Mapped[date] = mapped_column(Date, index=True)
    monto_centavos: Mapped[int]
    # Comisión e IVA de la comisión que el banco descontó (lo depositado ya viene neto).
    comision_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    notas: Mapped[str | None] = mapped_column(Text)
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado_en: Mapped[datetime] = mapped_column(
        DateTime, default=ahora_utc, server_default=func.current_timestamp()
    )


class MesFiscal(Base):
    """Datos del mes que no salen del sistema y captura el dueño (con el contador)."""

    __tablename__ = "meses_fiscales"
    __table_args__ = (
        CheckConstraint("mes BETWEEN 1 AND 12", name="ck_meses_fiscales_mes"),
        CheckConstraint("iva_retenido_centavos >= 0", name="ck_meses_fiscales_retenido"),
        CheckConstraint("saldo_favor_aplicado_centavos >= 0", name="ck_meses_fiscales_saldo"),
    )

    anio: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    mes: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    iva_retenido_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    saldo_favor_aplicado_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    notas: Mapped[str | None] = mapped_column(Text)
    actualizado_en: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.current_timestamp(), onupdate=func.current_timestamp()
    )


class TramoIsr(Base):
    """Tabla mensual de ISR RESICO (personas físicas) por año: ingresos hasta X → tasa.

    La tasa se aplica a **todos** los ingresos del mes (no es progresiva). Es configuración:
    la confirma el contador cada año.
    """

    __tablename__ = "tramos_isr"
    __table_args__ = (
        CheckConstraint("hasta_centavos > 0", name="ck_tramos_isr_hasta"),
        Index("ux_tramos_isr", "anio", "hasta_centavos", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    anio: Mapped[int]
    hasta_centavos: Mapped[int]
    tasa: Mapped[str] = mapped_column(String(10))  # decimal en texto: "0.0110"
    confirmada: Mapped[bool] = mapped_column(default=False, server_default="0")


class FacturaGlobal(Base):
    """Factura global a público en general (CFDI 4.0) de un periodo.

    Estados: preparada (sin timbrar; sus ventas quedan apartadas) -> timbrada, o
    preparada -> descartada (las ventas se liberan). Los totales se congelan al preparar.
    """

    __tablename__ = "facturas_globales"
    __table_args__ = (
        CheckConstraint(
            "estado IN ('preparada', 'descartada', 'timbrada')", name="ck_facturas_globales_estado"
        ),
        CheckConstraint(
            "periodicidad IN ('01', '02', '03', '04')", name="ck_facturas_globales_periodicidad"
        ),
        CheckConstraint("fecha_fin >= fecha_inicio", name="ck_facturas_globales_fechas"),
        CheckConstraint(
            "total_centavos = base16_centavos + iva16_centavos + base0_centavos",
            name="ck_facturas_globales_total",
        ),
        CheckConstraint(
            "estado <> 'descartada'"
            " OR (descartada_en IS NOT NULL AND descartada_por_id IS NOT NULL)",
            name="ck_facturas_globales_descartada",
        ),
        CheckConstraint(
            "estado <> 'timbrada' OR uuid IS NOT NULL", name="ck_facturas_globales_timbrada"
        ),
        Index("ux_facturas_globales_folio", "serie", "folio", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    estado: Mapped[str] = mapped_column(String(10), default="preparada")
    periodicidad: Mapped[str] = mapped_column(String(2))
    fecha_inicio: Mapped[date] = mapped_column(Date)
    fecha_fin: Mapped[date] = mapped_column(Date)  # inclusiva
    mes: Mapped[int]
    anio: Mapped[int]
    serie: Mapped[str] = mapped_column(String(10))
    folio: Mapped[int]
    forma_pago: Mapped[str] = mapped_column(String(2))
    tickets: Mapped[int]
    base16_centavos: Mapped[int]
    iva16_centavos: Mapped[int]
    base0_centavos: Mapped[int]
    total_centavos: Mapped[int]
    creada_en: Mapped[datetime] = mapped_column(
        DateTime, default=ahora_utc, server_default=func.current_timestamp()
    )
    creada_por_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    descartada_en: Mapped[datetime | None] = mapped_column(DateTime)
    descartada_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    motivo_descarte: Mapped[str | None] = mapped_column(Text)
    uuid: Mapped[str | None] = mapped_column(String(36))
    timbrada_en: Mapped[datetime | None] = mapped_column(DateTime)
    archivo_xml: Mapped[str | None] = mapped_column(String(200))
    # Timbrado (fase 16). `pac_id` es el Id del comprobante en el proveedor (Facturama).
    pac_id: Mapped[str | None] = mapped_column(String(60))
    timbrado_pruebas: Mapped[bool] = mapped_column(default=False, server_default="0")
    intentos_timbrado: Mapped[int] = mapped_column(default=0, server_default="0")
    intento_timbrado_en: Mapped[datetime | None] = mapped_column(DateTime)
    error_timbrado: Mapped[str | None] = mapped_column(Text)
    # Se cortó la conexión después de enviar: puede que sí se haya timbrado. Antes de volver a
    # enviar se busca la serie-folio en el proveedor para no timbrar dos veces.
    por_verificar: Mapped[bool] = mapped_column(default=False, server_default="0")
    # Cancelación ante el SAT. La global sigue en estado «timbrada» con `cancelada_en` puesto.
    cancelada_en: Mapped[datetime | None] = mapped_column(DateTime)
    cancelada_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    motivo_cancelacion: Mapped[str | None] = mapped_column(String(2))
    nota_cancelacion: Mapped[str | None] = mapped_column(Text)
    acuse_cancelacion: Mapped[str | None] = mapped_column(String(200))
    ventas_liberadas: Mapped[str | None] = mapped_column(Text)  # tickets, separados por coma

    creada_por: Mapped[Usuario] = relationship(foreign_keys=[creada_por_id])
    descartada_por: Mapped[Usuario | None] = relationship(foreign_keys=[descartada_por_id])
    cancelada_por: Mapped[Usuario | None] = relationship(foreign_keys=[cancelada_por_id])

    @property
    def en_cola(self) -> bool:
        """Preparada, con un intento de timbrado que falló: espera reintento."""
        return self.estado == "preparada" and self.intentos_timbrado > 0

    @property
    def situacion(self) -> str:
        if self.estado == "timbrada" and self.cancelada_en is not None:
            return "cancelada"
        if self.en_cola:
            return "en cola"
        return self.estado

    ventas: Mapped[list[Venta]] = relationship(back_populates="factura_global", order_by="Venta.id")

    @property
    def subtotal_centavos(self) -> int:
        return self.base16_centavos + self.base0_centavos


# --- Fiado (fase 12) ---------------------------------------------------------------------------


class Cliente(Base):
    """Cliente al que se le fía. Su saldo = tickets fiados vigentes − abonos vigentes."""

    __tablename__ = "clientes"
    __table_args__ = (CheckConstraint("limite_centavos >= 0", name="ck_clientes_limite"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(80))
    telefono: Mapped[str | None] = mapped_column(String(20))
    notas: Mapped[str | None] = mapped_column(Text)
    limite_centavos: Mapped[int]
    activo: Mapped[bool] = mapped_column(default=True, server_default=text("1"))
    creado_en: Mapped[datetime] = mapped_column(
        DateTime, default=ahora_utc, server_default=func.current_timestamp()
    )

    ventas: Mapped[list[Venta]] = relationship(back_populates="cliente", order_by="Venta.id")
    abonos: Mapped[list["AbonoFiado"]] = relationship(
        back_populates="cliente", order_by="AbonoFiado.id"
    )


class AbonoFiado(Base):
    """Pago de un cliente a su cuenta. Se reparte entre sus tickets fiados más antiguos."""

    __tablename__ = "abonos_fiado"
    __table_args__ = (
        CheckConstraint(
            "forma IN ('efectivo', 'tarjeta', 'transferencia')", name="ck_abonos_fiado_forma"
        ),
        CheckConstraint("monto_centavos > 0", name="ck_abonos_fiado_monto"),
        CheckConstraint("cambio_centavos >= 0", name="ck_abonos_fiado_cambio"),
        CheckConstraint("estado IN ('vigente', 'anulado')", name="ck_abonos_fiado_estado"),
        CheckConstraint(
            "estado <> 'anulado' OR (anulado_en IS NOT NULL AND anulado_por_id IS NOT NULL)",
            name="ck_abonos_fiado_anulado",
        ),
        Index("ix_abonos_fiado_cliente_id", "cliente_id"),
        Index("ix_abonos_fiado_turno_id", "turno_id"),
        Index("ix_abonos_fiado_estado_creado_en", "estado", "creado_en"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    cliente_id: Mapped[int] = mapped_column(ForeignKey("clientes.id"))
    forma: Mapped[str] = mapped_column(String(15))
    monto_centavos: Mapped[int]
    recibido_centavos: Mapped[int | None]
    cambio_centavos: Mapped[int] = mapped_column(default=0, server_default="0")
    turno_id: Mapped[int] = mapped_column(ForeignKey("turnos.id"))
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado_en: Mapped[datetime] = mapped_column(
        DateTime, default=ahora_utc, server_default=func.current_timestamp()
    )
    estado: Mapped[str] = mapped_column(String(8), default="vigente", server_default="vigente")
    anulado_en: Mapped[datetime | None] = mapped_column(DateTime)
    anulado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    motivo_anulacion: Mapped[str | None] = mapped_column(Text)

    cliente: Mapped[Cliente] = relationship(back_populates="abonos")
    usuario: Mapped[Usuario] = relationship(foreign_keys=[usuario_id])
    anulado_por: Mapped[Usuario | None] = relationship(foreign_keys=[anulado_por_id])
    aplicaciones: Mapped[list["AplicacionAbono"]] = relationship(
        back_populates="abono", cascade="all, delete-orphan", order_by="AplicacionAbono.id"
    )


class AplicacionAbono(Base):
    """Parte de un abono aplicada a un ticket fiado, con su desglose por tasa.

    El desglose se congela al registrar el abono: el módulo fiscal lo cuenta en el mes del
    abono (flujo de efectivo) sin recalcular nada.
    """

    __tablename__ = "aplicaciones_abono"
    __table_args__ = (
        CheckConstraint("monto_centavos > 0", name="ck_aplicaciones_abono_monto"),
        CheckConstraint(
            "monto_centavos = total16_centavos + total0_centavos",
            name="ck_aplicaciones_abono_total",
        ),
        CheckConstraint(
            "total16_centavos = base16_centavos + iva16_centavos",
            name="ck_aplicaciones_abono_total16",
        ),
        CheckConstraint(
            "total16_centavos >= 0 AND base16_centavos >= 0 AND iva16_centavos >= 0 "
            "AND total0_centavos >= 0",
            name="ck_aplicaciones_abono_positivos",
        ),
        Index("ix_aplicaciones_abono_abono_id", "abono_id"),
        Index("ix_aplicaciones_abono_venta_id", "venta_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    abono_id: Mapped[int] = mapped_column(ForeignKey("abonos_fiado.id", ondelete="CASCADE"))
    venta_id: Mapped[int] = mapped_column(ForeignKey("ventas.id"))
    monto_centavos: Mapped[int]
    total16_centavos: Mapped[int]
    base16_centavos: Mapped[int]
    iva16_centavos: Mapped[int]
    total0_centavos: Mapped[int]

    abono: Mapped[AbonoFiado] = relationship(back_populates="aplicaciones")
    venta: Mapped[Venta] = relationship(back_populates="aplicaciones")


# --- Bitácora (fase 13) ------------------------------------------------------------------------


class Bitacora(Base):
    """Registro de acciones (quién, qué, cuándo, desde dónde). Solo se agregan renglones:
    la base tiene triggers que rechazan UPDATE y DELETE (migración 0010)."""

    __tablename__ = "bitacora"
    __table_args__ = (
        CheckConstraint("resultado IN ('ok', 'rechazado', 'error')", name="ck_bitacora_resultado"),
        Index("ix_bitacora_creado_en", "creado_en"),
        Index("ix_bitacora_usuario_id", "usuario_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    creado_en: Mapped[datetime] = mapped_column(
        DateTime, default=ahora_utc, server_default=func.current_timestamp()
    )
    usuario_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    accion: Mapped[str] = mapped_column(String(80))  # clave estable, p. ej. "fiado.abono"
    descripcion: Mapped[str] = mapped_column(String(120))  # texto para el dueño
    ruta: Mapped[str | None] = mapped_column(String(200))
    detalle: Mapped[str | None] = mapped_column(Text)
    resultado: Mapped[str] = mapped_column(String(10), default="ok", server_default="ok")
    ip: Mapped[str | None] = mapped_column(String(45))

    usuario: Mapped[Usuario | None] = relationship()


# --- Piloto (fase 14) --------------------------------------------------------------------------


class PilotoDia(Base):
    """Lo que dijo el método actual (cuaderno, caja registradora, terminal) un día del piloto,
    para compararlo con el POS. Lo captura el dueño."""

    __tablename__ = "piloto_dias"
    __table_args__ = (
        CheckConstraint(
            "total_metodo_centavos IS NULL OR total_metodo_centavos >= 0",
            name="ck_piloto_dias_total",
        ),
        CheckConstraint(
            "tarjeta_terminal_centavos IS NULL OR tarjeta_terminal_centavos >= 0",
            name="ck_piloto_dias_tarjeta",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    fecha: Mapped[date] = mapped_column(Date, unique=True)
    total_metodo_centavos: Mapped[int | None]
    tarjeta_terminal_centavos: Mapped[int | None]
    notas: Mapped[str | None] = mapped_column(Text)
    registrado_por_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    actualizado_en: Mapped[datetime] = mapped_column(
        DateTime, default=ahora_utc, onupdate=ahora_utc, server_default=func.current_timestamp()
    )


class Incidencia(Base):
    """Problema o idea que alguien reporta mientras usa el POS (sobre todo en el piloto)."""

    __tablename__ = "incidencias"
    __table_args__ = (
        CheckConstraint(
            "gravedad IN ('bloquea', 'estorba', 'idea')", name="ck_incidencias_gravedad"
        ),
        CheckConstraint("estado IN ('abierta', 'resuelta')", name="ck_incidencias_estado"),
        CheckConstraint(
            "estado <> 'resuelta' OR (resuelta_en IS NOT NULL AND resuelta_por_id IS NOT NULL)",
            name="ck_incidencias_resuelta",
        ),
        Index("ix_incidencias_estado", "estado"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    creado_en: Mapped[datetime] = mapped_column(
        DateTime, default=ahora_utc, server_default=func.current_timestamp()
    )
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    pantalla: Mapped[str | None] = mapped_column(String(200))
    descripcion: Mapped[str] = mapped_column(Text)
    gravedad: Mapped[str] = mapped_column(String(10))
    estado: Mapped[str] = mapped_column(String(10), default="abierta", server_default="abierta")
    resuelta_en: Mapped[datetime | None] = mapped_column(DateTime)
    resuelta_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    resolucion: Mapped[str | None] = mapped_column(Text)

    usuario: Mapped[Usuario] = relationship(foreign_keys=[usuario_id])
    resuelta_por: Mapped[Usuario | None] = relationship(foreign_keys=[resuelta_por_id])
