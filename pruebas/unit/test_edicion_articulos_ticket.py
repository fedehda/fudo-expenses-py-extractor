"""Pruebas unitarias para edición de artículos por ticket en precios, memoria, router y UI."""
from pathlib import Path
import tempfile
import tkinter as tk
from datetime import date

from PIL import Image
import pytest

from fudo.catalogo import CatalogoFudo
from fudo.esquema import Articulo, ExtraccionComprobante, Huella, TipoDocumento
from fudo.extractores import ResultadoIA
from fudo.memoria import Memoria
from fudo.precios import (
    ItemHistorico,
    extraer_articulos_de_comentario,
    formatear_comentario_desde_articulos,
    normalizar_dict_articulo,
    separar_prefijo_comentario,
)
from fudo.router import RouterTickets


class _MotorIAMock:
    def __init__(self, extracciones):
        self._extracciones = list(extracciones)
        self._idx = 0
        self.disponible = True

    def extraer(self, datos: bytes, mime: str, prompt: str) -> ResultadoIA:
        ext = self._extracciones[min(self._idx, len(self._extracciones) - 1)]
        self._idx += 1
        return ResultadoIA(extraccion=ext, motor="GEMINI:mock")


def _crear_imagen_prueba(ruta: Path, color=(230, 230, 230)):
    img = Image.new("RGB", (60, 60), color=color)
    img.save(ruta, format="JPEG")


def test_formatear_y_separar_comentario_roundtrip():
    pref, resto = separar_prefijo_comentario(
        "[Huella 95%] [FALLBACK OPENAI] 10 kg Harina 000 ($15,000.00), 2 lts Aceite ($4,500.00)"
    )
    assert pref == "[Huella 95%] [FALLBACK OPENAI] "
    assert resto == "10 kg Harina 000 ($15,000.00), 2 lts Aceite ($4,500.00)"

    arts = [
        Articulo(
            descripcion="Harina 000",
            cantidad="10",
            cantidad_numerica=10.0,
            unidad_medida="kg",
            precio_unitario=1500.0,
            importe=15000.0,
            impuestos=0.0,
        ),
        {
            "descripcion": "Aceite",
            "cantidad": "2 lts",
            "cantidad_numerica": 2.0,
            "unidad_medida": "lts",
            "precio_unitario": 2250.0,
            "importe": 4500.0,
            "impuestos": 200.0,
        },
        ItemHistorico(
            id=1,
            comprobante_hash="h1",
            fecha="15-12-2026",
            proveedor_id=1,
            proveedor_nombre="Prov",
            producto_original="Sal fina",
            producto_normalizado="sal fina",
            cantidad_texto="1",
            cantidad_numerica=1.0,
            unidad_medida="un",
            precio_unitario=800.0,
            importe_total=800.0,
            tipo_comprobante="Factura B",
            numero_comprobante="0001-00000001",
            archivo="a.jpg",
            impuestos=50.0,
        ),
    ]

    comentario = formatear_comentario_desde_articulos(arts, prefijo=pref)
    assert comentario == (
        "[Huella 95%] [FALLBACK OPENAI] 10 kg Harina 000 ($15,000.00), "
        "2 lts Aceite ($4,500.00), 1 un Sal fina ($800.00)"
    )

    parseados = extraer_articulos_de_comentario(comentario)
    assert len(parseados) == 3
    assert parseados[0]["descripcion"] == "Harina 000"
    assert parseados[0]["cantidad_numerica"] == 10.0
    assert parseados[0]["unidad_medida"] == "kg"
    assert parseados[0]["importe"] == 15000.0
    assert parseados[2]["descripcion"] == "Sal fina"
    assert parseados[2]["importe"] == 800.0

    norm_hi = normalizar_dict_articulo(arts[2])
    assert norm_hi["impuestos"] == 50.0
    assert norm_hi["importe"] == 800.0


def test_memoria_listar_y_reemplazar_articulos_comprobante():
    with tempfile.TemporaryDirectory() as tmpdir:
        mem = Memoria(Path(tmpdir) / "mem.db")
        pid = mem.guardar_proveedor(
            cuit=None,
            razon_social="Mayorista Norte",
            proveedor_fudo="Mayorista Norte",
            categoria="Mercadería",
            caja="Principal",
            medio_pago="Efectivo",
            confirmado=True,
        )
        mem.registrar_comprobante(
            h="h_comp_1",
            cuit=None,
            tipo="Factura A",
            numero_norm="0001-00000123",
            fecha="14-12-2026",
            monto=25000.0,
            archivo="ticket_norte.jpg",
            lote="lote_test",
            proveedor_id=pid,
            proveedor_nombre="Mayorista Norte",
            categoria="Mercadería",
            medio_pago="Efectivo",
            caja="Principal",
            comentario="10 kg Harina ($15,000.00), 5 un Levadura ($10,000.00)",
        )
        mem.guardar_articulos(
            comprobante_hash="h_comp_1",
            fecha="14-12-2026",
            proveedor_id=pid,
            proveedor_nombre="Mayorista Norte",
            articulos=[
                Articulo(
                    descripcion="Harina 000",
                    cantidad="10",
                    cantidad_numerica=10.0,
                    unidad_medida="kg",
                    precio_unitario=1500.0,
                    importe=15000.0,
                    impuestos=1200.0,
                ),
                Articulo(
                    descripcion="Levadura",
                    cantidad="5",
                    cantidad_numerica=5.0,
                    unidad_medida="un",
                    precio_unitario=2000.0,
                    importe=10000.0,
                    impuestos=0.0,
                ),
            ],
            tipo_comprobante="Factura A",
            numero_comprobante="0001-00000123",
            archivo="ticket_norte.jpg",
        )

        # Listado por hash exacto
        lista = mem.listar_articulos_comprobante("h_comp_1")
        assert len(lista) == 2
        assert lista[0]["descripcion"] == "Harina 000"
        assert lista[0]["impuestos"] == 1200.0
        assert lista[1]["descripcion"] == "Levadura"

        # Fallback por archivo cuando el hash difiere
        lista_fb = mem.listar_articulos_comprobante(
            "otro_hash_inexistente",
            archivo="ticket_norte.jpg",
            numero_comprobante="0001-00000123",
        )
        assert len(lista_fb) == 2

        # Reemplazar editando el 1°, eliminando el 2° y agregando uno nuevo
        guardados = mem.reemplazar_articulos_de_comprobante(
            "h_comp_1",
            fecha="15-12-2026",
            proveedor_id=pid,
            proveedor_nombre="Mayorista Norte",
            articulos=[
                {
                    "descripcion": "Harina 0000",
                    "cantidad": "10",
                    "cantidad_numerica": 10.0,
                    "unidad_medida": "kg",
                    "precio_unitario": 1800.0,
                    "importe": 18000.0,
                    "impuestos": 1500.0,
                },
                {
                    "descripcion": "Azúcar",
                    "cantidad": "4",
                    "cantidad_numerica": 4.0,
                    "unidad_medida": "kg",
                    "precio_unitario": 1100.0,
                    "importe": 4400.0,
                    "impuestos": 0.0,
                },
            ],
            tipo_comprobante="Factura A",
            numero_comprobante="0001-00000123",
            archivo="ticket_norte.jpg",
        )
        assert guardados == 2
        despues = mem.listar_articulos_comprobante("h_comp_1")
        assert [a["descripcion"] for a in despues] == ["Harina 0000", "Azúcar"]
        assert despues[0]["precio_unitario"] == 1800.0
        assert despues[0]["impuestos"] == 1500.0

        # actualizar_comprobante también sincroniza numero_comprobante en articulos_historico
        assert mem.actualizar_comprobante(
            "h_comp_1",
            fecha="16-12-2026",
            numero_norm="0002-00000999",
            proveedor_nombre="Mayorista Norte Renovado",
            proveedor_id=pid,
        )
        items_bd = mem.consultar_todos_los_articulos(filtro_texto="Azúcar")
        assert len(items_bd) == 1
        assert items_bd[0].numero_comprobante == "0002-00000999"
        assert items_bd[0].fecha == "16-12-2026"
        assert items_bd[0].proveedor_nombre == "Mayorista Norte Renovado"

        # Vaciar artículos ([]): debe borrar las filas previas sin dejar huérfanas
        guardados_vacio = mem.reemplazar_articulos_de_comprobante(
            "h_comp_1",
            fecha="16-12-2026",
            proveedor_id=pid,
            proveedor_nombre="Mayorista Norte Renovado",
            articulos=[],
            numero_comprobante="0002-00000999",
            archivo="ticket_norte.jpg",
        )
        assert guardados_vacio == 0
        assert mem.listar_articulos_comprobante("h_comp_1") == []


def test_router_aplicar_correccion_articulos_estructurados():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        mem = Memoria(tmp / "router_arts.db")
        cat = CatalogoFudo()
        img = tmp / "factura.jpg"
        _crear_imagen_prueba(img)

        hoy = date.today().isoformat()
        ext = ExtraccionComprobante(
            tipo_documento=TipoDocumento.ticket_no_fiscal,
            tiene_nombre_emisor=False,
            fecha_emision=hoy,
            tipo_comprobante="Ticket",
            numero_comprobante="0001-00000050",
            monto_total=200.0,  # Escala mal leída (debería ser 20000)
            articulos=[
                Articulo(
                    descripcion="Muzzarella",
                    cantidad="2",
                    cantidad_numerica=2.0,
                    unidad_medida="kg",
                    precio_unitario=100.0,
                    importe=200.0,
                )
            ],
            huella=Huella(telefonos=["3874000111"]),
        )
        router = RouterTickets(catalogo=cat, memoria=mem, motor_ia=_MotorIAMock([ext]))
        res = router.procesar(img, lote_id="lote_arts", deferir_si_revisar=True)
        assert res.estado == "REVISAR"

        # Confirmar con artículos estructurados corregidos (×100 + impuestos + item nuevo)
        router.aplicar_correccion_y_persistir(
            res,
            correcciones={
                "proveedor": "Lácteos Salta",
                "categoria": "Insumos",
                "medio_pago": "Efectivo",
                "caja": "Principal",
                "monto": 25000.0,
                "fecha": res.fila_gastos["fecha"],
                "tipo_comprobante": "Factura B",
                "numero_comprobante": "0001-00000050",
                "comentario": "2 kg Muzzarella ($20,000.00), 1 lt Crema ($5,000.00)",
                "articulos": [
                    {
                        "descripcion": "Muzzarella",
                        "cantidad": "2",
                        "cantidad_numerica": 2.0,
                        "unidad_medida": "kg",
                        "precio_unitario": 10000.0,
                        "importe": 20000.0,
                        "impuestos": 2100.0,
                    },
                    {
                        "descripcion": "Crema de leche",
                        "cantidad": "1",
                        "cantidad_numerica": 1.0,
                        "unidad_medida": "lts",
                        "precio_unitario": 5000.0,
                        "importe": 5000.0,
                        "impuestos": 500.0,
                    },
                ],
            },
            lote_id="lote_arts",
            recordar_en_memoria=True,
        )

        arts_db = mem.listar_articulos_comprobante(res.hash_sha256)
        assert len(arts_db) == 2
        assert arts_db[0]["descripcion"] == "Muzzarella"
        assert arts_db[0]["precio_unitario"] == 10000.0
        assert arts_db[0]["impuestos"] == 2100.0
        assert arts_db[1]["descripcion"] == "Crema de leche"
        assert arts_db[1]["unidad_medida"] == "lts"
        assert len(res.extraccion.articulos) == 2

        # También soportar vaciar artículos explícitamente
        router.aplicar_correccion_y_persistir(
            res,
            correcciones={
                "proveedor": "Lácteos Salta",
                "monto": 25000.0,
                "fecha": res.fila_gastos["fecha"],
                "comentario": "Compra sin detalle",
                "articulos": [],
            },
            lote_id="lote_arts",
            recordar_en_memoria=False,
        )
        assert mem.listar_articulos_comprobante(res.hash_sha256) == []
        assert res.extraccion.articulos == []


def test_ui_edicion_articulos_headless_tk():
    try:
        root = tk.Tk()
        root.withdraw()
    except tk.TclError as exc:
        pytest.skip(f"Tkinter no disponible en entorno headless: {exc}")

    try:
        from fudo.editor_articulos import EditorArticulosTicket
        from fudo.tab_historial import DialogoEditarComprobante
        from fudo.visor_comprobante import VisorComprobanteFrame

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            mem = Memoria(tmp / "ui_test.db")
            cat = CatalogoFudo()

            visor = VisorComprobanteFrame(root, ruta_archivo=tmp / "inexistente.jpg")
            assert visor.canvas_img is None

            monto_ref = [20000.0]
            editor = EditorArticulosTicket(
                root,
                articulos=[
                    {
                        "descripcion": "Tomate",
                        "cantidad": "2",
                        "cantidad_numerica": 2.0,
                        "unidad_medida": "kg",
                        "precio_unitario": 100.0,
                        "importe": 200.0,
                        "impuestos": 20.0,
                    }
                ],
                get_monto_ticket=lambda: monto_ref[0],
            )
            assert editor.aplicar_escala_indice(0, 100) is True
            n, suma, suma_trib = editor.calcular_totales()
            assert (n, suma, suma_trib) == (1, 20000.0, 2000.0)
            assert editor.obtener_articulos()[0]["precio_unitario"] == 10000.0

            # Probar DialogoEditarComprobante completo sobre DB temporal
            pid = mem.guardar_proveedor(
                cuit=None,
                razon_social="Verdulería Test",
                proveedor_fudo="Verdulería Test",
                categoria="Insumos",
                caja="Principal",
                medio_pago="Efectivo",
                confirmado=True,
            )
            mem.registrar_comprobante(
                h="h_ui_1",
                cuit=None,
                tipo="Factura B",
                numero_norm="0001-00000007",
                fecha="14-12-2026",
                monto=5000.0,
                archivo="ticket_ui.jpg",
                lote="lote_ui",
                proveedor_id=pid,
                proveedor_nombre="Verdulería Test",
                categoria="Insumos",
                medio_pago="Efectivo",
                caja="Principal",
                comentario="2 kg Papa ($5,000.00)",
            )
            mem.guardar_articulos(
                comprobante_hash="h_ui_1",
                fecha="14-12-2026",
                proveedor_id=pid,
                proveedor_nombre="Verdulería Test",
                articulos=[
                    Articulo(
                        descripcion="Papa negra",
                        cantidad="2",
                        cantidad_numerica=2.0,
                        unidad_medida="kg",
                        precio_unitario=2500.0,
                        importe=5000.0,
                    )
                ],
                tipo_comprobante="Factura B",
                numero_comprobante="0001-00000007",
                archivo="ticket_ui.jpg",
            )

            comp_row = mem.listar_comprobantes(limite=10)[0]
            dlg = DialogoEditarComprobante(root, comp_row, memoria=mem, catalogo=cat, ruta_archivo=None)
            dlg.v_nro.set("0001-00000777")
            dlg.v_monto.set("7.500,00")
            dlg.editor_articulos.cargar_articulos(
                [
                    {
                        "descripcion": "Papa cepillada",
                        "cantidad": "3",
                        "cantidad_numerica": 3.0,
                        "unidad_medida": "kg",
                        "precio_unitario": 2500.0,
                        "importe": 7500.0,
                        "impuestos": 0.0,
                    }
                ],
                notificar=True,
            )
            dlg._guardar()

            assert dlg.guardado is True
            comp_upd = mem.obtener_comprobante("h_ui_1")
            assert comp_upd["monto"] == 7500.0
            assert comp_upd["numero_norm"] == "0001-00000777"
            assert "Papa cepillada" in comp_upd["comentario"]
            arts_upd = mem.listar_articulos_comprobante("h_ui_1")
            assert len(arts_upd) == 1
            assert arts_upd[0]["descripcion"] == "Papa cepillada"
            assert arts_upd[0]["precio_unitario"] == 2500.0
            assert mem.consultar_todos_los_articulos(filtro_texto="Papa cepillada")[0].numero_comprobante == "0001-00000777"

            # Probar DialogoRevisionComprobante (incluye VisorComprobanteFrame + EditorArticulosTicket)
            from fudo.popup_revision import DialogoRevisionComprobante

            img_rev = tmp / "rev_ticket.jpg"
            _crear_imagen_prueba(img_rev)
            ext_rev = ExtraccionComprobante(
                tipo_documento=TipoDocumento.ticket_no_fiscal,
                tiene_nombre_emisor=False,
                fecha_emision=date.today().isoformat(),
                tipo_comprobante="Ticket",
                numero_comprobante="0001-00000900",
                monto_total=200.0,
                articulos=[
                    Articulo(
                        descripcion="Muzzarella",
                        cantidad="2",
                        cantidad_numerica=2.0,
                        unidad_medida="kg",
                        precio_unitario=100.0,
                        importe=200.0,
                    )
                ],
                huella=Huella(telefonos=["3874999888"]),
            )
            router_rev = RouterTickets(catalogo=cat, memoria=mem, motor_ia=_MotorIAMock([ext_rev]))
            res_rev = router_rev.procesar(img_rev, lote_id="lote_ui", deferir_si_revisar=True)

            dlg_rev = DialogoRevisionComprobante(
                root,
                res_rev,
                ruta_archivo=img_rev,
                indice=1,
                total_lote=1,
                catalogo=cat,
                memoria=mem,
            )
            dlg_rev.var_proveedor.set("Lácteos UI")
            dlg_rev.var_monto.set("20000.00")
            dlg_rev.editor_articulos.aplicar_escala_indice(0, 100)
            dlg_rev._on_confirmar()

            assert dlg_rev.decision.accion == "confirmar"
            arts_corr = dlg_rev.decision.correcciones.get("articulos")
            assert isinstance(arts_corr, list) and len(arts_corr) == 1
            assert arts_corr[0]["importe"] == 20000.0
            assert "20,000.00" in dlg_rev.decision.correcciones["comentario"]
    finally:
        try:
            root.destroy()
        except tk.TclError:
            pass
