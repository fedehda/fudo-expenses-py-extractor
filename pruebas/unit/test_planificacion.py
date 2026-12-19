"""Pruebas unitarias para memoria de artículos, frecuencias de pedidos y presupuesto semanal."""
from datetime import date
from pathlib import Path
import tempfile
import tkinter as tk

import openpyxl
import pytest

from fudo.esquema import Articulo
from fudo.memoria import Memoria
from fudo.planificacion import (
    calcular_frecuencia_articulos,
    calcular_frecuencia_proveedores,
    calcular_plan_pagos_semanal,
    calcular_serie_semanal,
    clasificar_frecuencia,
    exportar_planificacion_excel,
)


def test_clasificar_frecuencia():
    assert clasificar_frecuencia(None) == "Ocasional"
    assert clasificar_frecuencia(1.0) == "Diario"
    assert clasificar_frecuencia(3.0) == "Cada 2-3 días"
    assert clasificar_frecuencia(7.0) == "Semanal"
    assert clasificar_frecuencia(14.0) == "Quincenal"
    assert clasificar_frecuencia(30.0) == "Mensual"
    assert clasificar_frecuencia(60.0) == "Ocasional"


def test_frecuencias_articulos_proveedores_presupuesto_y_excel():
    hoy = date(2026, 12, 19)
    desde_iso = "2026-11-22"  # 28 días = exactamente 4 semanas

    articulos = [
        # Harina comprada semanalmente (4 pedidos: cada 7 días)
        {"comprobante_hash": "h1", "fecha_iso": "2026-11-24", "proveedor_nombre": "Abuelo Francisco", "producto_original": "Harina 000", "producto_normalizado": "harina 000", "cantidad_numerica": 10.0, "unidad_medida": "kg", "importe_total": 15000.0},
        {"comprobante_hash": "h2", "fecha_iso": "2026-12-01", "proveedor_nombre": "Abuelo Francisco", "producto_original": "Harina 000", "producto_normalizado": "harina 000", "cantidad_numerica": 10.0, "unidad_medida": "kg", "importe_total": 15000.0},
        {"comprobante_hash": "h3", "fecha_iso": "2026-12-08", "proveedor_nombre": "Abuelo Francisco", "producto_original": "Harina 000", "producto_normalizado": "harina 000", "cantidad_numerica": 10.0, "unidad_medida": "kg", "importe_total": 15000.0},
        {"comprobante_hash": "h4", "fecha_iso": "2026-12-15", "proveedor_nombre": "Abuelo Francisco", "producto_original": "Harina 000", "producto_normalizado": "harina 000", "cantidad_numerica": 10.0, "unidad_medida": "kg", "importe_total": 15000.0},
        # Tomate atrasado (comprado el 23/11 y el 30/11, cada 7 días, hace 19 días sin pedir)
        {"comprobante_hash": "t1", "fecha_iso": "2026-11-23", "proveedor_nombre": "Verdulería Central", "producto_original": "Tomate perita", "producto_normalizado": "tomate perita", "cantidad_numerica": 5.0, "unidad_medida": "kg", "importe_total": 10000.0},
        {"comprobante_hash": "t2", "fecha_iso": "2026-11-30", "proveedor_nombre": "Verdulería Central", "producto_original": "Tomate perita", "producto_normalizado": "tomate perita", "cantidad_numerica": 5.0, "unidad_medida": "kg", "importe_total": 10000.0},
    ]

    arts_stats = calcular_frecuencia_articulos(articulos, desde_iso=desde_iso, hasta_iso=hoy.isoformat(), hoy=hoy)
    assert len(arts_stats) == 2
    tom = next(a for a in arts_stats if a.producto_normalizado == "tomate perita")
    har = next(a for a in arts_stats if a.producto_normalizado == "harina 000")
    assert tom.estado_pedido == "Atrasado"
    assert har.frecuencia_label == "Semanal"
    assert har.cantidad_semanal_prom == 10.0
    assert har.gasto_semanal_prom == 15000.0

    comprobantes = [
        {"fecha_iso": "2026-11-24", "monto": 40000.0, "proveedor_display": "Abuelo Francisco"},
        {"fecha_iso": "2026-12-01", "monto": 40000.0, "proveedor_display": "Abuelo Francisco"},
        {"fecha_iso": "2026-12-08", "monto": 40000.0, "proveedor_display": "Abuelo Francisco"},
        {"fecha_iso": "2026-12-15", "monto": 40000.0, "proveedor_display": "Abuelo Francisco"},
        {"fecha_iso": "2026-11-23", "monto": 20000.0, "proveedor_display": "Verdulería Central", "saldo_actual": 30000.0},
        {"fecha_iso": "2026-11-30", "monto": 20000.0, "proveedor_display": "Verdulería Central", "saldo_actual": 30000.0},
    ]
    provs_mem = [{"proveedor_fudo": "Abuelo Francisco", "frecuencia_esperada": "semanal"}]
    provs_fudo = [{"nombre": "Abuelo Francisco", "saldo_deuda": 120000.0}]

    prov_stats = calcular_frecuencia_proveedores(
        comprobantes, provs_mem, provs_fudo, desde_iso=desde_iso, hasta_iso=hoy.isoformat(), hoy=hoy
    )
    ab = next(p for p in prov_stats if p.proveedor_nombre == "Abuelo Francisco")
    vc = next(p for p in prov_stats if p.proveedor_nombre == "Verdulería Central")
    assert ab.frecuencia_detectada == "Semanal"
    assert ab.frecuencia_esperada == "Semanal"
    assert ab.dias_habituales == "Mar"
    assert ab.gasto_semanal_prom == 40000.0
    assert ab.saldo_deuda == 120000.0 and ab.fuente_deuda == "Fudo"
    assert ab.semanas_deuda == 3.0

    # Verdulería Central usa fallback saldo_actual de ticket
    assert vc.saldo_deuda == 30000.0 and vc.fuente_deuda == "Ticket"
    assert vc.estado_pedido == "Atrasado"

    # Presupuesto: bajar 100% deuda en 6 semanas (150k / 6 = 25k/sem + 50k compra = 75k/sem)
    res_100 = calcular_plan_pagos_semanal(
        prov_stats, horizonte_semanas=6, pct_reduccion_deuda=100.0, presupuesto_disponible=65000.0
    )
    assert res_100.total_compra_semanal == 50000.0
    assert res_100.total_deuda == 150000.0
    assert res_100.total_cuota_deuda_semanal == 25000.0
    assert res_100.total_objetivo_semanal == 75000.0
    assert res_100.diferencia_vs_disponible == -10000.0
    assert res_100.semanas_estimadas_con_disponible == 10.0  # 150k / (65k - 50k)

    # Meta manual y reducción 50% en 4 semanas
    res_50 = calcular_plan_pagos_semanal(
        prov_stats,
        metas_manuales={"abuelo francisco": {"pago_semanal_meta": 80000.0, "nota": "Acuerdo"}},
        horizonte_semanas=4,
        pct_reduccion_deuda=50.0,
    )
    f_ab = next(f for f in res_50.filas if f.proveedor_nombre == "Abuelo Francisco")
    assert f_ab.es_meta_manual is True and f_ab.pago_semanal_objetivo == 80000.0
    assert f_ab.cuota_deuda_semanal == 15000.0  # (120k * 0.5) / 4

    serie = calcular_serie_semanal(comprobantes, hoy=hoy, semanas=6)
    assert len(serie) == 6
    assert any(s.total_gasto == 60000.0 for s in serie)

    with tempfile.TemporaryDirectory() as tmpdir:
        xlsx = Path(tmpdir) / "plan.xlsx"
        exportar_planificacion_excel(xlsx, res_100, prov_stats, arts_stats, serie)
        assert xlsx.exists()
        wb = openpyxl.load_workbook(xlsx)
        assert wb.sheetnames == [
            "Presupuesto Semanal",
            "Frecuencia Proveedores",
            "Memoria Artículos",
            "Histórico por Semana",
        ]
        wb.close()


def test_tab_planificacion_y_metas_sqlite_headless():
    try:
        root = tk.Tk()
        root.withdraw()
    except tk.TclError as exc:
        pytest.skip(f"Tkinter no disponible: {exc}")

    try:
        from fudo.tab_planificacion import TabPlanificacionPedidos

        with tempfile.TemporaryDirectory() as tmpdir:
            mem = Memoria(Path(tmpdir) / "plan_ui.db")
            pid = mem.guardar_proveedor(
                cuit=None,
                razon_social="Abuelo Francisco",
                proveedor_fudo="Abuelo Francisco",
                categoria="Panadería",
                caja="Principal",
                medio_pago="Cta. Cte.",
                confirmado=True,
                frecuencia_esperada="semanal",
            )
            mem.registrar_comprobante(
                h="hp1", cuit=None, tipo="Remito", numero_norm="1",
                fecha="10-12-2026", monto=50000.0, archivo="a.jpg", lote="l1",
                proveedor_id=pid, proveedor_nombre="Abuelo Francisco",
            )
            mem.guardar_articulos(
                comprobante_hash="hp1", fecha="10-12-2026", proveedor_id=pid,
                proveedor_nombre="Abuelo Francisco",
                articulos=[Articulo(descripcion="Pan mignon", cantidad="10", cantidad_numerica=10.0, importe=50000.0)],
            )
            mem.guardar_meta_plan_proveedor("Abuelo Francisco", pago_semanal_meta=70000.0, nota="Fijo")
            assert "abuelo francisco" in mem.listar_metas_plan_proveedores()

            tab = TabPlanificacionPedidos(root, memoria=mem)
            tab.var_horizonte.set(6)
            tab.var_pct_deuda.set("50")
            tab._recalcular_y_guardar()
            assert tab._resumen is not None
            assert mem.obtener_config_app("plan_horizonte_semanas") == "6"
            assert mem.eliminar_meta_plan_proveedor("Abuelo Francisco") is True
    finally:
        try:
            root.destroy()
        except tk.TclError:
            pass
