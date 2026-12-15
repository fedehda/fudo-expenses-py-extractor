"""Pruebas unitarias para detección de duplicados exactos y probables (BD y lote)."""
import tempfile
from pathlib import Path

from fudo.duplicados import verificar_duplicado_en_lote_exacto, verificar_duplicado_probable
from fudo.memoria import Memoria


def test_duplicado_exacto_intra_lote():
    lote = [
        {
            "hash": "abc123",
            "cuit": "30709497401",
            "tipo": "Factura A",
            "numero_norm": "3-100",
            "fecha": "12-12-2026",
            "fecha_iso": "2026-12-12",
            "monto": 25000.0,
            "archivo": "foto1.jpg",
            "proveedor_id": 1,
            "proveedor_nombre": "Proveedor Uno",
        }
    ]

    # Mismo hash
    dup_h = verificar_duplicado_en_lote_exacto("abc123", None, None, "", lote)
    assert dup_h is not None and dup_h.nivel == "EXACTO_HASH"

    # Misma clave fiscal (distinta foto / hash)
    dup_f = verificar_duplicado_en_lote_exacto("otro_hash", "30-70949740-1", "Factura A", "3-100", lote)
    assert dup_f is not None and dup_f.nivel == "EXACTO_FISCAL"

    # Número distinto -> no duplicado exacto
    ok = verificar_duplicado_en_lote_exacto("otro_hash", "30-70949740-1", "Factura A", "3-101", lote)
    assert ok is None


def test_duplicado_probable_bd_lote_y_excepcion_por_numero():
    with tempfile.TemporaryDirectory() as tmpdir:
        mem = Memoria(Path(tmpdir) / "dup.db")
        pid = mem.guardar_proveedor(
            cuit="30709497401",
            razon_social="Panadería El Sol",
            proveedor_fudo="Panadería El Sol",
            categoria="Panadería",
            caja="Principal",
            medio_pago="Efectivo",
            confirmado=True,
        )
        mem.registrar_comprobante(
            h="h_bd_1",
            cuit="30709497401",
            tipo="Remito",
            numero_norm="1-55",
            fecha="12-12-2026",
            monto=18500.0,
            archivo="pan_12_12.jpg",
            lote="lote_prev",
            proveedor_id=pid,
            proveedor_nombre="Panadería El Sol",
        )

        # 1. Mismo proveedor + fecha + monto similar sin número -> alerta PROBABLE_BD
        dup_bd = verificar_duplicado_probable(
            memoria=mem,
            registros_lote=[],
            hash_actual="h_nueva",
            proveedor_id=pid,
            proveedor_nombre="Panadería El Sol",
            fecha_iso="2026-12-12",
            monto=18505.0,
            numero_norm="",
            tol_abs=10.0,
            tol_pct=1.0,
            ventana_dias=1,
        )
        assert dup_bd is not None and dup_bd.nivel == "PROBABLE_BD"
        assert dup_bd.archivo_previo == "pan_12_12.jpg"

        # 2. Ambos tienen número distinto -> NO es duplicado aunque coincidan proveedor, fecha y monto
        no_dup = verificar_duplicado_probable(
            memoria=mem,
            registros_lote=[],
            hash_actual="h_otra",
            proveedor_id=pid,
            proveedor_nombre="Panadería El Sol",
            fecha_iso="2026-12-12",
            monto=18500.0,
            numero_norm="1-56",
            tol_abs=10.0,
            tol_pct=1.0,
            ventana_dias=1,
        )
        assert no_dup is None

        # 3. Duplicado probable intra-lote (dos fotos distintas del mismo remito el 13-12)
        lote = [
            {
                "hash": "h_lote_1",
                "cuit": "",
                "tipo": "Remito",
                "numero_norm": "",
                "fecha": "13-12-2026",
                "fecha_iso": "2026-12-13",
                "monto": 9200.0,
                "archivo": "remito_foto_1.jpg",
                "proveedor_id": pid,
                "proveedor_nombre": "Panadería El Sol",
            }
        ]
        dup_lote = verificar_duplicado_probable(
            memoria=mem,
            registros_lote=lote,
            hash_actual="h_lote_2",
            proveedor_id=pid,
            proveedor_nombre="Panadería El Sol",
            fecha_iso="2026-12-13",
            monto=9200.0,
            numero_norm="",
        )
        assert dup_lote is not None and dup_lote.nivel == "PROBABLE_LOTE"
