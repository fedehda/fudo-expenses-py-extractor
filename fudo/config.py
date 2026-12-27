"""Configuración global: rutas portables, .env y parámetros ajustables."""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

# Consola de Windows segura para acentos
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(dotenv_path=BASE_DIR / ".env")

EXTENSIONES_VALIDAS = {".jpg", ".jpeg", ".png", ".webp", ".pdf", ".bmp"}

# Versión del prompt/esquema: invalida la caché de evaluación cuando cambia.
VERSION_EXTRACCION = "5"

APP_VERSION = "2.5.10"
GITHUB_REPO_DEFAULT = "fedehda/fudo-expenses-py-extractor"
ASSET_ACTUALIZACION = "FudoExtractor-Windows.zip"


def clave_valida(valor: str | None) -> bool:
    """Una clave es válida si no está vacía ni es un texto de ejemplo del .env."""
    if not valor:
        return False
    v = valor.strip().lower()
    return bool(v) and not v.startswith("tu_clave") and v not in {"xxx", "changeme", "none"}


def _int_env(nombre: str, defecto: int) -> int:
    try:
        return int(os.getenv(nombre, str(defecto)).strip())
    except ValueError:
        return defecto


def _bool_env(nombre: str, defecto: bool = False) -> bool:
    v = os.getenv(nombre)
    if v is None:
        return defecto
    return v.strip().lower() in {"1", "si", "sí", "true", "yes", "s"}


class Config:
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()
    gemini_model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
    gemini_model_respaldo = os.getenv("GEMINI_MODEL_RESPALDO", "gemini-3.1-flash-lite").strip() or "gemini-3.1-flash-lite"
    openai_model = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini"

    max_dias_antiguedad = _int_env("MAX_DIAS_ANTIGUEDAD", 21)
    max_dias_sin_fecha = _int_env("MAX_DIAS_SIN_FECHA", 7)
    conversor_mes_actual_sin_fecha = _bool_env("CONVERSOR_MES_ACTUAL_SIN_FECHA", True)
    autocorregir_ddmm = _bool_env("AUTOCORREGIR_DDMM", True)
    duplicado_tol_monto_pct = float(os.getenv("DUPLICADO_TOL_MONTO_PCT", "1.0") or 1.0)
    duplicado_tol_monto_abs = float(os.getenv("DUPLICADO_TOL_MONTO_ABS", "10.0") or 10.0)
    duplicado_ventana_dias = _int_env("DUPLICADO_VENTANA_DIAS", 1)
    umbral_monto_sospechoso = float(os.getenv("UMBRAL_MONTO_SOSPECHOSO", "500.0") or 500.0)
    pausa_entre_tickets = float(os.getenv("PAUSA_ENTRE_TICKETS", "1.5") or 1.5)

    # EasyOCR opcional (carpeta ocr_offline/ instalada con instalar_ocr_offline.bat)
    ocr_como_ayuda = _bool_env("OCR_COMO_AYUDA", False)
    ocr_si_falla_ia = _bool_env("OCR_SI_FALLA_IA", False)

    # Umbrales de la huella de proveedor (0..1)
    umbral_huella_alto = float(os.getenv("UMBRAL_HUELLA_ALTO", "0.85") or 0.85)
    umbral_huella_gris = float(os.getenv("UMBRAL_HUELLA_GRIS", "0.45") or 0.45)

    proveedor_desconocido = "Sin identificar"

    app_version = APP_VERSION
    github_repo = os.getenv("GITHUB_REPO", GITHUB_REPO_DEFAULT).strip() or GITHUB_REPO_DEFAULT
    github_token = os.getenv("GITHUB_TOKEN", "").strip()
    verificar_actualizaciones_inicio = _bool_env("VERIFICAR_ACTUALIZACIONES", True)

    # Integración opcional con API pública de Fudo POS (Inventario y Stock)
    fudo_api_key = os.getenv("FUDO_API_KEY", "").strip()
    fudo_api_secret = os.getenv("FUDO_API_SECRET", "").strip()
    fudo_auth_url = os.getenv("FUDO_AUTH_URL", "https://auth.fu.do/api").strip() or "https://auth.fu.do/api"
    fudo_api_url = (os.getenv("FUDO_API_URL", "https://api.fu.do/v1alpha1").strip() or "https://api.fu.do/v1alpha1").rstrip("/")
    fudo_mock_mode = _bool_env("FUDO_MOCK_MODE", False)
