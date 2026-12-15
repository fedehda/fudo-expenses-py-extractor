"""Pruebas unitarias para el módulo de auto-actualización desde GitHub Releases."""
from pathlib import Path
import tempfile
import zipfile

import pytest

from fudo.actualizador import (
    _crear_ssl_context,
    _es_error_ssl_cert,
    es_version_mas_nueva,
    extraer_y_validar_paquete,
    generar_script_actualizacion_windows,
    parsear_release_github,
    parsear_version,
)


def test_comparacion_de_versiones():
    assert parsear_version("v2.3.0") == (2, 3, 0)
    assert parsear_version("2.10.1") == (2, 10, 1)

    assert es_version_mas_nueva("v2.3.1", "2.3.0") is True
    assert es_version_mas_nueva("v2.10.0", "2.9.9") is True
    assert es_version_mas_nueva("v3.0", "2.9.9") is True
    assert es_version_mas_nueva("v2.3.0", "2.3.0") is False
    assert es_version_mas_nueva("v2.2.9", "2.3.0") is False


def test_parsear_release_github_selecciona_asset_preferido():
    payload = {
        "tag_name": "v2.4.0",
        "name": "FudoExtractor v2.4.0",
        "body": "- Correlatividad mejorada\n- Motor de reglas",
        "html_url": "https://github.com/fedehda/fudo-expenses-py-extractor/releases/tag/v2.4.0",
        "assets": [
            {
                "name": "otro-archivo.txt",
                "size": 120,
                "browser_download_url": "https://example.com/otro.txt",
            },
            {
                "name": "FudoExtractor-Windows.zip",
                "size": 45_000_000,
                "browser_download_url": "https://example.com/FudoExtractor-Windows.zip",
            },
        ],
    }
    info = parsear_release_github(payload, version_actual="2.3.0")
    assert info.hay_nueva is True
    assert info.version_remota == "2.4.0"
    assert info.nombre_asset == "FudoExtractor-Windows.zip"
    assert info.url_descarga == "https://example.com/FudoExtractor-Windows.zip"
    assert info.tamano_bytes == 45_000_000
    assert "Correlatividad" in info.notas


def test_extraer_y_validar_paquete_raiz_y_subcarpeta():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)

        # 1. ZIP con FudoExtractor.exe en la raíz
        z_raiz = tmp / "raiz.zip"
        with zipfile.ZipFile(z_raiz, "w") as zf:
            zf.writestr("FudoExtractor.exe", b"MZ-fake-exe")
            zf.writestr("_internal/lib.dll", b"dll")

        dest1 = tmp / "out1"
        origen1 = extraer_y_validar_paquete(z_raiz, dest1)
        assert origen1 == dest1.resolve()
        assert (origen1 / "FudoExtractor.exe").is_file()

        # 2. ZIP con FudoExtractor/FudoExtractor.exe un nivel adentro
        z_sub = tmp / "sub.zip"
        with zipfile.ZipFile(z_sub, "w") as zf:
            zf.writestr("FudoExtractor/FudoExtractor.exe", b"MZ-fake-exe")

        dest2 = tmp / "out2"
        origen2 = extraer_y_validar_paquete(z_sub, dest2)
        assert origen2 == (dest2 / "FudoExtractor").resolve()

        # 3. ZIP sin FudoExtractor.exe debe fallar limpiamente
        z_bad = tmp / "bad.zip"
        with zipfile.ZipFile(z_bad, "w") as zf:
            zf.writestr("README.md", b"solo texto")

        with pytest.raises(ValueError, match="FudoExtractor.exe"):
            extraer_y_validar_paquete(z_bad, tmp / "out_bad")


def test_script_actualizacion_windows_protege_datos_locales():
    bat = generar_script_actualizacion_windows(
        origen_extraido=Path(r"C:\Temp\fudo_upd"),
        destino_app=Path(r"C:\Apps\FudoExtractor"),
        pid_actual=4321,
        reiniciar=True,
    )
    assert "PID eq 4321" in bat
    assert "robocopy" in bat
    for protegido in (".env", "memoria.db", "Plantilla-Gastos.xlsx", "input_tickets", "output_fudo", "procesados"):
        assert protegido in bat
    assert 'FudoExtractor.exe" --gui' in bat


def test_ssl_context_usa_certifi_y_detecta_error_cert():
    import ssl
    import urllib.error

    ctx = _crear_ssl_context()
    assert isinstance(ctx, ssl.SSLContext)
    assert _es_error_ssl_cert(urllib.error.URLError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")) is True
    assert _es_error_ssl_cert(urllib.error.URLError("timed out")) is False
