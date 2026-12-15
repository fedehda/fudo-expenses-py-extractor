"""Auto-actualizador seguro contra GitHub Releases (conserva .env, memoria.db y carpetas del usuario)."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import tempfile
from typing import Any, Callable, Dict, Optional, Tuple
import urllib.error
import urllib.request
import zipfile

try:
    import certifi
except ImportError:  # pragma: no cover
    certifi = None

from .config import APP_VERSION, ASSET_ACTUALIZACION, Config


@dataclass
class InfoActualizacion:
    hay_nueva: bool
    version_actual: str
    version_remota: str = ""
    titulo: str = ""
    notas: str = ""
    url_descarga: Optional[str] = None
    url_release: str = ""
    nombre_asset: str = ""
    tamano_bytes: int = 0
    error: Optional[str] = None


def parsear_version(tag: Optional[str]) -> Tuple[int, ...]:
    """Convierte 'v2.3.1' o '2.3.0-beta' en tupla numérica comparable (2, 3, 1)."""
    if not tag:
        return (0,)
    nums = [int(n) for n in re.findall(r"\d+", str(tag))]
    return tuple(nums) if nums else (0,)


def es_version_mas_nueva(version_remota: Optional[str], version_actual: str) -> bool:
    """Devuelve True si `version_remota` es estrictamente mayor que `version_actual`."""
    rem = parsear_version(version_remota)
    act = parsear_version(version_actual)
    largo = max(len(rem), len(act))
    rem_pad = rem + (0,) * (largo - len(rem))
    act_pad = act + (0,) * (largo - len(act))
    return rem_pad > act_pad


def parsear_release_github(
    payload: Dict[str, Any],
    version_actual: str = APP_VERSION,
    asset_preferido: str = ASSET_ACTUALIZACION,
) -> InfoActualizacion:
    """Extrae metadatos y asset de descarga desde el JSON de GitHub Releases API."""
    tag = str(payload.get("tag_name") or "").strip()
    titulo = str(payload.get("name") or tag or "Nueva versión").strip()
    notas = str(payload.get("body") or "").strip()
    url_release = str(payload.get("html_url") or "").strip()
    assets = payload.get("assets") or []

    asset_elegido = None
    preferido_low = asset_preferido.lower()
    for asset in assets:
        nom = str(asset.get("name") or "").strip()
        if nom.lower() == preferido_low:
            asset_elegido = asset
            break
    if asset_elegido is None:
        for asset in assets:
            nom = str(asset.get("name") or "").strip()
            if nom.lower().endswith(".zip"):
                asset_elegido = asset
                break

    url_desc = str(asset_elegido.get("browser_download_url") or "") if asset_elegido else None
    nom_asset = str(asset_elegido.get("name") or "") if asset_elegido else ""
    tamano = int(asset_elegido.get("size") or 0) if asset_elegido else 0

    return InfoActualizacion(
        hay_nueva=es_version_mas_nueva(tag, version_actual),
        version_actual=version_actual,
        version_remota=tag.lstrip("vV") if tag else "",
        titulo=titulo,
        notas=notas,
        url_descarga=url_desc or None,
        url_release=url_release,
        nombre_asset=nom_asset,
        tamano_bytes=tamano,
        error=None,
    )


def _crear_ssl_context() -> ssl.SSLContext:
    """Construye SSLContext con certifi + certificados raíz de Windows (evita CERTIFICATE_VERIFY_FAILED en PyInstaller)."""
    cafile = None
    if certifi is not None:
        try:
            cand = Path(certifi.where())
            if cand.is_file():
                cafile = str(cand)
        except Exception:
            cafile = None

    ctx = ssl.create_default_context(cafile=cafile) if cafile else ssl.create_default_context()
    if sys.platform == "win32" and hasattr(ssl, "enum_certificates"):
        try:
            ctx.load_default_certs(purpose=ssl.Purpose.SERVER_AUTH)
        except Exception:
            pass
    return ctx


def _es_error_ssl_cert(exc: Exception) -> bool:
    txt = str(exc).upper()
    return "CERTIFICATE_VERIFY_FAILED" in txt or isinstance(getattr(exc, "reason", None), ssl.SSLError)


def _http_get_json_curl_windows(url: str, headers: Dict[str, str], timeout: int) -> Tuple[int, str]:
    """Contingencia TLS nativa de Windows (Schannel) vía curl.exe si OpenSSL de Python falla."""
    cmd = [
        "curl.exe", "-sSL", "--ssl-no-revoke",
        "--max-time", str(max(5, int(timeout))),
        "-w", "\n__HTTP_CODE__:%{http_code}",
    ]
    for k, v in headers.items():
        cmd.extend(["-H", f"{k}: {v}"])
    cmd.append(url)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=flags)
    if proc.returncode != 0 and "__HTTP_CODE__:" not in (proc.stdout or ""):
        raise RuntimeError((proc.stderr or proc.stdout or f"curl error {proc.returncode}").strip())
    body, _, code_str = proc.stdout.rpartition("\n__HTTP_CODE__:")
    return int(code_str.strip() or "0"), body


def _descargar_curl_windows(url: str, destino_zip: Path, headers: Dict[str, str], timeout: int) -> None:
    cmd = [
        "curl.exe", "-fSL", "--ssl-no-revoke",
        "--max-time", str(max(15, int(timeout))),
        "-o", str(destino_zip),
    ]
    for k, v in headers.items():
        cmd.extend(["-H", f"{k}: {v}"])
    cmd.append(url)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=flags)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or f"Error al descargar con curl ({proc.returncode})").strip())


def consultar_ultima_version(
    repo: Optional[str] = None,
    version_actual: str = APP_VERSION,
    token: Optional[str] = None,
    timeout: int = 8,
) -> InfoActualizacion:
    """Consulta la última release publicada en GitHub."""
    repo_eff = (repo or Config.github_repo).strip()
    tok_eff = token if token is not None else Config.github_token
    url = f"https://api.github.com/repos/{repo_eff}/releases/latest"

    headers = {
        "User-Agent": f"FudoExtractor/{version_actual}",
        "Accept": "application/vnd.github+json",
    }
    if tok_eff:
        headers["Authorization"] = f"Bearer {tok_eff}"

    req = urllib.request.Request(url, headers=headers)
    try:
        ctx = _crear_ssl_context()
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                payload = json.loads(raw)
                return parsear_release_github(payload, version_actual=version_actual)
        except urllib.error.URLError as e_url:
            if sys.platform == "win32" and _es_error_ssl_cert(e_url):
                code, raw = _http_get_json_curl_windows(url, headers, timeout)
                if code == 404:
                    raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
                if code >= 400:
                    raise urllib.error.HTTPError(url, code, f"HTTP {code}", {}, None)
                return parsear_release_github(json.loads(raw), version_actual=version_actual)
            raise
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return InfoActualizacion(
                hay_nueva=False,
                version_actual=version_actual,
                url_release=f"https://github.com/{repo_eff}/releases",
                error="Todavía no hay releases publicadas en GitHub.",
            )
        return InfoActualizacion(
            hay_nueva=False,
            version_actual=version_actual,
            error=f"Error GitHub HTTP {e.code}",
        )
    except Exception as e:
        return InfoActualizacion(
            hay_nueva=False,
            version_actual=version_actual,
            error=f"No se pudo conectar con GitHub: {e}",
        )


def descargar_actualizacion(
    url: str,
    destino_zip: Path,
    token: Optional[str] = None,
    on_progreso: Optional[Callable[[int, int], None]] = None,
    timeout: int = 60,
) -> Path:
    """Descarga el ZIP de actualización por streaming informando progreso."""
    headers = {"User-Agent": f"FudoExtractor/{APP_VERSION}"}
    tok_eff = token if token is not None else Config.github_token
    if tok_eff:
        headers["Authorization"] = f"Bearer {tok_eff}"

    destino_zip = Path(destino_zip)
    destino_zip.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers=headers)
    ctx = _crear_ssl_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            descargados = 0
            with open(destino_zip, "wb") as f:
                while True:
                    bloque = resp.read(65536)
                    if not bloque:
                        break
                    f.write(bloque)
                    descargados += len(bloque)
                    if on_progreso:
                        on_progreso(descargados, total)
    except urllib.error.URLError as e_url:
        if sys.platform == "win32" and _es_error_ssl_cert(e_url):
            _descargar_curl_windows(url, destino_zip, headers, timeout)
            if on_progreso and destino_zip.exists():
                tam = destino_zip.stat().st_size
                on_progreso(tam, tam)
        else:
            raise
    return destino_zip


def extraer_y_validar_paquete(zip_path: Path, dir_destino: Path) -> Path:
    """Extrae el ZIP de forma segura (sin Zip Slip) y ubica la carpeta con FudoExtractor.exe."""
    zip_path = Path(zip_path)
    dir_destino = Path(dir_destino).resolve()
    dir_destino.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            target = (dir_destino / member.filename).resolve()
            if not str(target).startswith(str(dir_destino)):
                raise ValueError(f"Ruta insegura dentro del ZIP: {member.filename}")
        zf.extractall(dir_destino)

    if (dir_destino / "FudoExtractor.exe").is_file():
        return dir_destino

    for sub in dir_destino.iterdir():
        if sub.is_dir() and (sub / "FudoExtractor.exe").is_file():
            return sub

    raise ValueError("El paquete descargado no contiene FudoExtractor.exe.")


def generar_script_actualizacion_windows(
    origen_extraido: Path,
    destino_app: Path,
    pid_actual: int,
    reiniciar: bool = True,
) -> str:
    """Genera un .bat seguro que espera el cierre del .exe, copia sin pisar datos locales y reinicia."""
    src = str(Path(origen_extraido))
    dst = str(Path(destino_app))
    exe_dst = str(Path(destino_app) / "FudoExtractor.exe")
    reinicio_cmd = f'start "" "{exe_dst}" --gui' if reiniciar else ""

    lineas = [
        "@echo off",
        "chcp 65001 >nul",
        "echo Actualizando FudoExtractor desde GitHub...",
        "set /a INTENTOS=0",
        ":esperar",
        f'tasklist /FI "PID eq {int(pid_actual)}" 2>NUL | find /I "{int(pid_actual)}" >NUL',
        "if errorlevel 1 goto copiar",
        "set /a INTENTOS+=1",
        "if %INTENTOS% GEQ 25 goto copiar",
        "timeout /t 1 /nobreak >nul",
        "goto esperar",
        ":copiar",
        (
            f'robocopy "{src}" "{dst}" /E /R:3 /W:1 '
            '/XF .env .env.* memoria.db memoria.db-* Plantilla-Gastos.xlsx '
            '/XD input_tickets output_fudo procesados tesseract ocr_offline >nul'
        ),
        f'rmdir /s /q "{src}" >nul 2>&1',
        reinicio_cmd,
        'del "%~f0" >nul 2>&1',
    ]
    return "\r\n".join([l for l in lineas if l != ""]) + "\r\n"


def es_ejecutable_compilado() -> bool:
    return bool(getattr(sys, "frozen", False))


def lanzar_actualizacion_windows(
    zip_path: Path,
    destino_app: Path,
    reiniciar: bool = True,
) -> Path:
    """Extrae el ZIP, crea el script .bat de reemplazo seguro y lo ejecuta desacoplado."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="fudo_upd_"))
    origen = extraer_y_validar_paquete(zip_path, tmp_dir)
    contenido_bat = generar_script_actualizacion_windows(
        origen_extraido=origen,
        destino_app=destino_app,
        pid_actual=os.getpid(),
        reiniciar=reiniciar,
    )
    bat_path = Path(tempfile.gettempdir()) / f"fudo_actualizar_{os.getpid()}.bat"
    bat_path.write_text(contenido_bat, encoding="utf-8")

    creationflags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    subprocess.Popen(["cmd.exe", "/c", str(bat_path)], creationflags=creationflags)
    return bat_path


def actualizar_desde_git(base_dir: Path) -> Tuple[bool, str]:
    """Para ejecuciones desde código fuente: ejecuta `git pull --ff-only`."""
    try:
        proc = subprocess.run(
            ["git", "pull", "--ff-only"],
            cwd=str(base_dir),
            capture_output=True,
            text=True,
            timeout=30,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        if proc.returncode == 0:
            return True, out or "Repositorio actualizado correctamente."
        return False, out or f"git pull falló con código {proc.returncode}"
    except Exception as e:
        return False, f"No se pudo ejecutar git pull: {e}"
