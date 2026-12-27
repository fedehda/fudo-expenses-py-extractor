"""Pruebas unitarias para ClienteFudoAPI, inventario/stock, persistencia SQLite y menú lateral UI."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import tempfile
import threading
import time
import tkinter as tk
from unittest.mock import patch

import pytest

from fudo.esquema import Articulo
from fudo.fudo_api import ClienteFudoAPI, actualizar_env_fudo, enmascarar_clave
from fudo.inventario import (
    armar_preview_ajustes_compra,
    calcular_conversion_compra,
    calcular_costo_propuesto,
    calcular_diferencia_conteo,
    exportar_ajustes_stock_csv,
    exportar_ajustes_stock_excel,
    sugerir_mapeos_fudo,
)
from fudo.memoria import Memoria


class _MockFudoHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        pass

    def _send(self, code: int, body: dict):
        data = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path == "/api":
            return self._send(200, {"token": "jwt_local_mock", "exp": int(time.time()) + 3600})
        return self._send(404, {"error": "not found"})

    def do_GET(self):
        auth = self.headers.get("Authorization", "")
        if auth != "Bearer jwt_local_mock":
            return self._send(401, {"error": "unauthorized"})
        if self.path.startswith("/v1alpha1/product-categories"):
            return self._send(200, {"data": [{"type": "productCategory", "id": "10", "attributes": {"name": "Bebidas"}}]})
        if self.path.startswith("/v1alpha1/products"):
            return self._send(
                200,
                {
                    "data": [
                        {
                            "type": "product",
                            "id": "p1",
                            "attributes": {
                                "name": "Coca-Cola 1.5L",
                                "stock": 6,
                                "cost": 2000,
                                "price": 4200,
                                "stockControl": True,
                            },
                            "relationships": {"productCategory": {"data": {"type": "productCategory", "id": "10"}}},
                        }
                    ]
                },
            )
        if self.path.startswith("/v1alpha1/ingredients"):
            return self._send(
                200,
                {
                    "data": [
                        {
                            "type": "ingredient",
                            "id": "i1",
                            "attributes": {
                                "name": "Harina 000",
                                "unit": "kg",
                                "stock": 10,
                                "cost": 1500,
                                "stock_control": True,
                            },
                        }
                    ]
                },
            )
        if self.path.startswith("/v1alpha1/providers"):
            return self._send(
                200,
                {
                    "data": [
                        {
                            "type": "provider",
                            "id": "pr-1",
                            "attributes": {
                                "name": "Abuelo Francisco SA",
                                "providerHouseAccountBalance": -120000,
                                "phone": "3874123456",
                            },
                        },
                        {
                            "type": "provider",
                            "id": "pr-2",
                            "attributes": {
                                "name": "Salta Refrescos",
                                "providerHouseAccountBalance": 0,
                                "taxId": "30-50000173-5",
                            },
                        },
                    ]
                },
            )
        return self._send(404, {"error": "not found"})

    def do_PATCH(self):
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(length).decode("utf-8") if length else "{}"
        ct = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        payload = json.loads(raw)
        if self.path == "/v1alpha1/ingredients/i1":
            if ct != "application/json":
                return self._send(
                    400,
                    {"errors": [{"status": 400, "source": {"pointer": "root"}, "detail": "root is missing required keys: data"}]},
                )
            data = payload.get("data")
            if not isinstance(data, dict):
                return self._send(400, {"errors": [{"detail": "missing data"}]})
            if data.get("type") != "Ingredient":
                return self._send(
                    400,
                    {"errors": [{"status": 400, "source": {"pointer": "/data/type"}, "detail": "property '/data/type' is not one of: [\"Ingredient\"]"}]},
                )
            return self._send(200, {"data": data})
        if self.path == "/v1alpha1/products/p_vnd_only":
            if ct != "application/vnd.api+json":
                return self._send(415, {"errors": [{"status": 415, "detail": "Unsupported Media Type"}]})
            data = payload.get("data") or {}
            if data.get("type") != "Product":
                return self._send(
                    400,
                    {"errors": [{"status": 400, "source": {"pointer": "/data/type"}, "detail": "property '/data/type' is not one of: [\"Product\"]"}]},
                )
            return self._send(200, {"data": data})
        if self.path == "/v1alpha1/products/p403":
            return self._send(403, {"error": "forbidden"})
        return self._send(404, {"error": "not found"})


def test_fudo_api_jwt_get_patch_y_403_local_http():
    server = HTTPServer(("127.0.0.1", 0), _MockFudoHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        cli = ClienteFudoAPI(
            api_key="test_key_local_123",
            api_secret="test_sec_local_456",
            auth_url=f"http://127.0.0.1:{port}/api",
            api_url=f"http://127.0.0.1:{port}/v1alpha1",
            mock_mode=False,
        )
        conn = cli.probar_conexion()
        assert conn.ok is True
        assert conn.modo == "real"
        assert conn.categorias_count == 1

        items, advs = cli.listar_inventario_completo(solo_con_stock=True)
        assert advs == []
        assert len(items) == 2
        ing = next(i for i in items if i.fudo_tipo == "ingredient")
        prod = next(i for i in items if i.fudo_tipo == "product")
        assert ing.nombre == "Harina 000" and ing.unidad == "kg" and ing.control_stock is True
        assert prod.categoria == "Bebidas" and prod.precio_venta == 4200.0

        r_ok = cli.actualizar_item_stock("ingredient", "i1", stock=20.0, costo=1600.0)
        assert r_ok.ok is True and r_ok.estado == "aplicado_api"
        assert r_ok.respuesta["data"]["type"] == "Ingredient"
        assert r_ok.respuesta["data"]["attributes"] == {"stock": 20.0, "cost": 1600.0}

        r_vnd = cli.actualizar_item_stock("product", "p_vnd_only", stock=0.0)
        assert r_vnd.ok is True and r_vnd.estado == "aplicado_api"
        assert r_vnd.respuesta["data"]["type"] == "Product"

        r_403 = cli.actualizar_item_stock("product", "p403", stock=5.0)
        assert r_403.ok is False and r_403.sin_permiso_escritura is True and r_403.http_status == 403

        provs = cli.listar_proveedores()
        assert len(provs) == 2
        p_ab = next(p for p in provs if p.fudo_id == "pr-1")
        assert p_ab.nombre == "Abuelo Francisco SA"
        assert p_ab.saldo_deuda == 120000.0
        p_sr = next(p for p in provs if p.fudo_id == "pr-2")
        assert p_sr.cuit == "30500001735" and p_sr.saldo_deuda == 0.0
    finally:
        server.shutdown()
        server.server_close()


def test_fudo_api_mock_mode_y_env_updater():
    cli = ClienteFudoAPI(api_key="", api_secret="", mock_mode=True)
    assert cli.esta_configurado is True
    assert cli.probar_conexion().modo == "mock"
    items, advs = cli.listar_inventario_completo()
    assert not advs and len(items) >= 8
    res = cli.actualizar_item_stock("ingredient", "ing-1", stock=30.0, costo=1550.0)
    assert res.ok is True and res.estado == "simulado_mock"

    assert enmascarar_clave("clave_secreta_9876") == "Configurada (••••9876)"
    assert enmascarar_clave("") == "No configurada"

    with tempfile.TemporaryDirectory() as tmpdir:
        env_p = Path(tmpdir) / ".env"
        env_p.write_text("GEMINI_API_KEY=keep_me\nFUDO_MOCK_MODE=false\n", encoding="utf-8")
        actualizar_env_fudo(
            env_p,
            {
                "FUDO_MOCK_MODE": "true",
                "FUDO_API_KEY": None,
                "FUDO_API_URL": "http://127.0.0.1:3999/v1alpha1",
            },
        )
        txt = env_p.read_text(encoding="utf-8")
        assert "GEMINI_API_KEY=keep_me" in txt
        assert "FUDO_MOCK_MODE=true" in txt
        assert "FUDO_API_URL=http://127.0.0.1:3999/v1alpha1" in txt


def test_memoria_y_motor_inventario_completo():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        mem = Memoria(tmp / "inv.db")

        items_sync = [
            {
                "fudo_tipo": "product",
                "fudo_id": "p1",
                "nombre": "Coca-Cola 1.5L",
                "categoria": "Bebidas",
                "unidad": "un",
                "stock_actual": 4.0,
                "costo_actual": 2000.0,
                "precio_venta": 4200.0,
                "control_stock": True,
            },
            {
                "fudo_tipo": "ingredient",
                "fudo_id": "i1",
                "nombre": "Harina 000",
                "categoria": "Insumos",
                "unidad": "kg",
                "stock_actual": 0.0,
                "costo_actual": 1400.0,
                "precio_venta": 0.0,
                "control_stock": True,
            },
        ]
        assert mem.sincronizar_cache_inventario(items_sync) == 2
        mem.actualizar_stock_minimo("product", "p1", 10.0)
        # Re-sincronizar debe preservar stock_minimo local
        mem.sincronizar_cache_inventario(items_sync)
        cache = mem.listar_inventario_cache()
        p1 = next(c for c in cache if c["fudo_id"] == "p1")
        assert p1["stock_minimo"] == 10.0
        assert mem.contar_alertas_stock_bajo() == 2  # p1 bajo mínimo (4<=10) + i1 en 0

        # Conversión: 2 pack x 6 un = 12 un, $28800 total -> $2400 / un
        cant_f, costo_f = calcular_conversion_compra(2.0, 28800.0, 14400.0, factor_conversion=6.0)
        assert cant_f == 12.0 and costo_f == 2400.0

        assert calcular_costo_propuesto(4.0, 2000.0, 12.0, 2400.0, "ultimo_costo") == 2400.0
        assert calcular_costo_propuesto(4.0, 2000.0, 12.0, 2400.0, "promedio_ponderado") == 2300.0
        assert calcular_costo_propuesto(4.0, 2000.0, 12.0, 2400.0, "mantener") == 2000.0

        sugs = sugerir_mapeos_fudo(
            [{"producto_normalizado": "coca cola 1 5l", "nombre_mostrar": "Coca Cola 1.5L pack x6"}],
            cache,
        )
        assert len(sugs) == 1 and sugs[0].fudo_id == "p1"

        mem.guardar_mapeo_articulo(
            producto_normalizado="coca cola 1 5l",
            fudo_tipo="product",
            fudo_id="p1",
            fudo_nombre="Coca-Cola 1.5L",
            factor_conversion=6.0,
            unidad_compra="pack",
            unidad_fudo="un",
        )
        mem.guardar_articulos(
            comprobante_hash="h_coca",
            fecha="19-12-2026",
            proveedor_id=1,
            proveedor_nombre="Coca-Cola",
            articulos=[
                Articulo(
                    descripcion="Coca-Cola 1.5L",
                    cantidad="2",
                    cantidad_numerica=2.0,
                    unidad_medida="pack",
                    precio_unitario=14400.0,
                    importe=28800.0,
                )
            ],
        )
        pends = mem.listar_articulos_pendientes_stock()
        assert len(pends) == 1
        previews = armar_preview_ajustes_compra(pends, mem.listar_mapeos_articulos(), cache, metodo_costo_default="promedio_ponderado")
        assert len(previews) == 1
        assert previews[0].delta_fudo == 12.0
        assert previews[0].stock_nuevo == 16.0
        assert previews[0].costo_nuevo == 2300.0

        # Registrar movimiento aplicado -> ya no debe salir como pendiente
        mem.registrar_movimiento_stock(
            fecha_iso="2026-12-19",
            origen="compra_factura",
            articulo_id=previews[0].articulo_id,
            fudo_tipo="product",
            fudo_id="p1",
            fudo_nombre="Coca-Cola 1.5L",
            stock_anterior=4.0,
            delta_cantidad=12.0,
            stock_nuevo=16.0,
            costo_anterior=2000.0,
            costo_nuevo=2300.0,
            metodo_costo="promedio_ponderado",
            estado="simulado_mock",
        )
        assert mem.listar_articulos_pendientes_stock() == []

        dif, merma = calcular_diferencia_conteo(16.0, 14.0, 2300.0)
        assert dif == -2.0 and merma == -4600.0

        cols = [("fudo_nombre", "Ítem"), ("stock_nuevo", "Stock Nuevo")]
        xlsx = tmp / "ajustes.xlsx"
        csv_p = tmp / "ajustes.csv"
        exportar_ajustes_stock_excel(xlsx, cols, [previews[0].__dict__])
        exportar_ajustes_stock_csv(csv_p, cols, [previews[0].__dict__])
        assert xlsx.exists() and csv_p.exists()


def test_ui_sidebar_inventario_config_headless_tk():
    try:
        root = tk.Tk()
        root.withdraw()
    except tk.TclError as exc:
        pytest.skip(f"Tkinter no disponible: {exc}")

    try:
        from fudo.sidebar import SidebarMenuFrame
        from fudo.tab_config_fudo import TabConfigFudo
        from fudo.tab_inventario import TabInventarioFudo

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            mem = Memoria(tmp / "ui_inv.db")
            api = ClienteFudoAPI(api_key="", api_secret="", mock_mode=True)
            seleccionados = []

            sb = SidebarMenuFrame(
                root,
                [
                    ("Operación", [("procesar", "📥", "Procesar")]),
                    ("Inventario", [("inventario", "📦", "Stock e Inventario")]),
                ],
                on_select=lambda k: seleccionados.append(k),
                version_str="2.3.5",
            )
            sb.seleccionar("inventario", notificar=True)
            sb.set_badge("inventario", 5)
            sb.toggle_colapsar()
            assert sb.colapsado is True
            sb.toggle_colapsar()
            assert sb.colapsado is False
            assert seleccionados == ["inventario"]

            tab_cfg = TabConfigFudo(root, base_dir=tmp, fudo_api=api)
            assert tab_cfg is not None

            items, _ = api.listar_inventario_completo()
            mem.sincronizar_cache_inventario(items)
            tab_inv = TabInventarioFudo(root, memoria=mem, fudo_api=api, base_dir=tmp)
            assert tab_inv._kpi_vars["ctrl"].get() == "10"

            with patch("fudo.tab_inventario.messagebox.showinfo"):
                tab_inv.refrescar_todo()
    finally:
        try:
            root.destroy()
        except tk.TclError:
            pass


def test_sync_proveedores_y_alerta_saldo_cta_cte_en_router():
    from datetime import date
    from PIL import Image
    from fudo.catalogo import CatalogoFudo
    from fudo.esquema import ExtraccionComprobante, TipoDocumento
    from fudo.extractores import ResultadoIA
    from fudo.router import RouterTickets

    class _MotorMock:
        disponible = True

        def __init__(self, exts):
            self._exts = list(exts)
            self._idx = 0

        def extraer(self, datos, mime, prompt):
            e = self._exts[min(self._idx, len(self._exts) - 1)]
            self._idx += 1
            return ResultadoIA(extraccion=e, motor="GEMINI:mock")

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        mem = Memoria(tmp / "prov_sync.db")
        cat = CatalogoFudo()
        api = ClienteFudoAPI(mock_mode=True)

        # Hábitos locales previos deben preservarse al sincronizar nombres desde Fudo
        mem.guardar_proveedor(
            cuit=None,
            razon_social="abuelo francisco",
            proveedor_fudo="abuelo francisco",
            categoria="Panadería",
            caja="Principal",
            medio_pago="Cta. Cte.",
            confirmado=True,
        )

        provs = api.listar_proveedores()
        stats = mem.sincronizar_cache_proveedores(provs)
        assert stats["cache_guardados"] == 5
        assert stats["memoria_actualizados"] >= 1
        cat.fusionar_proveedores([p.nombre for p in provs])
        assert "Abuelo Francisco" in cat.proveedores

        mem_ab = mem.buscar_por_nombre("Abuelo Francisco")
        assert mem_ab["proveedor_fudo"] == "Abuelo Francisco"
        assert mem_ab["categoria_habitual"] == "Panadería"
        assert mem_ab["medio_pago_habitual"] == "Cta. Cte."

        hoy = date.today().isoformat()
        img1 = tmp / "cc_dif.jpg"
        img2 = tmp / "cc_ok.jpg"
        Image.new("RGB", (60, 60), color=(230, 230, 230)).save(img1, format="JPEG")
        Image.new("RGB", (60, 60), color=(210, 210, 210)).save(img2, format="JPEG")

        # 1. Ticket indica saldo anterior $150.000 pero Fudo tiene $120.000 -> alerta de discrepancia
        ext_dif = ExtraccionComprobante(
            tipo_documento=TipoDocumento.remito,
            tiene_nombre_emisor=True,
            razon_social="Abuelo Francisco",
            fecha_emision=hoy,
            tipo_comprobante="Remito",
            numero_comprobante="0001-00001001",
            monto_total=50000.0,
            es_cuenta_corriente=True,
            saldo_anterior=150000.0,
            saldo_actual=200000.0,
            articulos=[Articulo(descripcion="Pan mignon", importe=50000.0)],
        )
        # 2. Ticket indica saldo anterior $120.000 igual a Fudo -> sin alerta de discrepancia
        ext_ok = ExtraccionComprobante(
            tipo_documento=TipoDocumento.remito,
            tiene_nombre_emisor=True,
            razon_social="Abuelo Francisco",
            fecha_emision=hoy,
            tipo_comprobante="Remito",
            numero_comprobante="0001-00001002",
            monto_total=50000.0,
            es_cuenta_corriente=True,
            saldo_anterior=120000.0,
            saldo_actual=170000.0,
            articulos=[Articulo(descripcion="Pan mignon", importe=50000.0)],
        )

        router = RouterTickets(catalogo=cat, memoria=mem, motor_ia=_MotorMock([ext_dif, ext_ok]))
        r1 = router.procesar(img1, lote_id="l_cc")
        assert r1.estado == "REVISAR"
        assert any("no coincide con Fudo" in m for m in r1.motivos)

        r2 = router.procesar(img2, lote_id="l_cc")
        assert all("no coincide con Fudo" not in m for m in r2.motivos)
        assert any("coincide con Fudo" in n for n in r2.notas_automatizacion)
