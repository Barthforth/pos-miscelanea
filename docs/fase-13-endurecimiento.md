# Fase 13: endurecimiento

Fecha: 2026-12-05 · Estado: **esperando revisión del dueño**

Alcance (PLAN.md §7 y §8): roles, bitácora, respaldos, firewall, arranque automático y kiosco.

## Qué se hizo

| Pieza | Archivo | Notas |
|---|---|---|
| Bitácora | `migrations/versions/0010_bitacora.py`, `src/pos/bitacora.py` | La tabla `bitacora` es de **solo agregar**: la base rechaza cambiar o borrar renglones (triggers) |
| Pantalla de bitácora | `/bitacora` (menú **Bitácora**, solo el dueño) | Filtros: fechas, usuario, texto y «solo rechazos y errores» |
| Respaldos | `src/pos/respaldo.py`, `/respaldos` (menú **Respaldos**) | Copia consistente, verificada, 30 días de retención, prueba de restauración |
| Permisos | `tests/test_seguridad.py` | Toda ruta pide sesión, y una matriz fija dice qué puede hacer el cajero |
| Cabeceras de seguridad | `src/pos/seguridad.py` | CSP, anti-marcos, sin caché en páginas con datos |
| Producción en Fedora | `deploy/` | Servicio systemd endurecido, respaldo diario, firewall solo para la red local, kiosco, udev de la báscula, HTTPS opcional e instalador |
| Tests | `test_bitacora.py`, `test_respaldo.py`, `test_seguridad.py` | **405 tests** en total (23 nuevos) |

## Bitácora
- Se registra **cada acción que cambia algo** (todo POST), y además las descargas de datos fiscales (XML/CSV). Esto incluye:
  - entradas con PIN y desde el celular, tanto las buenas como las fallidas;
  - cobros, cancelaciones, quitar productos o cambiar cantidades del ticket, y vaciarlo;
  - apertura y corte de turno, y entradas y salidas de efectivo;
  - abonos y su anulación, y clientes de fiado;
  - catálogo, mermas y ajustes, compras y pagos a proveedores;
  - factura global y datos fiscales;
  - usuarios y PIN;
  - preguntas al asistente y propuestas agregadas;
  - respaldos.
- **No** se registra escanear un producto en la caja (sería ruido). Quitarlo o bajar la cantidad sí se registra.
- El detalle es el mismo mensaje que vio el usuario («Abono de $40.00 registrado…»). **Nunca** se guardan PIN, contraseñas ni el formulario.
- Resultado:
  - «ok»;
  - «rechazado»: sin permiso, PIN incorrecto o validación fallida;
  - «error»: falla del sistema.
- «Desde» dice **caja** (la laptop), la IP del celular, o **sistema** (el respaldo diario).
- Una ruta nueva no puede quedar fuera: un test exige que cada POST esté descrito en `ACCIONES`.
- Límite honesto: alguien con acceso de administrador a la laptop podría quitar los triggers. Los respaldos diarios guardan copias de la bitácora fuera de su alcance si la copia extra va a una USB.

## Respaldos
- **Cómo se hace**: con la API de respaldo de SQLite, que saca una foto coherente aunque se esté cobrando. Nunca se copia `pos.db` a mano.
- **Verificación**: cada respaldo pasa `integrity_check` y debe tener la versión de migración. Si sale dañado, se descarta y se avisa.
- **Retención**: 30 días, pero siempre quedan **al menos los 7 más recientes** (por si la laptop estuvo apagada un mes).
- **Copia extra** (`POS_RESPALDO_EXTRA`, recomendada a una USB): si no está conectada, el respaldo local se hace igual y se avisa.
- **Automático** en Fedora: `pos-respaldo.timer`, a las 23:30. Si la laptop estaba apagada, respalda al encender.
- **Aviso en Inicio** (para el dueño) si el último respaldo tiene más de un día.
- **Prueba de restauración** (botón): abre una copia del respaldo y cuenta tablas, ventas y productos, sin tocar la base en uso.
- **Restaurar** es solo desde la terminal y con el servicio detenido. Antes guarda la base actual como `antes-de-restaurar-…`:
  ```bash
  sudo systemctl stop pos-miscelanea
  sudo -u pos /opt/pos-miscelanea/.venv/bin/python -m pos.respaldo restaurar /var/lib/pos-miscelanea/respaldos/pos-AAAAMMDD-HHMMSS.db --si
  sudo systemctl start pos-miscelanea
  ```
  Otros comandos: `python -m pos.respaldo crear | listar | probar [archivo]`.
- Los respaldos tienen permisos 600, porque contienen ventas y datos fiscales.

## Roles y seguridad de la app
- **Matriz de permisos** (test): el cajero puede usar caja, cobro, báscula y ventas (consulta). También puede cancelar o anular abonos, pero con el PIN del dueño. Y además: fiado (consultar y abonar), asistente, catálogo e inventario (consulta y mermas), su turno y el corte que él cerró. **Todo lo demás es del dueño.** Si alguien agrega una pantalla, el test obliga a decidir quién la usa.
- **Toda ruta pide sesión**, salvo la entrada, `/salud` y los archivos del celular sin datos. Hay un test que recorre todas.
- **Cabeceras**:
  - CSP: solo recursos de la propia app; ninguna plantilla carga nada de internet, y un test lo revisa;
  - `X-Frame-Options: DENY`;
  - `nosniff`;
  - `Cache-Control: no-store` en páginas con datos.
- **Documentación automática de la API** (`/docs`): apagada en producción.
- **IP real**: el servidor arranca con `--no-proxy-headers`, así nadie puede hacerse pasar por la caja con la cabecera `X-Forwarded-For`.
- **HTTPS opcional**: con `POS_COOKIE_SEGURA=true`, la cookie de sesión solo viaja cifrada.

## Producción en Fedora (`deploy/`)
| Archivo | Para qué |
|---|---|
| `instalar.sh` | Instala o actualiza. Crea el usuario `pos`, copia el código a `/opt`, crea el entorno con uv y la configuración en `/etc/pos-miscelanea/pos.env`. **Respalda antes de actualizar** y arranca los servicios |
| `systemd/pos-miscelanea.service` | Servicio endurecido: usuario sin privilegios que solo escribe en `/var/lib/pos-miscelanea`, arranque automático y reinicio si se cae. Aplica migraciones al arrancar |
| `systemd/pos-respaldo.{service,timer}` | Respaldo diario |
| `systemd/ollama.service.d/solo-local.conf` | Ollama escucha solo en la laptop |
| `firewalld/abrir-puerto.sh` | Abre **solo** el puerto de la app y **solo** para la red local (rechaza redes que no sean privadas). `--quitar` para deshacer |
| `kiosco/` | Al iniciar sesión, Firefox abre la caja a pantalla completa cuando el POS ya responde. Para salir: Alt+F4 |
| `udev/99-pos-bascula.rules` | Nombre fijo `/dev/bascula` para el adaptador USB-serie. **Falta** el modelo de la báscula para llenarlo |
| `tls/generar-certificado.sh` | HTTPS opcional: crea una CA propia de la tienda y un certificado para la IP de la laptop. La CA se instala en el celular |
| `pos.env.example` | Configuración de producción comentada |

Notas:
- **SELinux** se queda activo. El instalador aplica `restorecon` a lo que copia. El servicio corre con el contexto por omisión de los servicios de systemd. Si SELinux bloquea algo, se revisa con `sudo ausearch -m avc -ts recent`; no se desactiva.
- **CSD y llaves del PAC** (fase 16): irán en `/etc/pos-miscelanea/` (root:pos, 640). Nunca en el repo, que ya ignora `*.key`, `*.cer`, `*.pem` y `.env`.
- **XML de CFDI ≥ 5 años**: hoy viven dentro de la base, así que entran en cada respaldo. Para guardarlos más de 30 días, conviene **sacar cada mes una copia** de un respaldo a la USB o a otro disco y conservarla (ver «Pendiente»).
- Los scripts se revisaron con `bash -n`. **No se han probado en un Fedora real**: eso se hace en el piloto.

## Prueba manual (hecha el 2026-12-05, en Windows)
Con una copia de la base de prueba, migrada a 0010:
- **Inicio** mostró «Todavía no hay ningún respaldo de la base».
- **Respaldar ahora**: «Respaldo listo: pos-20261205-184025.db (280 KB, verificado)».
- **Probar restauración**: «Se puede restaurar: 26 tablas, 5 ventas, 4 productos (migración 0010)».
- **Terminal**: `python -m pos.respaldo crear` hizo el respaldo y quedó en la bitácora como «Respaldo diario · sistema». `listar` mostró los dos respaldos. `restaurar` sin `--si` se negó.
- **Bitácora**: registró en orden la entrada fallida («PIN incorrecto», rechazado), la entrada buena, el respaldo, la prueba y el alta de «Doña Lupe».
- **Intento de alterar la bitácora** directo en SQLite: «La bitácora no se puede modificar» / «no se puede borrar».
- **Cabeceras**: CSP, `X-Frame-Options: DENY`, `nosniff` y `no-store` presentes. En la caja no hubo errores de CSP en la consola.
- **Se encontró y corrigió un detalle**: si el navegador ya traía la sesión del dueño, un intento fallido de la cajera quedaba a nombre del dueño. Ahora queda a nombre de quien lo intentó, y hay un test.

## Cómo probarlo a mano
1. Arranca (el script aplica la migración 0010):
   ```powershell
   .\scripts\dev.ps1
   ```
2. Equivócate una vez de PIN y luego entra como dueño.
3. **Respaldos** → «Respaldar ahora» y luego «Probar restauración».
4. Haz algo (un cobro, un abono, una merma) y abre **Bitácora**. Prueba los filtros.
5. Entra como cajero y abre `/bitacora` o `/usuarios`: debe decir que es solo del dueño (y eso también queda en la bitácora como rechazo).
6. En la terminal:
   ```powershell
   uv run python -m pos.respaldo listar
   ```

## Pendiente
- **En la laptop de Fedora**:
  - correr `sudo deploy/instalar.sh`;
  - si se usa el celular, `sudo deploy/firewalld/abrir-puerto.sh`;
  - el kiosco para el usuario de la caja;
  - probar una restauración real.
- **Modelo de la báscula**, para la regla udev.
- **USB de respaldo**: decidir si se usa una (`POS_RESPALDO_EXTRA`). Recomendado.
- **XML de CFDI ≥ 5 años**: hoy la retención de 30 días no basta sola. Propuesta (D-075): copia mensual a la USB, conservada 5 años. Se puede automatizar en el piloto.
- **HTTPS**: opcional. Decidir si se activa (requiere instalar la CA en el celular).
- **Validación de CFDI ante el SAT** (prometida en la fase 5): necesita internet, así que se queda con el contador o con Facturama (fase 16).
