"""Pruebas unitarias para filtros, refresco y exclusión de errores ×100/×1000 en Alertas de Aumento."""
from pathlib import Path
import tkinter as tk
from unittest.mock import patch

import pytest

from fudo.memoria import Memoria
from fudo.precios import (
    ItemHistorico,
    calcular_resumen_producto,
    detectar_factor_escala_probable,
)


def test_detectar_factor_escala_probable():
    assert detectar_factor_escala_probable(150.0, 15000.0) == 100
    assert detectar_factor_escala_probable(15000.0, 150.0) == 100
    assert detectar_factor_escala_probable(150.0, 12000.0) == 100
    assert detectar_factor_escala_probable(120.0, 115000.0) == 1000
    assert detectar_factor_escala_probable(20.0, 20000.0) == 1000
    assert detectar_factor_escala_probable(1000.0, 250000.0) == 100
    assert detectar_factor_escala_probable(100.0, 80000.0) == 1000
    # Aumentos reales no se marcan como error de escala
    assert detectar_factor_escala_probable(1000.0, 1150.0) is None
    assert detectar_factor_escala_probable(1000.0, 1500.0) is None
    assert detectar_factor_escala_probable(1000.0, 2500.0) is None
    assert detectar_factor_escala_probable(None, 1000.0) is None
    assert detectar_factor_escala_probable(0.0, 1000.0) is None


def test_resumen_dos_compras_aista_escala_mayor_a_100():
    # Antes: p_min >= 100 no se aislaba y daba +9900%
    items = [
        ItemHistorico(1, "h1", "01-12-2026", 1, "Prov A", "Queso Barra", "queso barra", "1 kg", 1.0, "kg", 150.0, 150.0, "Remito", "1", "a.jpg"),
        ItemHistorico(2, "h2", "10-12-2026", 1, "Prov A", "Queso Barra", "queso barra", "1 kg", 1.0, "kg", 15000.0, 15000.0, "Remito", "2", "b.jpg"),
    ]
    res = calcular_resumen_producto(items)
    assert res is not None
    assert res.cantidad_anomalias == 1
    assert res.precio_anterior is None
    assert res.variacion_pct == 0.0
    assert res.ultimo_precio == 15000.0


def test_memoria_alertas_filtros_escala_y_actualizacion(tmp_path: Path):
    mem = Memoria(tmp_path / "alertas.db")

    # 1. Aumento real +25% (Prov A, Aceite)
    mem.guardar_articulos(
        comprobante_hash="h1", fecha="05-12-2026", proveedor_id=1, proveedor_nombre="Prov A",
        articulos=[{"descripcion": "Aceite girasol", "cantidad_numerica": 1.0, "precio_unitario": 4000.0, "importe": 4000.0}],
    )
    mem.guardar_articulos(
        comprobante_hash="h2", fecha="20-12-2026", proveedor_id=1, proveedor_nombre="Prov A",
        articulos=[{"descripcion": "Aceite girasol", "cantidad_numerica": 1.0, "precio_unitario": 5000.0, "importe": 5000.0}],
    )

    # 2. Aumento real +15% (Prov B, Harina)
    mem.guardar_articulos(
        comprobante_hash="h3", fecha="10-12-2026", proveedor_id=2, proveedor_nombre="Prov B",
        articulos=[{"descripcion": "Harina 000", "cantidad_numerica": 1.0, "precio_unitario": 2000.0, "importe": 2000.0}],
    )
    mem.guardar_articulos(
        comprobante_hash="h4", fecha="22-12-2026", proveedor_id=2, proveedor_nombre="Prov B",
        articulos=[{"descripcion": "Harina 000", "cantidad_numerica": 1.0, "precio_unitario": 2300.0, "importe": 2300.0}],
    )

    # 3. Error de escala ×100 (Prov B, Queso: $150 vs $15.000) -> no debe generar alerta
    mem.guardar_articulos(
        comprobante_hash="h5", fecha="11-12-2026", proveedor_id=2, proveedor_nombre="Prov B",
        articulos=[{"descripcion": "Queso crema", "cantidad_numerica": 1.0, "precio_unitario": 150.0, "importe": 150.0}],
    )
    mem.guardar_articulos(
        comprobante_hash="h6", fecha="23-12-2026", proveedor_id=2, proveedor_nombre="Prov B",
        articulos=[{"descripcion": "Queso crema", "cantidad_numerica": 1.0, "precio_unitario": 15000.0, "importe": 15000.0}],
    )

    alertas, omitidas = mem.clasificar_alertas_aumento(umbral_pct=10.0)
    assert [a.nombre_mostrar for a in alertas] == ["Aceite girasol", "Harina 000"]
    assert omitidas == []

    # Filtro por proveedor
    solo_a = mem.consultar_alertas_aumento(umbral_pct=10.0, filtro_proveedor="Prov A")
    assert [a.nombre_mostrar for a in solo_a] == ["Aceite girasol"]

    # Filtro por texto
    solo_har = mem.consultar_alertas_aumento(umbral_pct=10.0, filtro_texto="harina")
    assert [a.nombre_mostrar for a in solo_har] == ["Harina 000"]

    # Filtro por umbral
    solo_20 = mem.consultar_alertas_aumento(umbral_pct=20.0)
    assert [a.nombre_mostrar for a in solo_20] == ["Aceite girasol"]

    # Al editar el precio de Harina a $2100 (+5%), desaparece de las alertas >= 10%
    arts_har = mem.consultar_historico_producto("harina 000")
    ultimo_har = next(a for a in arts_har if a.precio_unitario == 2300.0)
    assert mem.actualizar_articulo_historico(ultimo_har.id, precio_unitario=2100.0, importe_total=2100.0)
    post_edit = mem.consultar_alertas_aumento(umbral_pct=10.0)
    assert [a.nombre_mostrar for a in post_edit] == ["Aceite girasol"]

    # Al corregir escala ×100 en Queso ($150 -> $15000), tampoco genera alerta falsa
    arts_q = mem.consultar_historico_producto("queso crema")
    q_bad = next(a for a in arts_q if a.precio_unitario == 150.0)
    assert mem.escalar_articulo_historico(q_bad.id, 100.0)
    post_scale = mem.consultar_alertas_aumento(umbral_pct=10.0)
    assert [a.nombre_mostrar for a in post_scale] == ["Aceite girasol"]


def test_gui_alertas_filtros_y_refresco_al_editar(tmp_path: Path):
    from fudo.gui import FudoExtractorGUI

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tkinter no disponible en este entorno")
    root.withdraw()
    try:
        with patch("fudo.gui.BASE_DIR", tmp_path):
            app = FudoExtractorGUI(root)
            app.memoria.guardar_articulos(
                comprobante_hash="g1", fecha="01-12-2026", proveedor_id=1, proveedor_nombre="Prov Uno",
                articulos=[{"descripcion": "Café molido", "cantidad_numerica": 1.0, "precio_unitario": 5000.0, "importe": 5000.0}],
            )
            app.memoria.guardar_articulos(
                comprobante_hash="g2", fecha="15-12-2026", proveedor_id=1, proveedor_nombre="Prov Uno",
                articulos=[{"descripcion": "Café molido", "cantidad_numerica": 1.0, "precio_unitario": 6500.0, "importe": 6500.0}],
            )
            app.memoria.guardar_articulos(
                comprobante_hash="g3", fecha="02-12-2026", proveedor_id=2, proveedor_nombre="Prov Dos",
                articulos=[{"descripcion": "Yerba mate", "cantidad_numerica": 1.0, "precio_unitario": 300.0, "importe": 300.0}],
            )
            app.memoria.guardar_articulos(
                comprobante_hash="g4", fecha="16-12-2026", proveedor_id=2, proveedor_nombre="Prov Dos",
                articulos=[{"descripcion": "Yerba mate", "cantidad_numerica": 1.0, "precio_unitario": 30000.0, "importe": 30000.0}],
            )

            # _cargar_datos_precios debe refrescar automáticamente Alertas de Aumento y excluir Yerba (×100)
            app._cargar_datos_precios()
            rows = [app.tree_alertas.item(i, "values")[0] for i in app.tree_alertas.get_children()]
            assert rows == ["Café molido"]
            assert "1 productos con precios atípicos" in app.lbl_alertas_resumen.cget("text")

            # Filtro por proveedor en alertas
            app.combo_alerta_prov.set("Prov Dos")
            app._cargar_alertas()
            assert len(app.tree_alertas.get_children()) == 0

            # Limpiar filtros vuelve a mostrar Café molido
            app._limpiar_filtros_alertas()
            rows = [app.tree_alertas.item(i, "values")[0] for i in app.tree_alertas.get_children()]
            assert rows == ["Café molido"]

            # Editar Café molido a 5200 (+4%) y llamar _cargar_datos_precios limpia la alerta
            art_cafe = next(a for a in app.memoria.consultar_historico_producto("cafe molido") if a.precio_unitario == 6500.0)
            app.memoria.actualizar_articulo_historico(art_cafe.id, precio_unitario=5200.0, importe_total=5200.0)
            app._cargar_datos_precios()
            assert len(app.tree_alertas.get_children()) == 0
    finally:
        root.destroy()
