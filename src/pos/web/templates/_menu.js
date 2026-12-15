    // Menú ☰: se cierra con Escape, al tocar fuera o al regresar con «atrás».
    (function () {
      const menu = document.querySelector("details.menu");
      if (!menu) return;
      const boton = menu.querySelector("summary");
      document.addEventListener("click", (e) => {
        if (menu.open && !e.target.closest(".menu-panel, .menu > summary")) menu.open = false;
      });
      // En captura: con el menú abierto, Escape solo lo cierra (en la caja también borra el código).
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && menu.open) {
          e.stopImmediatePropagation();
          menu.open = false;
          const escanear = document.getElementById("escanear");
          (escanear || boton).focus();
        }
      }, true);
      window.addEventListener("pageshow", () => { menu.open = false; });
    })();
