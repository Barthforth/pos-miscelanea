# Fase 4 — Caja (ventas, cobro, usuarios)

Fecha: 2026-12-03 · Estado: **esperando revisión del dueño**

## Qué se hizo

| Pieza | Archivo | Notas |
|---|---|---|
| Esquema | `migrations/versions/0003_caja.py`, `src/pos/modelos.py` | Tablas `usuarios`, `ventas`, `venta_lineas` y `pagos`, más la columna `productos.boton_rapido`. La base revisa con CHECKs que total = total16 + total0 y que total16 = base16 + IVA16 |
| Usuarios | `src/pos/usuarios.py`, `rutas_usuarios.py` | Configuración inicial (primer dueño), entrar/salir con PIN, alta de usuarios, cambio de PIN, activar/desactivar |
| Lógica de venta | `src/pos/ventas.py` | Cantidades, importe por renglón, desglose de IVA, cobro, espera/retomar, cancelación y resumen del día. Las funciones de cálculo son puras y están probadas aparte |
| Pantallas | `rutas_caja.py`, `web/templates/caja/` | Caja, Cobrar, Comprobante (con cambio en grande) y Ventas del día |
| Permisos | `deps.py`, `rutas_catalogo.py` | Todo pide sesión. Solo el dueño edita el catálogo, importa CSV y administra usuarios |
| Tests | `tests/test_ventas.py`, `test_usuarios.py`, `test_rutas_caja.py` (+ los anteriores ajustados para iniciar sesión) | **173 tests**, incluido uno con Hypothesis que prueba que el desglose siempre cuadra |

## Cómo se usa la caja

- **Escanear**: el cursor siempre regresa al campo de escaneo (el lector "teclea" ahí y manda Enter).
- **Varias piezas**: `3*7501234567890`, o escribe `3` en «Cant./kg» y luego escanea.
- **Granel**: escribe el peso en «Cant./kg» (`0.750`, `1.5kg` o `750g`) y luego el código, o usa `0.750*JIT`.
- **Por nombre**: si escribes `papas` y solo hay una coincidencia, se agrega. Si hay varias, aparece «Elige el producto».
- **Botones rápidos**: para productos sin código (huevo, tortilla, jitomate). Se activan con la casilla «Botón rápido» del catálogo.
- **Renglón repetido**: si escaneas dos veces el mismo producto por pieza, se suma al mismo renglón.
- **Cambiar cantidad**: escribe la cantidad en el renglón y presiona Enter. El ✕ quita el renglón.
- **En espera**: guarda el ticket con un nombre ("Señora Lupe") para atender a otro cliente, y luego «Retomar».
- **F2** = Cobrar. **Esc** = limpiar el campo de escaneo.
- **Cobrar**: efectivo (con botones $20…$1000 y «Exacto»), tarjeta, transferencia, o una combinación. El cambio se calcula en vivo y luego aparece en grande.
- **Cancelar**: desde el comprobante, con PIN de un dueño y un motivo. Un cajero puede cancelar si el dueño teclea su PIN.

## Reglas que implementa (para que las revises)

1. **IVA por ticket y por tasa** (D-012). Ejemplo real de la prueba manual: 2 refrescos ($36.00, 16%) + 0.750 kg de jitomate ($24.00, 0%) + 1 huevo ($3.50, 0%) = **$63.50**. Tasa 16%: base $31.03 + IVA $4.97. Tasa 0%: $27.50. **Pregunta para el contador**: ¿le sirve desglosar por ticket, o prefiere por renglón? La diferencia es de centavos y la factura global (fase 8) depende de esto.
2. **El precio se congela al agregar** el producto al ticket (D-016).
3. **Una venta cobrada no se modifica**; solo se cancela, y queda la huella de quién lo hizo y por qué (D-015). Las canceladas aparecen en «Ventas» marcadas como tales y no suman.
4. **Solo el efectivo da cambio** (D-018). Si pagan $40 con tarjeta y $50 en efectivo de un ticket de $59, el cambio es $31.
5. **PIN** de 4 a 8 dígitos (D-014). Tras 5 errores, ese usuario espera 5 minutos. El bloqueo vive en memoria: se reinicia si reinicias el servidor.
6. **No se puede desactivar al último dueño activo**, para no quedar fuera del sistema.
7. **Horas**: se guardan en UTC y se muestran en hora del centro de México. «Ventas del día» usa el día local (de 00:00 a 23:59 en Puebla).

## Error encontrado y corregido en la prueba manual

Si se tocaba un botón rápido (o se escaneaba) y **enseguida** se presionaba F2, el navegador abandonaba el envío y **el último producto no entraba al ticket**: se habría cobrado de menos. Ahora, si F2 llega mientras se envía un producto, la caja espera a que se agregue y después abre «Cobrar». Si el producto no entró (por ejemplo, «No se encontró»), se queda en la caja para que veas el aviso.

Esto está en JavaScript del navegador y los tests de Python no lo cubren; se verificó a mano.

## Cómo probarlo a mano

1. `.\scripts\dev.ps1` (aplica la migración 0003 y arranca el servidor).
2. Abre http://127.0.0.1:8000. Como aún no hay usuarios, te pedirá crear el **dueño** con nombre y PIN.
3. En **Catálogo**, marca «Botón rápido» en un producto por kg (o crea uno).
4. En **Caja**:
   - escanea o escribe un código;
   - prueba `2*código`;
   - pon `750g` en «Cant./kg» y toca el botón rápido;
   - cambia una cantidad en el renglón.
5. **F2**, toca «$100» y revisa el cambio. Confirma.
6. En el comprobante, abre «Cancelar esta venta», escribe un motivo y tu PIN. Revisa que en **Ventas** aparezca como cancelada y no sume.
7. En **Usuarios**, crea un cajero. Sal y entra como cajero: debe poder cobrar, pero no editar el catálogo ni ver Usuarios.

## Pendiente / fuera de esta fase

- **Impresión del ticket**: fase posterior; falta el modelo de impresora.
- **Corte de caja** (fondo inicial, retiros, arqueo): no entra aquí.
- **Inventario**: las ventas todavía no descuentan existencias.
- **Báscula**: el peso se teclea; falta el manual de la báscula para leerlo directo.
