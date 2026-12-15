# Fase 5 — Inventario y compras

Fecha: 2026-12-04 · Estado: **esperando revisión del dueño**

Alcance: lo marcado como v1 en la fase 1 (§5):
- compra por caja y venta por pieza;
- mínimos y alertas;
- compras con proveedor y costo;
- importación de XML de CFDI recibidos;
- mermas y ajustes.

Conteo físico completo y caducidades quedan para v2.

## Qué se hizo

| Pieza | Archivo | Notas |
|---|---|---|
| Esquema | `migrations/versions/0004_inventario.py`, `src/pos/modelos.py` | Existencia y mínimo en `productos`. Tablas nuevas: `movimientos_inventario` (kárdex), `proveedores`, `compras`, `compra_lineas` y `equivalencias_proveedor`. Los CHECK de la base impiden, por ejemplo, una venta que sume existencia o una merma sin causa |
| Inventario | `src/pos/inventario.py` | Movimientos, mermas, ajustes, mínimos, kárdex y valor del inventario a costo |
| Ventas | `src/pos/ventas.py` | Cobrar descuenta existencia. Cancelar la regresa, solo si esa venta sí había descontado |
| Lector de CFDI | `src/pos/cfdi.py` | Lee CFDI 3.3 y 4.0 recibidos con `defusedxml`. Rechaza XML con DOCTYPE/ENTITY |
| Compras | `src/pos/compras.py` | Compra manual sin factura, importación de XML con memoria por proveedor, último costo y cancelación |
| Pantallas | `rutas_inventario.py`, `templates/inventario/`, `templates/compras/` | Inventario, kárdex por producto, compras, captura manual, importación de XML con vista previa y detalle de compra |
| Tests | `test_inventario.py`, `test_cfdi.py`, `test_compras.py`, `test_rutas_inventario.py` y `cfdi_ejemplo.py` (un CFDI 4.0 ficticio) | **224 tests** en total (51 nuevos) |

Dependencia nueva: `defusedxml` (lectura segura de XML).

## Cómo funciona

### Inventario (menú «Inventario»; lo ven dueño y cajero)
- Lista con existencia, mínimo, costo y valor. Filtros: «por acabarse» y «existencia negativa».
- **Kárdex** de cada producto: cada entrada y salida con fecha, quién la hizo y lo que quedó.
- **Merma** (cualquier usuario): cantidad + causa (caducado, dañado, consumo propio, robo, otro) + nota.
- **Ajustar a lo contado** (dueño): escribes lo que hay en el anaquel y el kárdex guarda la diferencia. Así se carga el **inventario inicial**.
- **Mínimo** (dueño): si la existencia llega al mínimo o baja, aparece un aviso en la página de inicio.

### Compras (menú «Compras»; solo el dueño)
- **Compra sin factura** (central de abastos, tienda): eliges el producto, la cantidad (por pieza, por kg o **por caja**, usando «unidades por caja» del catálogo) y cuánto pagaste por el renglón.
- **Importar factura (XML)**:
  1. Captura primero el **RFC del negocio** en la página de Compras.
  2. Sube el XML. La vista previa muestra cada concepto de la factura; para cada uno eliges el producto y el **factor** (cuántas piezas o kg trae cada unidad de la factura; 1 caja = 24 → factor 24). Lo que no es mercancía (fletes, bolsas) se marca «no es inventario».
  3. Al registrar, entra al inventario, se actualiza el costo y **se recuerda** la equivalencia. La siguiente factura de ese proveedor llega ya llenada («recordado»).
  4. Si el código del proveedor coincide con un código de barras del catálogo, se sugiere solo.
- **Cancelar compra**: retira del inventario lo que entró. Se puede volver a importar la misma factura después de cancelarla, por ejemplo si te equivocaste de factor.

## Reglas que implementa (para que las revises)

1. **La existencia puede quedar negativa** (D-019). Si alguien vende algo sin haberlo dado de entrada, la venta pasa y el inventario lo marca en rojo.
2. **Costo = último costo de compra** (D-020). Ejemplo de la prueba: 2 cajas de refresco a $300 + IEPS $47.38 = $647.38 ÷ 48 piezas = **$13.49** por pieza.
   - El **IEPS es costo**: no lo acreditas, porque no eres contribuyente de IEPS.
   - El **IVA no es costo**: se acredita, si la factura está a tu nombre.
   - **Pregunta para el contador**: ¿último costo o costo promedio?
3. **Con factura, solo por XML** (D-021). Los datos fiscales (UUID, base e IVA por tasa, forma y método de pago) salen del XML, nunca de lo que se teclee. Así la fase 7 tendrá datos limpios para el IVA acreditable.
4. **Se rechaza una factura que no esté a nombre del negocio** (D-022). El sistema dice cómo resolverlo: pedir al proveedor que la corrija o registrarla como compra sin factura. Tampoco entran por ahora notas de crédito ni facturas en dólares.
5. **PPD**: si la factura es «pago en parcialidades o diferido», queda sin fecha de pago. El IVA de esa compra se acredita hasta que se pague; eso se resuelve en la fase 7 (complementos de pago).
6. **La tasa de venta nunca se toma de la factura.** Si la factura trae IVA 16% y tu producto se vende con 0% (o al revés), solo aparece un aviso para comentarlo con el contador.
7. **Los XML se guardan** en la carpeta de datos (`cfdi_recibidos/AAAA/UUID.xml`) y no se borran (D-023).
8. **Cancelar venta regresa mercancía; cancelar compra la retira** (D-024). El costo no se revierte.
9. **No se revisa el sello del CFDI ni su estatus ante el SAT**: requiere internet. Queda para la fase 13 o para que el contador lo verifique en su sistema.

## Mejora hecha durante la prueba manual

En la vista previa del XML, los conceptos sin sugerencia aparecían en **rojo** («Elige el producto…») antes de que eligieras algo. Ahora la primera vez se ve como una indicación gris, y el rojo solo aparece si registras sin elegir.

## Cómo probarlo a mano

1. `.\scripts\dev.ps1` (aplica la migración 0004 y arranca el servidor).
2. **Inventario inicial**: Inventario → elige un producto → «Ajustar a lo contado» con lo que hay y motivo «Inventario inicial». Ponle un **mínimo** mayor y revisa el aviso en la página de inicio.
3. Vende ese producto en la caja y revisa en su **kárdex** que bajó. Cancela la venta y revisa que regresó.
4. Registra una **merma** con causa «Dañado».
5. **Compra sin factura**: Compras → «+ Compra sin factura» → agrega un producto «por caja» y otro por kg con lo que pagaste → Registrar. Revisa que subieron la existencia y el costo.
6. **Factura XML**: captura el RFC del negocio y sube un XML **real** de un proveedor tuyo. Elige los productos y factores y registra. Luego sube otra factura del mismo proveedor y revisa que ya venga llenada.
7. Cancela una compra y revisa que el kárdex la retire.

## Pendiente / fuera de esta fase

- **Conteo físico completo** (todos los productos a la vez, con hoja de conteo) y **caducidades**: v2.
- **Carga masiva de existencias iniciales por CSV**: por ahora es producto por producto con «Ajustar». Si tienes muchos productos, lo agrego como un paso extra.
- **Notas de crédito, complementos de pago (PPD) e IVA acreditable**: fase 7.
- **Validación del CFDI ante el SAT**: fase 13 o con el contador.
- **Reportes de mermas y utilidad por producto**: fase 6.

> **Actualización (fase 13):** la validación del CFDI ante el SAT necesita internet; queda con el contador o con Facturama (fase 16).
