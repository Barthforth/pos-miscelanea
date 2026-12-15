# Fase 3 — Catálogo de productos

Fecha: 2026-12-03 · Estado: **esperando revisión del dueño**

## Qué se hizo

| Pieza | Archivo | Notas |
|---|---|---|
| Esquema | `migrations/versions/0002_catalogo.py`, `src/pos/modelos.py` | Tablas `categorias`, `productos` y `cambios_producto` (bitácora). Hay CHECKs en la base: tasa `'16'`/`'0'`, unidad `pieza`/`kg`, precio > 0 y clave SAT de 8 dígitos |
| Reglas | `src/pos/catalogo.py` | Validación (`ProductoEntrada`), alta, edición con bitácora, búsqueda, búsqueda por código e importación CSV |
| Pantallas | `src/pos/rutas_catalogo.py`, `web/templates/catalogo/` | Lista con buscador, alta/edición, importar CSV con vista previa y plantilla descargable. Sin JavaScript |
| API JSON | mismo archivo | `GET /api/productos?q=`, `GET /api/productos/codigo/{código}` (para el lector en la fase 4), `POST /api/productos`, `PUT /api/productos/{id}` |
| Tests | `tests/test_catalogo.py`, `test_importacion_csv.py`, `test_rutas_catalogo.py`, `test_modelos.py` | 105 tests en total. Uno verifica que los modelos ORM coinciden con las migraciones |

## Reglas que implementa (para que las revises)

1. **La tasa de IVA es obligatoria y no tiene valor por defecto**, ni en el formulario, ni en el CSV, ni en la base de datos (un `INSERT` sin tasa falla).
   - Se aceptan `16`, `16%`, `0.16`, `0`, `0%` y `0.00`.
   - Se rechazan `8`, `exento` y los números (deben ir como texto).
2. **Cada producto tiene la casilla "Tasa confirmada por el contador"**, que empieza desmarcada. El catálogo muestra un aviso con cuántos faltan y un filtro "Solo sin confirmar". Así puedes cargar el catálogo ya y marcar cada tasa cuando el contador la valide.
3. **El precio es con IVA incluido** (el precio de anaquel). **El costo es sin IVA**, porque el IVA de las compras es acreditable. Todo se guarda en centavos.
4. **Clave SAT de unidad por defecto**: `H87` para pieza y `KGM` para kg. Es un mapeo fijo; la tasa sí nunca se deduce.
5. **Bitácora**: los cambios de precio, costo, tasa y confirmación se guardan con su valor anterior, su valor nuevo y el origen (manual o CSV). Se ven al editar el producto.
6. **El código interno se busca sin distinguir mayúsculas** (`pan1` = `PAN1`). Un producto inactivo no aparece al escanear.

## Importación CSV

- Columnas obligatorias: `nombre`, `unidad_venta`, `precio` y `tasa_iva`. Las demás son opcionales. La plantilla se descarga en `/catalogo/plantilla.csv`.
- Acepta coma o punto y coma como separador, y archivos en UTF-8 o guardados desde Excel (Windows-1252).
- **Vista previa obligatoria**: primero muestra qué se va a crear, actualizar o rechazar, y no escribe nada. Al confirmar, **se importa todo o nada**.
- Para emparejar con productos existentes usa el código de barras, luego el código interno y, si la fila no trae códigos, el nombre exacto. **Al actualizar solo se cambian las columnas que vienen en el archivo**, así que un CSV con solo `codigo_barras,nombre,unidad_venta,precio,tasa_iva` sirve para actualizar precios sin borrar costos.
- Se reportan como error, con número de línea: códigos repetidos dentro del archivo, un código que ya es de otro producto, y una fila que reemplazaría el código de barras de un producto existente.

## Bug corregido en `pos.dinero` (fase 2)

`de_texto("28,00")` quitaba la coma y devolvía **$2,800** en lugar de $28. Ahora la coma solo se acepta como separador de miles bien formado (`1,234.56`). `28,00` se rechaza con el mensaje "usa punto decimal". Lo detectó un test de importación con un CSV estilo Excel.

## Cómo probarlo a mano

```powershell
cd ruta\a\pos-miscelanea
uv run pytest
.\scripts\dev.ps1
```

1. Abre http://127.0.0.1:8000/catalogo. Tu base de desarrollo (`var/pos.db`) ya tiene 5 productos **de ejemplo** con tasas sin confirmar.
2. **Nuevo producto**: deja la tasa en "— Elegir —". El navegador no te deja guardar, y si se salta esa validación, el servidor la rechaza.
3. Edita el precio de un producto y marca "El contador confirmó la tasa". Al volver a abrirlo se ven los cambios en la bitácora.
4. **Importar CSV**: descarga la plantilla, ábrela en Excel, agrega filas y súbela. Revisa la vista previa antes de confirmar.
5. Prueba el lector: escanea un código de barras en el buscador del catálogo o en `http://127.0.0.1:8000/api/productos/codigo/<código>`.

Para empezar desde una base vacía: borra la carpeta `var/` y corre `uv run alembic upgrade head`.

## Pendiente para ti

- **Lista de tasas validada por el contador**: cuando la tengas, se carga con el CSV. Puedes incluir la columna `tasa_confirmada` con `sí` para las que él validó.
- Para la fase 4 (caja): **modelo del lector de código de barras** y confirmar que envía Enter al final.
- Todavía no hay usuarios ni roles: cualquiera que abra la página puede editar precios. Por ahora el servidor solo escucha en 127.0.0.1. Propongo agregar el login con PIN de dueño/cajero en la fase 4, antes de cobrar.
