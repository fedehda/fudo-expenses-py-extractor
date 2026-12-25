"""Pruebas unitarias para detección, persistencia y visualización de rotación automática."""
from pathlib import Path
import sqlite3
import sys
import tkinter as tk
from unittest.mock import patch

from PIL import Image
import pytest

from fudo.catalogo import CatalogoFudo
from fudo.config import Config
from fudo.esquema import ExtraccionComprobante, TipoDocumento
from fudo.extractores import ResultadoIA, construir_prompt
from fudo.imagen import detectar_rotacion_local, hash_archivo, normalizar_rotacion_grados
from fudo.memoria import Memoria
from fudo.router import RouterTickets
from fudo.visor_comprobante import VisorComprobanteFrame


def test_normalizar_rotacion_grados():
    assert normalizar_rotacion_grados(None) == 0
    assert normalizar_rotacion_grados(True) == 0
    assert normalizar_rotacion_grados(0) == 0
    assert normalizar_rotacion_grados(90) == 90
    assert normalizar_rotacion_grados(180) == 180
    assert normalizar_rotacion_grados(270) == 270
    assert normalizar_rotacion_grados(-90) == 270
    assert normalizar_rotacion_grados(450) == 90
    assert normalizar_rotacion_grados("180°") == 180
    assert normalizar_rotacion_grados("  88.4 ") == 90
    assert normalizar_rotacion_grados("invalido") == 0


def test_detectar_rotacion_local_alta_confianza():
    img = Image.new("RGB", (2400, 1600), "white")
    captured = {}

    def fake_osd(work, output_type=None):
        captured["size"] = work.size
        captured["mode"] = work.mode
        return {"rotate": 90, "orientation_conf": 6.5}

    with patch.dict(sys.modules, {"pytesseract": type("T", (), {"Output": type("O", (), {"DICT": "dict"}), "image_to_osd": staticmethod(fake_osd)})}):
        assert detectar_rotacion_local(img) == 90
    assert max(captured["size"]) <= 1200
    assert captured["mode"] == "L"


def test_detectar_rotacion_local_baja_confianza_y_errores():
    img = Image.new("RGB", (600, 800), "white")
    assert detectar_rotacion_local(None) == 0

    fake_low = type("T", (), {"Output": type("O", (), {"DICT": "dict"}), "image_to_osd": staticmethod(lambda w, output_type=None: {"rotate": 180, "orientation_conf": 0.8})})
    with patch.dict(sys.modules, {"pytesseract": fake_low}):
        assert detectar_rotacion_local(img) == 0

    def boom(w, output_type=None):
        raise RuntimeError("tesseract no instalado")

    fake_err = type("T", (), {"Output": type("O", (), {"DICT": "dict"}), "image_to_osd": staticmethod(boom)})
    with patch.dict(sys.modules, {"pytesseract": fake_err}):
        assert detectar_rotacion_local(img) == 0


def test_esquema_y_prompt_incluyen_rotacion():
    ext = ExtraccionComprobante(
        tipo_documento=TipoDocumento.factura_manual,
        tiene_nombre_emisor=True,
    )
    assert ext.rotacion_grados is None
    ext_rot = ExtraccionComprobante(
        tipo_documento=TipoDocumento.factura_manual,
        tiene_nombre_emisor=True,
        rotacion_grados=270,
    )
    assert ext_rot.rotacion_grados == 270
    prompt = construir_prompt(CatalogoFudo())
    assert "rotacion_grados" in prompt


def test_memoria_migracion_y_persistencia_rotacion(tmp_path: Path):
    db_path = tmp_path / "memoria.db"
    # Crear esquema legado sin columna rotacion_grados
    with sqlite3.connect(db_path) as c:
        c.execute(
            """CREATE TABLE comprobantes (
                hash TEXT PRIMARY KEY,
                cuit TEXT,
                tipo TEXT,
                numero_norm TEXT,
                fecha TEXT,
                monto REAL,
                archivo TEXT,
                lote TEXT,
                proveedor_id INTEGER,
                creado TIMESTAMP
            )"""
        )
        c.execute(
            "INSERT INTO comprobantes VALUES ('h_legado', NULL, 'Remito', '1', '10-12-2026', 1000.0, 'a.jpg', 'l1', NULL, '2026-12-10T10:00:00')"
        )

    mem = Memoria(db_path)
    legado = mem.obtener_comprobante("h_legado")
    assert legado is not None
    assert legado["rotacion_grados"] is None

    assert mem.actualizar_rotacion_comprobante("h_legado", -90) is True
    assert mem.obtener_comprobante("h_legado")["rotacion_grados"] == 270

    mem.registrar_comprobante(
        h="h_nuevo",
        cuit=None,
        tipo="Factura B",
        numero_norm="0001-00000002",
        fecha="11-12-2026",
        monto=5000.0,
        archivo="b.jpg",
        lote="l2",
        proveedor_id=None,
        rotacion_grados=90,
    )
    assert mem.obtener_comprobante("h_nuevo")["rotacion_grados"] == 90

    # Actualizar otros campos sin pasar rotacion_grados preserva 90
    assert mem.actualizar_comprobante("h_nuevo", monto=5500.0) is True
    assert mem.obtener_comprobante("h_nuevo")["rotacion_grados"] == 90

    # Actualizar explícitamente rotacion_grados lo sobrescribe
    assert mem.actualizar_comprobante("h_nuevo", rotacion_grados=180) is True
    assert mem.obtener_comprobante("h_nuevo")["rotacion_grados"] == 180


def test_router_propaga_rotacion_sin_modificar_hash(tmp_path: Path):
    img_path = tmp_path / "ticket_costado.jpg"
    Image.new("RGB", (400, 200), "white").save(img_path, format="JPEG")
    hash_original = hash_archivo(img_path)

    mem = Memoria(tmp_path / "memoria.db")
    catalogo = CatalogoFudo()

    class FakeIA:
        disponible = True

        def extraer(self, img_bytes, mime, prompt):
            ext = ExtraccionComprobante(
                tipo_documento=TipoDocumento.remito,
                tiene_nombre_emisor=True,
                razon_social="Proveedor Rotado",
                fecha_emision="2026-12-18",
                tipo_comprobante="Remito",
                numero_comprobante="0001-00000099",
                monto_total=12500.0,
                rotacion_grados=90,
            )
            return ResultadoIA(extraccion=ext, motor="GEMINI")

    router = RouterTickets(catalogo=catalogo, memoria=mem, motor_ia=FakeIA(), cfg=Config)
    res = router.procesar(img_path, lote_id="lote_rot", deferir_si_revisar=True)

    assert res.rotacion_grados == 90
    assert hash_archivo(img_path) == hash_original  # Archivo intacto en disco

    res2 = router.aplicar_correccion_y_persistir(
        res,
        correcciones={
            "proveedor": "Proveedor Rotado",
            "monto": 12500.0,
            "fecha": "18-12-2026",
            "tipo_comprobante": "Remito",
            "numero_comprobante": "0001-00000099",
            "rotacion_grados": 270,
        },
        lote_id="lote_rot",
        recordar_en_memoria=False,
    )
    assert res2.rotacion_grados == 270
    assert mem.obtener_comprobante(res2.hash_sha256)["rotacion_grados"] == 270


def test_visor_auto_rotar_y_botones_manuales(tmp_path: Path):
    img_path = tmp_path / "foto.jpg"
    Image.new("RGB", (300, 150), "white").save(img_path, format="JPEG")

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tkinter no disponible en este entorno")
    root.withdraw()

    cambios = []
    try:
        with patch("fudo.visor_comprobante.detectar_rotacion_local", return_value=90):
            visor = VisorComprobanteFrame(
                root,
                img_path,
                angulo_inicial=None,
                auto_rotar=True,
                on_rotacion_cambiada=cambios.append,
            )
            assert visor.tiene_imagen is True
            assert visor.angulo == 90
            assert cambios == [90]

            visor.btn_rotar.invoke()
            assert visor.angulo == 180
            assert cambios == [90, 180]

            visor.btn_rotar_izq.invoke()
            assert visor.angulo == 90
            assert cambios == [90, 180, 90]

        # Si ya viene angulo_inicial=0 desde BD/IA, no dispara OSD automático
        cambios.clear()
        with patch("fudo.visor_comprobante.detectar_rotacion_local", return_value=270) as mock_det:
            visor2 = VisorComprobanteFrame(
                root,
                img_path,
                angulo_inicial=0,
                auto_rotar=True,
                on_rotacion_cambiada=cambios.append,
            )
            assert visor2.angulo == 0
            assert mock_det.call_count == 0
            assert cambios == []

            # Botón Auto sí ejecuta detección bajo demanda
            visor2.btn_auto_rotar.invoke()
            assert visor2.angulo == 270
            assert mock_det.call_count == 1
            assert cambios == [270]
    finally:
        root.destroy()
