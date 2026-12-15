"""Pruebas unitarias para detección de escala x100/x1000, parseo ARS, unificación y analytics sin outliers."""
import tempfile
from pathlib import Path

from fudo.escala_precios import (
    detectar_anomalias_escala_en_memoria,
    reconciliar_escala_comprobante,
)
from fudo.esquema import Articulo
from fudo.memoria import Memoria
from fudo.precios import (
    ItemHistorico,
    calcular_resumen_producto,
    extraer_articulos_de_comentario,
    inferir_precio_unitario,
)
from fudo.validaciones import parsear_monto_ar


def test_parsear_monto_ar_miles_sin_centavos():
    assert parsear_monto_ar("15.000") == 15000.0
    assert parsear_monto_ar("$ 4.500") == 4500.0
    assert parsear_monto_ar("1.250.000") == 1250000.0
    assert parsear_monto_ar("15.000,50") == 15000.5
    assert parsear_monto_ar("15,000.50") == 15000.5
    assert parsear_monto_ar("150,50") == 150.5
    assert parsear_monto_ar("150.50") == 150.5
    assert parsear_monto_ar("") is None


def test_inferir_precio_unitario_corrige_ceros_faltantes():
    # Si importe=15000 y cantidad=10, precio_unitario=15.0 es inconsistente -> corrige a 1500.0
    assert inferir_precio_unitario(15000.0, 10.0, 15.0) == 1500.0
    # Extraer comentario con punto de miles argentino
    items = extraer_articulos_de_comentario("10 kg Harina ($15.000), 2 lts Aceite ($4.500)")
    assert items[0]["importe"] == 15000.0
    assert items[0]["precio_unitario"] == 1500.0
    assert items[1]["importe"] == 4500.0


def test_reconciliar_escala_cuadratura_interna_autocorrige():
    # Caso 1: monto_total con 2 ceros menos (400.0) mientras ítems suman 40000.0 (sin QR)
    arts1 = [
        Articulo(descripcion="Harina", cantidad="10 kg", cantidad_numerica=10.0, precio_unitario=1500.0, importe=15000.0),
        Articulo(descripcion="Queso", cantidad="5 kg", cantidad_numerica=5.0, precio_unitario=5000.0, importe=25000.0),
    ]
    res1 = reconciliar_escala_comprobante(monto_total=400.0, articulos=arts1, tiene_qr=False)
    assert res1.fue_autocorregido is True
    assert res1.monto_final == 40000.0

    # Caso 2: ítems con 2 ceros menos ([150, 250]) mientras monto_total QR es 40000.0
    arts2 = [
        Articulo(descripcion="Harina", cantidad="10 kg", cantidad_numerica=10.0, precio_unitario=15.0, importe=150.0),
        Articulo(descripcion="Queso", cantidad="5 kg", cantidad_numerica=5.0, precio_unitario=50.0, importe=250.0),
    ]
    res2 = reconciliar_escala_comprobante(monto_total=40000.0, articulos=arts2, tiene_qr=True)
    assert res2.fue_autocorregido is True
    assert res2.articulos_finales[0].importe == 15000.0
    assert res2.articulos_finales[0].precio_unitario == 1500.0
    assert res2.articulos_finales[1].importe == 25000.0

    # Caso 3: solo precio_unitario de una línea perdió 2 ceros frente a cantidad * importe
    arts3 = [
        Articulo(descripcion="Aceite", cantidad="2 lts", cantidad_numerica=2.0, precio_unitario=45.0, importe=9000.0),
    ]
    res3 = reconciliar_escala_comprobante(monto_total=9000.0, articulos=arts3, tiene_qr=False)
    assert res3.fue_autocorregido is True
    assert res3.articulos_finales[0].precio_unitario == 4500.0


def test_reconciliar_escala_alertas_historicas_y_monto_bajo():
    arts = [
        Articulo(descripcion="Harina 000", cantidad="10 kg", cantidad_numerica=10.0, precio_unitario=15.0, importe=150.0),
    ]
    res = reconciliar_escala_comprobante(
        monto_total=150.0,
        articulos=arts,
        tiene_qr=False,
        medianas_productos={"harina 000": 1500.0},
        mediana_proveedor=15000.0,
        umbral_monto_bajo=500.0,
    )
    assert res.fue_autocorregido is False
    assert res.alertas
    assert any(s.objetivo == "monto_total" and s.factor == 100 and s.valor_sugerido == 15000.0 for s in res.sugerencias)
    assert any(s.objetivo == "articulo:0" and s.factor == 100 and s.valor_sugerido == 1500.0 for s in res.sugerencias)


def test_resumen_producto_aista_outliers_x100():
    items = [
        ItemHistorico(1, "h1", "01-12-2026", 1, "Prov A", "Harina", "harina", "10 kg", 10.0, "kg", 15000.0, 150000.0, "Factura A", "1-1", "f1.jpg"),
        ItemHistorico(2, "h2", "05-12-2026", 2, "Prov B", "Harina", "harina", "10 kg", 10.0, "kg", 155.0, 1550.0, "Factura B", "1-2", "f2.jpg"),  # ÷100!
        ItemHistorico(3, "h3", "10-12-2026", 1, "Prov A", "Harina", "harina", "10 kg", 10.0, "kg", 16000.0, 160000.0, "Factura A", "1-3", "f3.jpg"),
    ]
    res = calcular_resumen_producto(items)
    assert res is not None
    assert res.cantidad_anomalias == 1
    assert res.mejor_precio == 15000.0  # No debe tomar $155 como mejor precio
    assert res.ultimo_precio == 16000.0
    assert res.precio_anterior == 15000.0


def test_memoria_unificacion_auditoria_escala_y_filtro_fechas():
    with tempfile.TemporaryDirectory() as tmpdir:
        mem = Memoria(Path(tmpdir) / "escala.db")
        pid = mem.guardar_proveedor(
            cuit=None,
            razon_social="Molino Sur",
            proveedor_fudo="Molino Sur",
            categoria="Panadería",
            caja="Principal",
            medio_pago="Efectivo",
            confirmado=True,
        )

        # Guardar variantes de un mismo producto y una anomalía ÷100
        mem.registrar_comprobante(
            h="h_ok1", cuit=None, tipo="Factura B", numero_norm="1-1",
            fecha="01-12-2026", monto=30000.0, archivo="ok1.jpg", lote="l1",
            proveedor_id=pid, proveedor_nombre="Molino Sur",
        )
        mem.guardar_articulos(
            comprobante_hash="h_ok1", fecha="01-12-2026", proveedor_id=pid, proveedor_nombre="Molino Sur",
            articulos=[{"descripcion": "Tomate perita", "cantidad_numerica": 10.0, "precio_unitario": 3000.0, "importe": 30000.0}],
        )

        mem.registrar_comprobante(
            h="h_ok2", cuit=None, tipo="Factura B", numero_norm="1-2",
            fecha="10-12-2026", monto=32000.0, archivo="ok2.jpg", lote="l1",
            proveedor_id=pid, proveedor_nombre="Molino Sur",
        )
        mem.guardar_articulos(
            comprobante_hash="h_ok2", fecha="10-12-2026", proveedor_id=pid, proveedor_nombre="Molino Sur",
            articulos=[{"descripcion": "Tomates peritas x cajon", "cantidad_numerica": 10.0, "precio_unitario": 3200.0, "importe": 32000.0}],
        )

        mem.registrar_comprobante(
            h="h_bad", cuit=None, tipo="Factura B", numero_norm="1-3",
            fecha="12-12-2026", monto=310.0, archivo="bad.jpg", lote="l1",
            proveedor_id=pid, proveedor_nombre="Molino Sur",
        )
        mem.guardar_articulos(
            comprobante_hash="h_bad", fecha="12-12-2026", proveedor_id=pid, proveedor_nombre="Molino Sur",
            articulos=[{"descripcion": "Tomate perita", "cantidad_numerica": 10.0, "precio_unitario": 31.0, "importe": 310.0}],
        )

        # 1. Unificar "tomates peritas" -> "Tomate perita"
        mem.unificar_productos(["tomate perita", "tomates peritas"], "Tomate perita")
        resumenes = mem.consultar_resumen_productos()
        assert len(resumenes) == 1
        assert resumenes[0].total_compras == 3
        assert resumenes[0].cantidad_anomalias == 1

        # 2. Auditoría masiva debe detectar artículo ÷100 y comprobante ÷100
        anomalias = detectar_anomalias_escala_en_memoria(mem, umbral_monto_bajo=500.0)
        assert any(a.tipo == "articulo" and a.factor_sugerido == 100 and a.valor_sugerido == 3100.0 for a in anomalias)
        assert any(a.tipo == "comprobante" and a.factor_sugerido == 100 and a.valor_sugerido == 31000.0 for a in anomalias)

        # 3. Escalar comprobante y artículos corrige todo
        mem.escalar_comprobante("h_bad", 100.0, escalar_articulos=True)
        assert mem.obtener_comprobante("h_bad")["monto"] == 31000.0
        res_post = mem.consultar_resumen_productos()
        assert res_post[0].cantidad_anomalias == 0
        assert res_post[0].ultimo_precio == 3100.0

        # 4. Filtro por rango de fechas
        res_rango = mem.consultar_resumen_productos(desde_iso="2026-12-10", hasta_iso="2026-12-12")
        assert len(res_rango) == 1
        assert res_rango[0].total_compras == 2

        # 5. Nuevo artículo con alias antiguo hereda nombre canónico
        mem.guardar_articulos(
            comprobante_hash="h_nuevo", fecha="14-12-2026", proveedor_id=pid, proveedor_nombre="Molino Sur",
            articulos=[{"descripcion": "Tomates peritas", "cantidad_numerica": 5.0, "precio_unitario": 3300.0, "importe": 16500.0}],
        )
        assert len(mem.consultar_resumen_productos()) == 1
