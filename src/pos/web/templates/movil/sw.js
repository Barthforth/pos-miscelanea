// Service worker de la sección móvil (versión {{ version }}).
// No guarda datos de ventas ni de inventario: siempre se piden a la caja.
// Solo guarda la página «sin conexión» y los íconos, para mostrar algo útil si el
// celular no llega a la laptop.
const CACHE = "pos-movil-{{ version }}";
const BASICOS = ["/m/sin-conexion", "/static/icono-192.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(BASICOS)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys()
      .then((claves) => Promise.all(claves.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  if (e.request.mode !== "navigate") return;
  e.respondWith(fetch(e.request).catch(() => caches.match("/m/sin-conexion")));
});
