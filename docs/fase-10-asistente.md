# Fase 10: asistente con IA local (Ollama)

Fecha: 2026-12-05 · Estado: **esperando revisión del dueño**

> **La IA nunca calcula impuestos ni modifica datos por sí sola.** Solo llama funciones del sistema y explica lo que regresan (PLAN.md §1.4 y §6).

Alcance (PLAN.md §6):
- consultas: ventas de hoy o de la semana, productos por acabarse, IVA del mes;
- captura asistida: el asistente **propone** los renglones y el usuario **confirma**;
- explicar el reporte fiscal en lenguaje simple;
- llamadas a herramientas (*tool calling*), sin números inventados; toda escritura requiere confirmación; el POS funciona sin Ollama; responde en español y corto.

## Qué se hizo

| Pieza | Archivo | Notas |
|---|---|---|
| Herramientas | `src/pos/asistente_herramientas.py` | 7 funciones de **solo lectura**: `ventas`, `mas_vendidos`, `por_acabarse`, `buscar_producto`, `proponer_ticket`, `resumen_fiscal`, `factura_global_pendiente`. Usan las mismas funciones de los reportes, del módulo fiscal y de la factura global |
| Asistente | `src/pos/asistente.py` | Cliente de Ollama (solo en esta máquina, sin dependencias nuevas), instrucciones del modelo, ciclo de llamadas a herramientas y detector de montos no respaldados |
| Pantalla | `rutas_asistente.py`, `templates/asistente/asistente.html` | Menú **Asistente** (dueño y cajero): pregunta, preguntas de ejemplo, respuesta, tarjetas con los datos del sistema y la propuesta para el ticket |
| Configuración | `src/pos/config.py` | `POS_OLLAMA_URL`, `POS_OLLAMA_MODELO` (por omisión `qwen2.5:3b-instruct`) y `POS_OLLAMA_SEGUNDOS`. Se arreglaron los acentos dañados de ese archivo |
| Tests | `tests/test_asistente.py` | **329 tests** en total (22 nuevos). Usan un modelo falso con guion; nunca dependen de Ollama |

## Cómo funciona

### El modelo no ve la base de datos
El modelo solo recibe la pregunta, las instrucciones y la lista de herramientas. Cuando necesita un dato, pide una herramienta; el **sistema** la ejecuta y le regresa el resultado **ya calculado y en texto** («$76.00»), para que lo copie y no haga cuentas.
- Todas las herramientas son de solo lectura. Además, después de cada una la sesión de base de datos se **revierte**: aunque una herramienta intentara escribir, no se guardaría (hay un test que lo prueba).
- Los argumentos que manda el modelo se validan (periodos de una lista cerrada, textos recortados, campos de más ignorados). Si están mal, se le regresa el error para que corrija.
- Máximo 4 rondas de herramientas por pregunta. Si no termina, se muestran los datos que alcanzó a consultar.

### Las cifras se muestran tal como salen del sistema
Debajo de la respuesta aparece una tarjeta por cada consulta, con los datos que dio el sistema («datos del sistema»). **Esa tarjeta es la fuente**, no el texto del modelo.

**Detector de montos no respaldados**: si el texto del modelo trae un monto (`$…` o un número con 2 decimales) que no aparece en lo que dieron las herramientas ni en la pregunta, sale un aviso: «Ojo: $X no sale de los datos del sistema».

### Captura asistida
«Agrega 2 refrescos y medio kilo de jitomate» → el modelo llama `proponer_ticket`. El **sistema**:
- busca cada producto, por código o por palabras del nombre en cualquier orden;
- entiende «2 piezas», «medio kilo», «un cuarto de kilo», «750 gramos» o «1,5 kg»;
- valida la cantidad con las mismas reglas de la caja.

La pantalla muestra la propuesta con casillas, cantidades editables y, si hay varios productos parecidos, una lista para elegir. **Nada se agrega hasta que el usuario pulsa «Agregar lo marcado al ticket».** Esa acción la hace el usuario, con las mismas validaciones que la caja, y después lo lleva a la caja a revisar.

### Permisos
- **Dueño**: todas las herramientas.
- **Cajero**: solo buscar productos y proponer renglones. Ventas, reportes y fiscal siguen siendo del dueño (D-031). Si el modelo pide otra, el sistema la rechaza.
- **Celular**: el asistente no está en la sección móvil. La regla de la fase 9 lo bloquea.

### Sin Ollama
Si Ollama está apagado o falta el modelo, la pantalla lo dice, con el comando `ollama pull …` si aplica. El resto del POS funciona igual. Solo se acepta una dirección de Ollama **de esta misma máquina** (127.0.0.1 / localhost): nada sale a internet.

## Decisiones (para que las revises)
- **Una pregunta a la vez** (sin memoria de la conversación). Es más simple y evita que el modelo arrastre cifras de una respuesta anterior.
- Modelo por omisión **`qwen2.5:3b-instruct`**: es pequeño, soporta herramientas y habla bien español. Depende de la RAM de la laptop de Fedora, que **sigue pendiente**. Con 8 GB, el de 3B. Con 16 GB o más se puede usar `qwen2.5:7b-instruct`, que responde mejor.
- Temperatura baja (0.1) para respuestas consistentes.

## Prueba manual (hecha el 2026-12-05)
En esta laptop de Windows (Ollama ya instalado, modelo `qwen2.5:7b-instruct`), con una base aparte:
- **«¿Cuánto vendí hoy?»** → «Hoy vendiste un total de $76.00. La mayoría de las ventas fueron con tarjeta.» La tarjeta del sistema: $76.00 en 2 tickets ($18 en efectivo y $58 con tarjeta, IVA $10.48). Correcto.
- **«Agrega 2 refrescos y medio kilo de jitomate»** → propuesta: Refresco cola 600 ml × 2 y Jitomate 0.500 kg, los dos marcados. Al confirmar, el ticket quedó en $52.00 ($36 + $16).
- **«Explícame el IVA de este mes»**: la primera vez dijo «ventas sin IVA $115.52», que era solo la parte del 16%. La cifra sí existía en los datos, así que el detector no la marcó, pero la etiqueta era engañosa. Se renombraron los campos («ventas totales sin IVA» / «de ellas tasa 16»). Al repetir: «ventas totales sin IVA $165.52, IVA $18.48, ISR RESICO $1.66 con tasa 1.00%… la declaración la valida tu contador». Todo correcto y con el aviso.
- **Tiempo de respuesta**: de **1 a 1.5 minutos** por pregunta con el modelo de 7B en esta laptop. Un «hola» sin herramientas tardó 10 s. La pantalla muestra «Pensando…». En la laptop de Fedora dependerá del procesador, de la RAM y del modelo.

**Limitación honesta:** el detector atrapa montos inventados, pero no que el modelo le ponga a una cifra real un nombre equivocado. Por eso las tarjetas con los datos del sistema siempre se muestran, y los nombres de los campos se escribieron para que no se presten a confusión.

## Cómo probarlo a mano
1. Instala Ollama y un modelo (en esta laptop ya están):
   ```powershell
   ollama pull qwen2.5:3b-instruct
   ```
2. Arranca el POS (si usas el de 7B, indícalo antes):
   ```powershell
   $env:POS_OLLAMA_MODELO = "qwen2.5:7b-instruct"
   ```
   ```powershell
   .\scripts\dev.ps1
   ```
3. Entra como dueño → **Asistente** → pulsa las preguntas de ejemplo. Compara el texto con la tarjeta «datos del sistema» y con Reportes / Fiscal.
4. Pide «agrega 3 refrescos» → revisa la propuesta → confirma → revisa el ticket en la caja.
5. Entra como cajero: pregunta «¿cuánto vendí hoy?». Debe decir que no tiene ese dato.
6. Apaga Ollama (bandeja de Windows → Quit). El Asistente debe avisar y la caja seguir cobrando normal.

## Pendiente / fuera de esta fase
- **RAM y procesador de la laptop de Fedora** para elegir el modelo. Ollama como servicio systemd va en la fase 13.
- Memoria de conversación (preguntas de seguimiento), si resulta útil en el piloto.
- Bitácora de preguntas y propuestas confirmadas (fase 13).

> **Actualización (fase 13):** las preguntas y propuestas agregadas ya quedan en la Bitácora; Ollama queda limitado a 127.0.0.1 (`deploy/systemd/ollama.service.d/`).
