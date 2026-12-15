# Fase 9: acceso desde el celular (PWA de solo lectura)

Fecha: 2026-12-05 · Estado: **esperando revisión del dueño**

Alcance (PLAN.md §1.3, §2, §7 y §8.9):
- consultar ventas, inventario y reportes desde el celular, por el Wi-Fi del negocio, sin servidores externos;
- la misma app web, instalable en la pantalla de inicio (PWA);
- **solo lectura**: desde el celular no se cobra, no se cancela y no se cambia nada;
- el celular entra con **usuario y contraseña** (no con el PIN).

## Qué se hizo

| Pieza | Archivo | Notas |
|---|---|---|
| Esquema | `migrations/versions/0008_acceso_movil.py`, `src/pos/modelos.py` | `usuarios.contrasena_hash` (vacío = sin acceso desde el celular) |
| Contraseña | `src/pos/usuarios.py` | `poner_contrasena`, `quitar_contrasena`, `autenticar_movil` (mismo scrypt y mismo bloqueo por intentos que el PIN) |
| Regla de red | `src/pos/red.py` | Distingue la laptop (127.0.0.1) del celular (cualquier otra IP). Un middleware deja al celular **solo** la sección `/m`. Calcula la dirección para abrir en el celular |
| Pantallas | `src/pos/rutas_movil.py`, `templates/movil/` | Hoy, Ventas (por día y ticket), Inventario (búsqueda y por acabarse), Reportes (periodo, por día y más vendidos) |
| PWA | `templates/movil/manifest.webmanifest`, `templates/movil/sw.js`, `web/static/icono-*.png`, `scripts/generar_iconos.py` | Ícono, nombre y modo pantalla completa. El service worker solo guarda la página «sin conexión»; **nunca guarda datos** |
| Administración | `rutas_usuarios.py`, `usuarios/lista.html` | Usuarios → **Acceso desde el celular**: dar, cambiar o quitar la contraseña, y la dirección que hay que abrir |
| Arranque | `scripts/dev.ps1 -Red`, `scripts/dev.sh --red` | Escuchar en la red local (por omisión siguen escuchando solo en la laptop) |
| Tests | `tests/test_movil.py`, `tests/conftest.py` | **307 tests** en total (29 nuevos). Los clientes de prueba ahora se conectan como la laptop; hay uno que simula el celular |

## Cómo funciona

### Laptop vs. celular
- **En la laptop** (la caja, `127.0.0.1`) todo sigue igual: se entra con PIN y se ve todo según el rol.
- **Desde cualquier otra IP** (el celular por Wi-Fi):
  - solo se puede abrir `/m/...`, el manifiesto, el service worker y los íconos. Cualquier otra página lleva a `/m`;
  - los únicos POST permitidos son entrar (`/m/entrar`) y salir. Todo lo demás responde 403 «Desde el celular solo se puede consultar»;
  - **el PIN no sirve**: hay que entrar con usuario y contraseña;
  - una cookie de sesión abierta con PIN en la laptop **no** abre `/m` desde otra IP.

La regla vive en un middleware que corre antes que cualquier ruta. Una pantalla nueva que se agregue después queda cerrada al celular sin tener que acordarse de protegerla. Además, un test revisa que la sección `/m` no tenga ningún POST salvo entrar.

### Quién puede entrar
Solo **dueños** con contraseña asignada. Desde el celular se ven ventas, utilidad y el efectivo que debe haber en caja, y eso ya era solo del dueño (D-031). La contraseña:
- tiene de 10 a 128 caracteres, no puede ser solo números y es distinta del PIN;
- se guarda con scrypt, igual que el PIN;
- después de 5 intentos fallidos bloquea 5 minutos. El contador es el mismo del PIN;
- si falla, el mensaje no dice si fue el usuario o la contraseña.

### Pantallas (`/m`)
- **Hoy**: lo vendido hoy (total, tickets, promedio, por forma de pago, tasa 16% e IVA, tasa 0%). También el turno abierto (quién lo abrió, el efectivo que debe haber, la tarjeta, el fondo, las entradas y los retiros), los avisos de productos por acabarse y de factura global pendiente, y los últimos tickets.
- **Ventas**: un día a la vez, con flechas para moverse entre días. Cada ticket muestra sus renglones, pagos, cancelación y estado de facturación.
- **Inventario**: sin búsqueda muestra lo que está por acabarse; con búsqueda, por nombre o código. Indica existencia, mínimo y precio.
- **Reportes**: botones de periodo (Hoy, Ayer, Últimos 7 días, Este mes, Mes pasado) o fechas a mano. Total, tickets, utilidad bruta y margen, ventas por día y los 10 más vendidos.

Los reportes completos, los CSV y el cálculo fiscal se quedan en la caja.

### Instalar en el celular (PWA)
El manifiesto y los íconos permiten **agregar a la pantalla de inicio**. Una limitación importante: los navegadores solo activan el *service worker* (la página «sin conexión» y la instalación como app completa) en **HTTPS** o en la propia laptop. Por `http://192.168.x.x` el celular abre bien las pantallas, y en Android/iPhone se puede «Agregar a pantalla de inicio» como acceso directo, pero sin la página «sin conexión». El HTTPS con certificado local entra en la fase 13 (endurecimiento).

## Decisiones (para que las revises)

- La conexión del celular **no va cifrada** (HTTP en la red local). Es aceptable solo si el Wi-Fi del negocio tiene contraseña (WPA2/WPA3) y los clientes no se conectan a esa misma red. Si hay Wi-Fi para clientes, debe ser otra red, la de invitados. HTTPS en la fase 13.
- La cookie de sesión dura lo mismo que en la caja: 12 horas sin uso.
- Para que el celular llegue, el servidor tiene que escuchar en la red (`-Red` / `--red`, o `--host 0.0.0.0`). Por omisión sigue escuchando solo en la laptop. En producción, `firewalld` (fase 13) abrirá solo el puerto de la app y solo en la zona de la red local.

## Prueba manual (hecha el 2026-12-05)

Base de prueba aparte, con tres productos y cuatro ventas en tres días. Vista de celular (375×812):
- Contraseña equivocada → «Usuario o contraseña incorrectos.» (401).
- Con la contraseña correcta entra a **Hoy**: $76.00 en 2 tickets ($18 en efectivo + $58 con tarjeta, IVA $10.48), turno abierto, «1 producto(s) por acabarse» y los últimos tickets.
- Ticket #4: 2 refrescos + 1 jabón = $58.00, tarjeta, «Pendiente de factura global».
- Inventario: muestra el Huevo (2 pz con mínimo 5) como por acabarse.
- Reportes, últimos 7 días: $184.00 en 4 tickets ($86 + $22 + $76). Sale el aviso de que lo vendido sin costo no entra a la utilidad.
- En la laptop, Usuarios → Acceso desde el celular muestra la dirección del Wi-Fi primero y las demás redes de la laptop (adaptadores virtuales) aparte.
- El bloqueo desde otra IP (redirecciones, 403, PIN rechazado, cookie de la caja) lo cubren los tests con un cliente que simula el celular. En el navegador de la laptop no se puede simular otra IP.

## Cómo probarlo a mano

1. En la laptop, arranca escuchando en la red:
   ```powershell
   .\scripts\dev.ps1 -Red
   ```
   Windows puede preguntar si permites el acceso en redes privadas: acepta solo **privadas**.
2. Entra como dueño → **Usuarios** → *Acceso desde el celular* → escribe una contraseña dos veces → **Dar acceso**. Anota la dirección que aparece (por ejemplo `http://192.168.1.20:8000/m`).
3. En el celular, conectado al **mismo Wi-Fi**, abre esa dirección. Entra con tu nombre de usuario y la contraseña.
4. Revisa Hoy, Ventas (abre un ticket), Inventario (busca un producto) y Reportes.
5. Prueba que es de solo lectura: en el celular abre `http://<ip>:8000/caja`. Debe regresarte a `/m`.
6. Prueba que el PIN no sirve: en `http://<ip>:8000/entrar` también te regresa a `/m`.
7. En el menú del navegador del celular, «Agregar a pantalla de inicio».
8. En la laptop, **Quitar acceso**. En el celular, al salir y volver a entrar, ya no debe dejarte.

## Pendiente / fuera de esta fase

- **HTTPS** con certificado local, para que la PWA sea instalable completa y la conexión vaya cifrada (fase 13).
- **firewalld** y servicio de producción escuchando en la red local (fase 13). El servicio de desarrollo de systemd sigue en 127.0.0.1.
- Acceso móvil para cajeros: no se incluyó porque las pantallas son del dueño. Se puede agregar una vista reducida si se necesita.

> **Actualización (fase 13):** ya hay HTTPS opcional (`deploy/tls/`), firewalld solo para la red local (`deploy/firewalld/`) y el servicio de producción (`deploy/instalar.sh`). Ver [fase-13-endurecimiento.md](fase-13-endurecimiento.md).

> **Actualización (2026-12-15): menú ☰ y revisión en tamaño de celular.**
> - **Menú ☰** en la caja y en el celular. Las opciones de la caja salen de una sola lista (`src/pos/menu.py`), agrupadas en Vender, Productos, Cuentas y Sistema, y filtradas por rol. En pantallas anchas quedan fijas las seis de uso diario. El menú **no** es lo que protege las páginas: cada ruta sigue revisando el rol.
> - Es un `<details>`: abre sin JavaScript. Se cierra con Escape, al tocar fuera o al regresar. En la caja, Escape con el menú abierto no borra lo escrito y el cursor sigue en el campo del lector.
> - En el celular se conserva la barra de abajo; «Salir» pasó al menú.
> - Corregido a 375 y 320 px: periodos de Reportes que quedaban cortados, botón «Ver», flechas de día más grandes e ícono del calendario en modo oscuro.
> - **Si el celular no abre:** (1) el POS debe arrancar con `-Red` o `--host 0.0.0.0`; (2) la dirección cambia si el módem le da otra IP a la laptop: se consulta en Usuarios; (3) el firewall de Windows debe permitir Python en el tipo de red (pública o privada) que tenga el Wi-Fi; (4) si todo eso está bien, revisar que el módem no tenga «aislamiento de clientes» y que el celular no esté en la red de invitados ni con VPN.
