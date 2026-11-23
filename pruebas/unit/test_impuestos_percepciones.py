"""Pruebas unitarias para cuadratura tributaria, prorrateo por artículo y hoja de impuestos."""
from datetime import date
import json
from pathlib import Path
import tempfile

import openpyxl
from PIL import Image

from fudo.catalogo import CatalogoFudo
from fudo.esquema import Articulo, DesgloseImpuestos, ExtraccionComprobante, TipoDocumento
from fudo.excel import COLUMNAS_FUDO_OFICIALES, GestorExcel
from fudo.extractores import ResultadoIA
from fudo.memoria import Memoria
from fudo.precios import exportar_historico_precios_excel
from fudo.router import RouterTickets
from fudo.validaciones import analizar_saldo_anterior, evaluar_y_prorratear_impuestos


def _crear_imagen_prueba(ruta: Path, color=(245, 245, 245)):
    img = Image.new("RGB", (200, 300), color=color)
    img.save(ruta, format="JPEG")


class _MotorIAMockUnico:
    def __init__(self, ext: ExtraccionComprobante):
        self.ext = ext
        self.disponible = True

    def extraer(self, datos: bytes, mime: str, prompt: str) -> ResultadoIA:
        return ResultadoIA(extraccion=self.ext.model_copy(deep=True), motor="GEMINI:mock")


def _articulos_coca_cola():
    return [
        Articulo(descripcion="COCA COLA 1000*08 VR", cantidad="4 un", cantidad_numerica=4.0, unidad_medida="un", precio_unitario=15000.06, importe=60000.25),
        Articulo(descripcion="COCA COLA ZERO 1000*08 VR", cantidad="2 un", cantidad_numerica=2.0, unidad_medida="un", precio_unitario=15000.06, importe=30000.12),
        Articulo(descripcion="SPRITE FX LS 1000*08 VR", cantidad="2 un", cantidad_numerica=2.0, unidad_medida="un", precio_unitario=14999.95, importe=29999.90),
        Articulo(descripcion="COCA COLA 1500*8 VR", cantidad="4 un", cantidad_numerica=4.0, unidad_medida="un", precio_unitario=22000.06, importe=88000.24),
        Articulo(descripcion="PEDIDO AC DIGITAL", cantidad="3 un", cantidad_numerica=3.0, unidad_medida="un", precio_unitario=0.0, importe=0.0),
    ]


def _impuestos_coca_cola():
    return DesgloseImpuestos(
        subtotal_neto=161212.58,
        iva_total=33854.64,
        impuestos_internos=12933.29,
        percepcion_iva=4836.38,
        percepcion_iibb=6269.18,
        percepcion_municipal=693.21,
        otros_impuestos=0.0,
        descuentos=0.0,
        importes_articulos_incluyen_iva=True,
    )


def test_coca_cola_factura_a_real_prorrateo_exacto():
    articulos = _articulos_coca_cola()
    impuestos = _impuestos_coca_cola()
    total = 219799.28

    res = evaluar_y_prorratear_impuestos(articulos, total, impuestos)

    assert res.cuadra is True
    assert res.alerta is None
    assert res.modo == "subtotal_mas_percepciones"
    assert res.percepciones_total == 11798.77
    assert res.impuestos_totales == 58586.70
    assert res.extra_fuera_de_items == 11798.77

    suma_final = round(sum(a.importe for a in res.articulos_con_impuestos), 2)
    suma_imp = round(sum(a.impuestos for a in res.articulos_con_impuestos), 2)
    assert suma_final == 219799.28
    assert suma_imp == 58586.70

    # El ítem promocional $0.00 no recibe impuestos ni importe
    promo = res.articulos_con_impuestos[-1]
    assert promo.importe == 0.0
    assert promo.impuestos == 0.0

    # Cada ítem positivo tiene precio_unitario recalculado con impuestos incluidos
    primero = res.articulos_con_impuestos[0]
    assert primero.importe > 60000.25
    assert primero.impuestos > 0
    assert primero.precio_unitario == round(primero.importe / primero.cantidad_numerica, 2)


def test_factura_a_neta_con_iva_iibb_y_descuento():
    articulos = [
        Articulo(descripcion="Fernet 750ml", cantidad="10 un", cantidad_numerica=10.0, precio_unitario=6000.0, importe=60000.0),
        Articulo(descripcion="Campari 750ml", cantidad="10 un", cantidad_numerica=10.0, precio_unitario=4000.0, importe=40000.0),
    ]
    imp = DesgloseImpuestos(
        subtotal_neto=100000.0,
        iva_total=21000.0,
        percepcion_iibb=3500.0,
        descuentos=2000.0,
        importes_articulos_incluyen_iva=False,
    )
    total = 122500.0

    res = evaluar_y_prorratear_impuestos(articulos, total, imp)

    assert res.cuadra is True
    assert res.alerta is None
    assert res.modo == "neto_mas_impuestos"
    assert round(sum(a.importe for a in res.articulos_con_impuestos), 2) == 122500.0
    assert round(sum(a.impuestos for a in res.articulos_con_impuestos), 2) == 24500.0
    assert res.articulos_con_impuestos[0].precio_unitario == round(res.articulos_con_impuestos[0].importe / 10.0, 2)


def test_discrepancia_real_con_impuestos_dispara_alerta():
    articulos = [
        Articulo(descripcion="Producto A", importe=60000.0),
        Articulo(descripcion="Producto B", importe=40000.0),
    ]
    imp = DesgloseImpuestos(iva_total=21000.0, percepcion_iibb=3000.0)
    res = evaluar_y_prorratear_impuestos(articulos, 180000.0, imp)

    assert res.cuadra is False
    assert res.modo == "no_cuadra"
    assert res.alerta is not None and "no coincide" in res.alerta


def test_factura_a_impuestos_mas_saldo_anterior():
    ext = ExtraccionComprobante(
        tipo_documento=TipoDocumento.factura_electronica,
        tiene_nombre_emisor=True,
        cuit_emisor="30518408689",
        razon_social="Salta Refrescos S.A.",
        fecha_emision=date.today().isoformat(),
        tipo_comprobante="Factura A",
        numero_comprobante="05503-00174271",
        monto_total=319799.28,  # Compra actual 219799.28 + saldo anterior 100000.00
        es_cuenta_corriente=True,
        saldo_anterior=100000.00,
        articulos=_articulos_coca_cola(),
        impuestos=_impuestos_coca_cola(),
    )
    info_saldo = analizar_saldo_anterior(ext, tiene_qr=False)
    assert info_saldo.fue_ajustado is True
    assert info_saldo.monto_compra_sugerido == 219799.28
    assert info_saldo.monto_con_saldo == 319799.28

    res_imp = evaluar_y_prorratear_impuestos(info_saldo.articulos_limpios, info_saldo.monto_compra_sugerido, ext.impuestos)
    assert res_imp.cuadra is True
    assert round(sum(a.importe for a in res_imp.articulos_con_impuestos), 2) == 219799.28


def test_router_memoria_y_excel_hoja_impuestos():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        mem = Memoria(tmp / "test_imp.db")
        cat = CatalogoFudo()

        img = tmp / "coca.jpg"
        _crear_imagen_prueba(img)

        ext = ExtraccionComprobante(
            tipo_documento=TipoDocumento.factura_electronica,
            tiene_nombre_emisor=True,
            cuit_emisor="30518408689",  # 30-51840868-9 (Salta Refrescos válida? Verificamos o usamos CUIT válido)
            razon_social="Salta Refrescos S.A.",
            proveedor_fudo_match="Coca Cola" if "Coca Cola" in cat.proveedores else None,
            fecha_emision=date.today().isoformat(),
            tipo_comprobante="Factura A",
            numero_comprobante="05503-00174271",
            monto_total=219799.28,
            categoria_fudo_sugerida="Bebidas",
            medio_pago_impreso="Contado",
            articulos=_articulos_coca_cola(),
            impuestos=_impuestos_coca_cola(),
        )
        # Usar un CUIT con dígito verificador mod-11 válido para no disparar alerta de CUIT inválido
        ext.cuit_emisor = "30709497401"

        router = RouterTickets(catalogo=cat, memoria=mem, motor_ia=_MotorIAMockUnico(ext))
        res = router.procesar(img, lote_id="lote_imp_1")

        assert res.estado == "OK"
        assert res.motivos == []
        assert res.impuestos_total == 58586.70
        assert res.fila_impuestos is not None
        assert res.fila_impuestos["percepcion_iibb"] == 6269.18
        assert res.fila_impuestos["percepcion_municipal"] == 693.21

        # Artículos en SQLite deben tener impuestos > 0 y total prorrateado igual a 219799.28
        arts_db = mem.consultar_todos_los_articulos()
        assert len(arts_db) == 5
        assert round(sum(a.importe_total or 0.0 for a in arts_db), 2) == 219799.28
        assert round(sum(a.impuestos or 0.0 for a in arts_db), 2) == 58586.70

        # Comprobante en SQLite guarda impuestos_total y detalle JSON
        comp_db = mem.obtener_comprobante(res.hash_sha256)
        assert comp_db is not None
        assert comp_db["impuestos_total"] == 58586.70
        det = json.loads(comp_db["impuestos_detalle"])
        assert det["percepcion_iibb"] == 6269.18
        assert det["percepcion_municipal"] == 693.21

        # Excel del lote: hoja Gastos mantiene 11 columnas exactas + crea hoja Impuestos
        salida_lote = tmp / "lote.xlsx"
        gestor = GestorExcel(template_path=None, catalogo=cat)
        wb = gestor.crear_workbook(salida_lote)
        gestor.escribir_lote(wb, [res.fila_gastos], [], filas_impuestos=[res.fila_impuestos])
        wb.save(salida_lote)
        wb.close()

        wb_check = openpyxl.load_workbook(salida_lote, data_only=True)
        assert "Gastos" in wb_check.sheetnames
        assert "Impuestos" in wb_check.sheetnames
        assert wb_check["Gastos"].max_column == len(COLUMNAS_FUDO_OFICIALES) == 11
        ws_imp = wb_check["Impuestos"]
        assert ws_imp.cell(2, 13).value == 58586.70
        assert ws_imp.cell(3, 1).value == "TOTALES"
        assert ws_imp.cell(3, 14).value == 219799.28
        wb_check.close()

        # Exportador de Histórico de Precios incluye columna Impuestos en Detalle Histórico
        salida_prec = tmp / "precios.xlsx"
        exportar_historico_precios_excel(arts_db, mem.consultar_resumen_productos(), salida_prec)
        wb_prec = openpyxl.load_workbook(salida_prec, data_only=True)
        ws_det = wb_prec["Detalle Histórico"]
        headers_det = [ws_det.cell(1, c).value for c in range(1, ws_det.max_column + 1)]
        assert "Impuestos" in headers_det
        assert "Precio Unitario (c/Imp.)" in headers_det
        wb_prec.close()
