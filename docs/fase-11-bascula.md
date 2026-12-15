# Fase 11: báscula

Fecha: 2026-12-05 · Estado: **esperando revisión del dueño**

Alcance (PLAN.md §5): báscula por RS-232 o USB-serie (normalmente a 9600 baudios) con `pyserial`. Sin báscula, el peso se captura a mano.

> **Falta el modelo y el manual de la báscula.** Por eso todo lo que cambia entre modelos se configura en `.env` en lugar de escribirse en el código. Cuando llegue el manual, se ajustan esos valores y se prueba con la báscula real (ver «Pendiente»).

## Qué se hizo

| Pieza | Archivo | Notas |
|---|---|---|
| Lectura | `src/pos/bascula.py` | Interpreta el texto de la báscula, lee el puerto serie y espera un peso estable. Incluye una báscula simulada para probar sin aparato |
| Caja | `templates/caja/caja.html`, `rutas_bascula.py` | Botón **Pesar (F4)**, que solo aparece si hay báscula configurada |
| Diagnóstico | `/bascula` (menú **Báscula**, solo el dueño) | Muestra la configuración, los puertos serie que ve la laptop y un botón **Probar lectura** con el texto exacto que mandó la báscula |
| Configuración | `config.py`, `.env.example` | `POS_BASCULA_PUERTO`, `_BAUDIOS`, `_FORMATO`, `_COMANDO`, `_UNIDAD` y `_SEGUNDOS` |
| Dependencia | `pyproject.toml` | `pyserial` 3.5 |
| Tests | `tests/test_bascula.py` | **367 tests** en total (38 nuevos). Usan un puerto falso: no hace falta una báscula |

## Cómo funciona

### En la caja
1. El cajero pone el producto en la báscula y pulsa **Pesar** (o F4).
2. El peso llena el campo «Cant./kg» (por ejemplo `0.750`) y aparece «Peso leído: 0.750 kg. Revísalo y agrega.».
3. El cajero escanea o escribe el producto, o toca su botón rápido, y se agrega con ese peso.

**El peso nunca entra solo al ticket.** Siempre lo confirma el cajero, y lo puede corregir a mano antes de agregar.

Si algo falla (no hay báscula, el cable está suelto, el peso no se estabiliza, la báscula marca sobrecarga, está en libras o el peso es negativo), sale un mensaje en rojo que dice qué revisar. El cajero puede escribir el peso a mano: **la venta nunca se detiene por la báscula.**

### Qué entiende
Los dos modos más comunes:
- **continuo**: la báscula manda el peso todo el tiempo. Se deja `POS_BASCULA_COMANDO` vacío.
- **a petición**: hay que mandarle un comando (`P`, `W<CR>`, `<ENQ>`…) y responde.

Formatos de texto que reconoce, entre otros: `ST,GS,+  0.750kg`, `US,GS,+0.752kg` (se está moviendo), ` 1.250 kg`, `0,750`, `750 g` y `<STX>0.500<ETX>`.

- **Peso estable**: si la báscula marca estable (`ST`) o en movimiento (`US`), se respeta. Si no lo indica, se esperan dos lecturas iguales seguidas.
- La primera línea, que puede llegar cortada, se descarta.
- El peso se redondea al gramo y el máximo es 100 kg, como en la caja.
- **Rechaza** libras u onzas, peso negativo (hay que poner la báscula en cero), sobrecarga (`OL`, `----`) y más de 100 kg.

### Seguridad
- El celular no puede leer la báscula: lo bloquea la regla de la fase 9.
- La página de diagnóstico es solo del dueño. El cajero solo puede pesar.
- Si la configuración está mal escrita (por ejemplo, el formato `9Z9`), el POS arranca igual y la página **Báscula** lo explica.

## Prueba manual (hecha el 2026-12-05)
Con la base de prueba y `POS_BASCULA_PUERTO=simulada:0.750`:
- **Caja → F4**: llenó «Cant./kg» con `0.750` y mostró el aviso. El cursor regresó al campo de escaneo. Con `JIT` + Enter, el jitomate entró con 0.750 kg a $32.00/kg = **$24.00**.
- **Báscula → Probar lectura**: 0.750 kg, estable «Sí», texto `ST,GS,+0.750kg`. Se listaron los puertos de esta laptop (COM3 y COM4, que son de Bluetooth).
- Con `POS_BASCULA_PUERTO=COM9` (no existe), **F4** mostró en rojo «No se pudo abrir la báscula en COM9. Revisa el cable, el puerto y los permisos…» y la caja siguió funcionando.

## Cómo probarlo a mano
1. Sin aparato, pon en `.env`:
   ```
   POS_BASCULA_PUERTO=simulada:0.750
   ```
   y arranca:
   ```powershell
   .\scripts\dev.ps1
   ```
2. Ve a **Caja**, pulsa **F4** y luego escribe `JIT` + Enter (o toca un botón rápido de granel). Revisa el ticket.
3. Ve a **Báscula** → **Probar lectura**.
4. Con la báscula real:
   - conéctala;
   - en **Báscula**, busca su puerto en la lista;
   - pon en `.env` el puerto, los baudios y el formato del manual;
   - reinicia el POS y pulsa **Probar lectura** con un peso conocido.

   Si dice «no se entiende», manda una foto de esa pantalla con el «texto que mandó la báscula»: con eso se ajusta.

## Pendiente
- **Modelo y manual de la báscula**: baudios, formato (8N1 / 7E1), si manda el peso sola o hay que pedírselo, y formato de la respuesta. Después, una prueba con la báscula real y un peso conocido.
- **En Fedora**: agregar al usuario del POS al grupo `dialout` (`sudo usermod -aG dialout <usuario>`). Si el adaptador USB-serie cambia de nombre al reconectarlo, crear una regla udev con un nombre fijo (fase 13).
- Básculas que solo funcionan como teclado (HID) o con etiquetas de código de barras con peso: no se cubren. Si la báscula es de ese tipo, se ve con el manual.

> **Actualización (fase 13):** regla udev con nombre fijo en `deploy/udev/99-pos-bascula.rules` (falta el modelo de la báscula); el servicio corre como `pos` dentro de `dialout`.

> **Actualización (2026-12-15): báscula del negocio.** Es una **Sanitary BMS-40** (40 kg, división de 2 g, mínimo 100 g). El dueño confirmó que solo tiene la entrada de corriente, sin salida de datos: **no se puede conectar**. `POS_BASCULA_PUERTO` se queda vacío y el peso se escribe a mano. Si se cambia, la marca vende la BMS-40-USB; antes de comprarla hay que confirmar que aparezca como puerto COM y pedir el protocolo.
