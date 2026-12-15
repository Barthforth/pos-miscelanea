# Fase 16: timbrado de la factura global con Facturama

Fecha: 2026-12-05 · Estado: **aprobada por el dueño el 2026-12-15** (probada solo en modo simulado; falta el sandbox de Facturama)

Alcance: timbrar la factura global que ya se preparaba en la fase 8, guardar el XML timbrado, una cola para cuando no hay internet y la cancelación ante el SAT. El dueño indicó iniciar esta fase el 2026-12-05.

> **Todavía no se ha timbrado nada real.** No hay cuenta de Facturama ni CSD cargado. Todo se probó con un facturador **simulado** (no sale a internet) y con respuestas falsas de Facturama en las pruebas automáticas. El primer paso es probarlo con una cuenta de **pruebas** (sandbox) de Facturama (D-082).

## Qué se hizo

| Pieza | Archivo | Notas |
|---|---|---|
| Conexión con Facturama | `src/pos/facturador.py` | API Web (un solo emisor). Timbrar, bajar XML, buscar por serie-folio y cancelar. Sin librerías nuevas |
| Simulado | `src/pos/facturador.py` | `FacturadorSimulado`: inventa el UUID; su XML dice SIMULADO. Para practicar |
| Base de datos | `migrations/versions/0013_timbrado.py` | Columnas en `facturas_globales`: Id del proveedor, intentos, error, «por verificar», cancelación y acuse |
| Pantallas | `templates/factura_global/` | Timbrar o reintentar, «Timbrar de todos modos», bajar XML y cancelar con PIN |
| Respaldo de los XML | `src/pos/respaldo.py` | Cada respaldo copia `cfdi_emitidos/`; nunca los borra |
| Configuración | `config.py`, `.env.example`, `deploy/pos.env.example` | `POS_FACTURADOR`, `POS_FACTURAMA_USUARIO`, `POS_FACTURAMA_CONTRASENA` |
| Bitácora | `bitacora.py` | Timbrado (logrado o fallido), bajar XML y cancelación (incluye los intentos rechazados) |
| Tests | `tests/test_timbrado.py` | **442 tests** en total (13 nuevos) |

## Cómo funciona

### Timbrar
1. Como antes: se **prepara** la global del periodo cerrado y se revisan el XML sin timbrar y el CSV.
2. **Timbrar** manda a Facturama los mismos datos, con los montos que se guardaron al cobrar cada ticket. **El POS no recalcula impuestos.**
3. Facturama sella con el CSD del dueño y regresa el UUID. El POS guarda el XML en `datos/cfdi_emitidos/AAAA/UUID.xml` y compara el total timbrado con el preparado. Si no coinciden, lo avisa para revisarlo con el contador.
4. Si el XML no se pudo bajar en ese momento, la factura queda timbrada igual y aparece el botón **Bajar XML del proveedor**.

### Sin internet: la cola
- Si no hay conexión, la global **sigue preparada**, ahora «en cola», con el error y el plazo. La lista de facturas globales muestra «En cola para timbrar».
- Se reintenta con el mismo botón (**Reintentar timbrado**). No hay reintento automático: el dueño decide cuándo (D-084).
- Si Facturama **rechaza** la factura (por ejemplo, un código postal equivocado), su mensaje se muestra tal cual. Se corrige y se vuelve a intentar.

### Que no se timbre dos veces
Si la conexión se corta **después** de enviar, puede que Facturama sí la haya timbrado. Entonces la global queda **«por verificar»**:
- Al reintentar, el POS primero **busca la serie-folio en Facturama**. Si la encuentra, guarda ese UUID y no vuelve a enviar.
- Si no se puede buscar, **no reenvía**. Pide revisar el panel de Facturama y solo con la casilla «ya busqué y no existe» deja **Timbrar de todos modos**.

### Cancelar una global timbrada
- Desde el detalle: motivo SAT **02** («con errores sin relación»), por qué se cancela y **PIN del dueño**.
- Al cancelar, los tickets **quedan libres**: el periodo vuelve a salir como pendiente y se prepara otra global con folio nuevo.
- El acuse de cancelación se guarda junto al XML.
- Una global timbrada **de prueba** (sandbox o simulado) no existe ante el SAT: se cancela solo en el POS.
- El motivo 01 (sustitución) no está todavía (D-083, **confirmar con el contador**).

### Pruebas y reales nunca se mezclan
- Con `facturama-pruebas` o `simulado`, la factura dice **TIMBRADO DE PRUEBA: no tiene validez fiscal**. Su XML va en `cfdi_pruebas/` y no se respalda.
- Una factura real solo se puede cancelar con Facturama en producción.

## Configuración (`/etc/pos-miscelanea/pos.env`)

| Ajuste | Qué es |
|---|---|
| `POS_FACTURADOR` | Vacío = sin conexión (como en la fase 8). `simulado` = practicar sin internet. `simulado-sin-internet` = ver la cola. `facturama-pruebas` = sandbox (CFDI sin validez). `facturama` = producción |
| `POS_FACTURAMA_USUARIO` / `POS_FACTURAMA_CONTRASENA` | Los de la cuenta de Facturama (la de pruebas y la real son distintas). Solo en este archivo (root:pos, 640), nunca en el repositorio |
| `POS_FACTURADOR_SEGUNDOS` | Cuánto esperar a Facturama (40 por omisión) |

Si falta el usuario o la contraseña, o el valor está mal escrito, el POS **arranca igual**: queda sin conexión y lo explica en Factura global.

### Pasos para conectar Facturama (cuando lo decidas)
1. Crea una cuenta de **pruebas** en Facturama (dev.facturama.mx) y pon `POS_FACTURADOR=facturama-pruebas` con su usuario y contraseña. Reinicia: `sudo systemctl restart pos-miscelanea`.
2. Timbra una global de prueba, bájale el XML, cancélala, y prueba un ticket con productos al 0%. Así se confirma D-082.
3. Con el contador: revisa el XML de prueba y confirma D-083.
4. Contrata la cuenta real, carga el **CSD** en el panel de Facturama y verifica que el RFC y el régimen (626 RESICO) de la cuenta sean los de la constancia.
5. Cambia a `POS_FACTURADOR=facturama` con el usuario y la contraseña reales.

## Prueba manual (hecha el 2026-12-05)
Con una copia de la base de prueba, el RFC de pruebas del SAT y la periodicidad diaria:
- Con `simulado-sin-internet`: se preparó la global G-1 del 04/12 ($22.00) y se pulsó Timbrar. Salió «No se timbró» y la factura quedó **en cola**, con 1 intento y el plazo visible.
- Se reinició con `simulado` y se pulsó **Reintentar timbrado**: quedó timbrada **DE PRUEBA**. El XML se guardó en `cfdi_pruebas/2026/` y su descarga dice SIMULADO y `_PRUEBA.xml`.
- Se canceló con el motivo 02 y el PIN: el ticket 2 volvió a los periodos pendientes y la lista muestra «cancelada (prueba)».
- La bitácora tiene el intento fallido (error), el timbrado, la descarga y la cancelación con su detalle.
- Se corrigieron dos detalles: el plural del aviso («Su ticket quedó libre») y que el CSV de una factura cancelada salía vacío (ahora ya no se muestra).
- **No se probó con Facturama real ni con el sandbox** (no hay cuenta todavía).

## Cómo probarlo a mano
1. Arranca sin internet simulado:
   ```powershell
   $env:POS_FACTURADOR="simulado-sin-internet"; uv run uvicorn pos.main:crear_app --factory --port 8016 --no-proxy-headers
   ```
2. **Fiscal → Factura global**: prepara un periodo cerrado y pulsa **Timbrar**. Debe decir «No se timbró» y quedar **En cola**.
3. Detén el POS y arráncalo con `$env:POS_FACTURADOR="simulado"`. Abre la factura y pulsa **Reintentar timbrado**. Debe quedar «timbrada» con el aviso de prueba y el XML con SIMULADO.
4. **Cancelar esta factura**: motivo 02, una nota y el PIN. Los tickets vuelven a los periodos pendientes; prepara de nuevo y sale el folio siguiente.
5. **Bitácora**: el intento fallido, el timbrado y la cancelación.

## Fuera de esta fase
- **Factura individual** a un cliente con RFC: necesita la clave SAT de cada producto y la unidad, que hoy no están en el catálogo. Se propone como fase aparte, con el contador.
- **Complemento de pago** (fiado facturado a crédito, PPD) y **nota de crédito** (egreso).
- **PDF** de la factura: lo da el panel de Facturama.
- **Reintento automático** de la cola: hoy es con el botón.
