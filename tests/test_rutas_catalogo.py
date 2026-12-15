FORM = {
    "nombre": "Refresco cola 600 ml",
    "codigo_barras": "7500000000001",
    "unidad_venta": "pieza",
    "precio": "18.00",
    "costo": "12.50",
    "tasa_iva": "16",
    "categoria": "Refrescos",
    "activo": "on",
}


def test_lista_vacia(cliente):
    r = cliente.get("/catalogo")
    assert r.status_code == 200
    assert "No hay productos" in r.text


def test_alta_por_formulario_y_listado(cliente):
    r = cliente.post("/catalogo/nuevo", data=FORM, follow_redirects=False)
    assert r.status_code == 303
    r = cliente.get("/catalogo")
    assert "Refresco cola 600 ml" in r.text
    assert "$18.00" in r.text
    assert "sin confirmar" in r.text


def test_formulario_sin_tasa_muestra_error(cliente):
    r = cliente.post("/catalogo/nuevo", data={**FORM, "tasa_iva": ""})
    assert r.status_code == 422
    assert "la define el contador" in r.text
    assert 'value="Refresco cola 600 ml"' in r.text  # conserva lo capturado


def test_edicion_casillas_y_bitacora(cliente):
    cliente.post("/catalogo/nuevo", data=FORM)
    pid = cliente.get("/api/productos").json()[0]["id"]
    datos = {**FORM, "precio": "19.00", "tasa_confirmada": "on"}
    datos.pop("activo")  # desmarcar
    r = cliente.post(f"/catalogo/{pid}/editar", data=datos, follow_redirects=False)
    assert r.status_code == 303
    r = cliente.get(f"/catalogo/{pid}/editar")
    assert "Últimos cambios" in r.text and "precio_centavos" in r.text
    assert cliente.get("/catalogo/plantilla.csv").status_code == 200
    # Quedó inactivo: el lector ya no lo encuentra.
    assert cliente.get("/api/productos/codigo/7500000000001").status_code == 404


def test_api_crear_buscar_por_codigo(cliente):
    cuerpo = {k: v for k, v in FORM.items() if k != "activo"}
    r = cliente.post("/api/productos", json=cuerpo)
    assert r.status_code == 201
    assert r.json()["precio_centavos"] == 1800
    r = cliente.get("/api/productos/codigo/7500000000001")
    assert r.status_code == 200 and r.json()["tasa_iva"] == "16"
    r = cliente.post("/api/productos", json=cuerpo)
    assert r.status_code == 409


def test_api_errores_en_espanol(cliente):
    r = cliente.post(
        "/api/productos",
        json={"nombre": "X", "unidad_venta": "pieza", "precio": 10.5, "tasa_iva": ""},
    )
    assert r.status_code == 422
    errores = r.json()["errores"]
    assert any(e.startswith("Precio:") for e in errores)
    assert any(e.startswith("Tasa de IVA:") for e in errores)


def test_importar_vista_previa_y_confirmar(cliente):
    csv = "nombre,unidad_venta,precio,tasa_iva\nJitomate,kg,32,0\n"
    r = cliente.post("/catalogo/importar", files={"archivo": ("c.csv", csv.encode(), "text/csv")})
    assert r.status_code == 200 and "Vista previa" in r.text
    assert cliente.get("/api/productos").json() == []
    r = cliente.post("/catalogo/importar", data={"contenido": csv, "aplicar": "1"})
    assert "Importación aplicada" in r.text
    assert cliente.get("/api/productos").json()[0]["nombre"] == "Jitomate"


def test_importar_sin_archivo(cliente):
    r = cliente.post("/catalogo/importar", data={"contenido": ""})
    assert r.status_code == 422
