"""Cliente para la API pública de Fudo POS (JSON:API v1alpha1 + Auth JWT) y modo Mock offline."""
from dataclasses import dataclass, field
from datetime import date, datetime
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

from .actualizador import _crear_ssl_context, _es_error_ssl_cert
from .config import Config, clave_valida


@dataclass
class ItemFudoStock:
    """Representación normalizada de un ingrediente o producto de Fudo."""
    fudo_tipo: str          # "ingredient" | "product"
    fudo_id: str
    nombre: str
    categoria: str = ""
    unidad: str = "un"
    stock_actual: float = 0.0
    costo_actual: float = 0.0
    precio_venta: float = 0.0
    control_stock: bool = False
    activo: bool = True
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ProveedorFudo:
    """Representación normalizada de un proveedor y su saldo de cuenta corriente en Fudo."""
    fudo_id: str
    nombre: str
    cuit: Optional[str] = None
    saldo_raw: float = 0.0
    saldo_deuda: float = 0.0
    telefono: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class GastoFudo:
    """Representación normalizada de un gasto / comprobante cargado en Fudo."""
    fudo_id: str
    fecha_iso: str
    monto: float
    proveedor_id: Optional[str] = None
    proveedor_nombre: str = ""
    numero_comprobante: str = ""
    categoria: str = ""
    descripcion: str = ""
    estado: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ResultadoConexionFudo:
    ok: bool
    modo: str               # "real" | "mock" | "sin_credenciales" | "error"
    mensaje: str
    categorias_count: int = 0


@dataclass
class ResultadoPatchFudo:
    ok: bool
    fudo_tipo: str
    fudo_id: str
    estado: str             # "aplicado_api" | "simulado_mock" | "error_permiso" | "error_api"
    sin_permiso_escritura: bool = False
    http_status: int = 0
    mensaje: str = ""
    respuesta: Dict[str, Any] = field(default_factory=dict)


def enmascarar_clave(valor: Optional[str]) -> str:
    """Devuelve una huella enmascarada segura para UI/logs (nunca expone la clave completa)."""
    v = str(valor or "").strip()
    if not clave_valida(v):
        return "No configurada"
    if len(v) >= 6:
        return f"Configurada (••••{v[-4:]})"
    return "Configurada (••••)"


def _es_error_permiso_escritura(status: int) -> bool:
    return status in (401, 403, 405)


def _a_float(valor: Any, default: float = 0.0) -> float:
    if valor is None or isinstance(valor, bool):
        return default
    try:
        return round(float(valor), 4)
    except (TypeError, ValueError):
        return default


def _a_bool(valor: Any, default: bool = False) -> bool:
    if valor is None:
        return default
    if isinstance(valor, bool):
        return valor
    return str(valor).strip().lower() in {"1", "true", "si", "sí", "yes"}


def _http_curl_windows(
    method: str,
    url: str,
    headers: Dict[str, str],
    body_text: Optional[str],
    timeout: int,
) -> Tuple[int, str]:
    """Contingencia TLS nativa de Windows (Schannel) vía curl.exe si OpenSSL de Python falla."""
    cmd = [
        "curl.exe", "-sS", "--ssl-no-revoke",
        "-X", method.upper(),
        "--max-time", str(max(5, int(timeout))),
        "-w", "\n__HTTP_CODE__:%{http_code}",
    ]
    for k, v in headers.items():
        cmd.extend(["-H", f"{k}: {v}"])
    if body_text is not None:
        cmd.extend(["--data-raw", body_text])
    cmd.append(url)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=flags,
    )
    if proc.returncode != 0 and "__HTTP_CODE__:" not in (proc.stdout or ""):
        raise RuntimeError((proc.stderr or proc.stdout or f"curl error {proc.returncode}").strip())
    body, _, code_str = proc.stdout.rpartition("\n__HTTP_CODE__:")
    return int(code_str.strip() or "0"), body


def _request_json(
    method: str,
    url: str,
    headers: Dict[str, str],
    payload: Optional[Dict[str, Any]] = None,
    timeout: int = 25,
) -> Tuple[int, Dict[str, Any], str]:
    """Ejecuta petición HTTP JSON con SSL certifi y contingencia curl.exe en Windows."""
    body_text = json.dumps(payload, ensure_ascii=True) if payload is not None else None
    body_bytes = body_text.encode("utf-8") if body_text is not None else None
    hdrs = {"Accept": "application/json", **headers}
    if body_bytes is not None and "Content-Type" not in hdrs:
        hdrs["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=body_bytes, headers=hdrs, method=method.upper())
    usar_ssl = url.lower().startswith("https://")
    ctx = _crear_ssl_context() if usar_ssl else None

    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw_text = resp.read().decode("utf-8", errors="replace")
            status = int(resp.getcode() or 200)
    except urllib.error.HTTPError as e:
        raw_text = e.read().decode("utf-8", errors="replace") if e.fp else ""
        status = int(e.code)
    except Exception as exc:
        if usar_ssl and sys.platform == "win32" and _es_error_ssl_cert(exc):
            status, raw_text = _http_curl_windows(method, url, hdrs, body_text, timeout)
        else:
            raise

    try:
        parsed = json.loads(raw_text) if raw_text.strip() else {}
        if not isinstance(parsed, dict):
            parsed = {"data": parsed}
    except ValueError:
        parsed = {}
    return status, parsed, raw_text


def _crear_mock_catalogo() -> List[ItemFudoStock]:
    """Catálogo realista local para pruebas offline sin tocar la API de producción."""
    return [
        ItemFudoStock("ingredient", "ing-1", "Harina 000", "Insumos Panadería", "kg", 18.0, 1450.0, 0.0, True),
        ItemFudoStock("ingredient", "ing-2", "Muzzarella", "Lácteos", "kg", 4.5, 9800.0, 0.0, True),
        ItemFudoStock("ingredient", "ing-3", "Tomate perita", "Verdulería", "kg", 12.0, 2100.0, 0.0, True),
        ItemFudoStock("ingredient", "ing-4", "Salsa de tomate", "Almacén", "lts", 2.0, 2400.0, 0.0, True),
        ItemFudoStock("ingredient", "ing-5", "Jamón cocido", "Fiambres", "kg", 0.0, 11200.0, 0.0, True),
        ItemFudoStock("ingredient", "ing-6", "Aceite de girasol", "Almacén", "lts", 9.0, 2600.0, 0.0, True),
        ItemFudoStock("ingredient", "ing-7", "Azúcar", "Almacén", "kg", 10.0, 1200.0, 0.0, False),
        ItemFudoStock("product", "prod-1", "Coca-Cola 1.5L", "Bebidas", "un", 6.0, 2150.0, 4200.0, True),
        ItemFudoStock("product", "prod-2", "Agua mineral 500ml", "Bebidas", "un", 24.0, 580.0, 1500.0, True),
        ItemFudoStock("product", "prod-3", "Cerveza Quilmes 1L", "Bebidas", "un", 3.0, 2400.0, 5200.0, True),
        ItemFudoStock("product", "prod-4", "Vino Malbec 750ml", "Bebidas", "un", 10.0, 4800.0, 12500.0, True),
        ItemFudoStock("product", "prod-5", "Sorrentinos de Jamón y Mozzarella", "Pastas Caseras", "un", 0.0, 3200.0, 9500.0, False),
    ]


def _crear_mock_proveedores() -> List[ProveedorFudo]:
    """Proveedores simulados con saldos de cuenta corriente (negativo en Fudo = deuda)."""
    return [
        ProveedorFudo("prov-1", "Abuelo Francisco", cuit=None, saldo_raw=-120000.0, saldo_deuda=120000.0, telefono="3874123456"),
        ProveedorFudo("prov-2", "Salta Refrescos (Coca-Cola)", cuit="30500001735", saldo_raw=0.0, saldo_deuda=0.0, telefono="3874000222"),
        ProveedorFudo("prov-3", "Verdulería Central", cuit=None, saldo_raw=-45000.0, saldo_deuda=45000.0, telefono="3874555666"),
        ProveedorFudo("prov-4", "Lácteos del Norte", cuit="20111111112", saldo_raw=-82500.0, saldo_deuda=82500.0, telefono="3874777888"),
        ProveedorFudo("prov-5", "Mayorista Norte", cuit=None, saldo_raw=0.0, saldo_deuda=0.0, telefono=""),
    ]


def _normalizar_proveedor_jsonapi(item: Dict[str, Any]) -> Optional[ProveedorFudo]:
    fid = str(item.get("id") or "").strip()
    if not fid:
        return None
    attrs = item.get("attributes") or item
    nombre = str(_extraer_attr(attrs, "name", "nombre", default="") or "").strip()
    if not nombre:
        return None
    cuit_raw = _extraer_attr(attrs, "taxId", "cuit", "identificationNumber", "tax_id", default=None)
    cuit_dig = re.sub(r"\D+", "", str(cuit_raw or ""))
    cuit_val = cuit_dig if len(cuit_dig) == 11 else None
    telefono = str(_extraer_attr(attrs, "phone", "telephone", "telefono", default="") or "").strip()

    # Convención de Fudo (verificada en fudo-balances-pwa):
    # En providerHouseAccountBalance un valor negativo indica deuda a favor del proveedor.
    has_house_bal = "providerHouseAccountBalance" in attrs and attrs["providerHouseAccountBalance"] is not None
    raw_bal = _a_float(
        attrs.get("providerHouseAccountBalance") if has_house_bal else attrs.get("balance", 0.0),
        0.0,
    )
    if raw_bal < 0:
        deuda = round(abs(raw_bal), 2)
    elif raw_bal > 0 and not has_house_bal:
        deuda = round(raw_bal, 2)
    else:
        deuda = 0.0

    return ProveedorFudo(
        fudo_id=fid,
        nombre=nombre,
        cuit=cuit_val,
        saldo_raw=raw_bal,
        saldo_deuda=deuda,
        telefono=telefono,
        raw=item,
    )


def _extraer_fecha_iso(valor: Any) -> str:
    txt = str(valor or "").strip()
    if not txt:
        return ""
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", txt)
    if m:
        return m.group(1)
    m_ar = re.match(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{4})", txt)
    if m_ar:
        d, mo, y = int(m_ar.group(1)), int(m_ar.group(2)), int(m_ar.group(3))
        try:
            return date(y, mo, d).isoformat()
        except ValueError:
            return ""
    return ""


def _normalizar_nro_comp(valor: Any) -> str:
    dig = re.sub(r"\D+", "", str(valor or ""))
    if not dig:
        return ""
    return dig.lstrip("0") or "0"


def _normalizar_prov_cmp(valor: Any) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]+", " ", str(valor or "").lower())).strip()


def _crear_mock_gastos() -> List[GastoFudo]:
    """Gastos simulados para probar conciliación en modo Mock."""
    hoy_iso = date.today().isoformat()
    return [
        GastoFudo("exp-1", hoy_iso, 45000.0, "prov-1", "Abuelo Francisco", "0001-00001234", "Compras y proveedores", "Mock"),
        GastoFudo("exp-2", hoy_iso, 18500.0, "prov-2", "Salta Refrescos (Coca-Cola)", "0002-00005678", "Bebidas", "Mock"),
    ]


def _a_monto_gasto(valor: Any) -> float:
    """Convierte montos numéricos o strings (con coma/punto o signo negativo) a float positivo."""
    if valor is None or isinstance(valor, bool):
        return 0.0
    if isinstance(valor, (int, float)):
        return round(abs(float(valor)), 2)
    s = str(valor).strip().replace("$", "").replace(" ", "")
    if not s:
        return 0.0
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        partes = s.split(",")
        if len(partes) == 2 and len(partes[1]) <= 2:
            s = s.replace(",", ".")
        else:
            s = s.replace(",", "")
    try:
        return round(abs(float(s)), 2)
    except (TypeError, ValueError):
        return 0.0


def _normalizar_gasto_jsonapi(
    item: Dict[str, Any],
    incluidos_map: Optional[Dict[Tuple[str, str], Dict[str, Any]]] = None,
) -> Optional[GastoFudo]:
    fid = str(item.get("id") or "").strip()
    if not fid:
        return None
    attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else item
    rels = item.get("relationships") if isinstance(item.get("relationships"), dict) else {}
    incl = incluidos_map or {}

    fecha_raw = _extraer_attr(
        attrs,
        "date",
        "expenseDate",
        "expense_date",
        "dueDate",
        "due_date",
        "createdAt",
        "created_at",
        "paymentDate",
        "payment_date",
        default="",
    )
    fecha_iso = _extraer_fecha_iso(fecha_raw)
    monto = _a_monto_gasto(
        _extraer_attr(
            attrs,
            "amount",
            "total",
            "totalAmount",
            "total_amount",
            "monto",
            "price",
            "value",
            default=0.0,
        )
    )
    nro = str(
        _extraer_attr(
            attrs,
            "receiptNumber",
            "receipt_number",
            "invoiceNumber",
            "invoice_number",
            "voucherNumber",
            "voucher_number",
            "number",
            "numero",
            default="",
        )
        or ""
    ).strip()
    desc = str(
        _extraer_attr(attrs, "description", "comment", "comments", "detail", "notes", default="") or ""
    ).strip()
    estado = str(
        _extraer_attr(attrs, "status", "state", "paymentStatus", "payment_status", default="") or ""
    ).strip()

    prov_id: Optional[str] = None
    prov_nom = ""
    rel_prov_obj = rels.get("provider")
    rel_prov = rel_prov_obj.get("data") if isinstance(rel_prov_obj, dict) else {}
    if isinstance(rel_prov, dict) and rel_prov.get("id"):
        prov_id = str(rel_prov["id"]).strip()
        p_tipo = str(rel_prov.get("type") or "provider").lower()
        for k_tipo in (p_tipo, "provider", "providers"):
            obj = incl.get((k_tipo, prov_id))
            if obj:
                prov_nom = str((obj.get("attributes") or {}).get("name") or "").strip()
                break
    if not prov_nom:
        prov_nom = str(_extraer_attr(attrs, "providerName", "provider_name", default="") or "").strip()

    cat_nom = ""
    rel_cat_obj = rels.get("expenseCategory") or rels.get("expense-category") or rels.get("expense_category")
    rel_cat = rel_cat_obj.get("data") if isinstance(rel_cat_obj, dict) else {}
    if isinstance(rel_cat, dict) and rel_cat.get("id"):
        cid = str(rel_cat["id"]).strip()
        c_tipo = str(rel_cat.get("type") or "expense-category").lower()
        for k_tipo in (c_tipo, "expense-category", "expensecategory", "expense-categories", "expensecategories"):
            obj = incl.get((k_tipo, cid))
            if obj:
                cat_nom = str((obj.get("attributes") or {}).get("name") or "").strip()
                break

    return GastoFudo(
        fudo_id=fid,
        fecha_iso=fecha_iso,
        monto=monto,
        proveedor_id=prov_id,
        proveedor_nombre=prov_nom,
        numero_comprobante=nro,
        categoria=cat_nom,
        descripcion=desc,
        estado=estado,
        raw=item,
    )


def conciliar_comprobantes_con_fudo(
    locales: List[Dict[str, Any]],
    fudo_gastos: List[GastoFudo],
    *,
    tolerancia_monto: float = 1.0,
    tolerancia_dias: int = 1,
) -> Dict[str, Any]:
    """Cruza comprobantes locales (memoria.db) contra gastos obtenidos de Fudo API.

    Devuelve dict con listas:
      - 'coincidentes': [{'local': ..., 'fudo': GastoFudo, 'motivo': str}, ...]
      - 'posibles_escala': [{'local': ..., 'fudo': GastoFudo, 'factor': float, 'motivo': str}, ...]
      - 'faltantes': [local_dict, ...] (no encontrados en Fudo)
      - 'solo_en_fudo': [GastoFudo, ...] (presentes en Fudo sin par local)
    """
    def _parse_iso(val: str) -> Optional[date]:
        s = _extraer_fecha_iso(val)
        if not s:
            return None
        try:
            return date.fromisoformat(s)
        except ValueError:
            return None

    factores_escala = (10.0, 100.0, 1000.0, 0.1, 0.01, 0.001)
    usados_fudo = set()
    coincidentes: List[Dict[str, Any]] = []
    sin_match: List[Dict[str, Any]] = []

    # Pasada 1: coincidencias exactas
    for loc in locales:
        loc_monto = round(float(loc.get("monto") or 0.0), 2)
        loc_fecha = _parse_iso(loc.get("fecha_iso") or loc.get("fecha") or "")
        loc_nro = _normalizar_nro_comp(loc.get("numero_norm") or loc.get("numero_comprobante") or "")
        loc_prov = _normalizar_prov_cmp(loc.get("proveedor_display") or loc.get("proveedor_nombre") or "")

        mejor_idx: Optional[int] = None
        mejor_puntaje = 0
        mejor_motivo = ""

        for idx, fg in enumerate(fudo_gastos):
            if idx in usados_fudo:
                continue
            diff_monto = abs(loc_monto - fg.monto)
            fg_fecha = _parse_iso(fg.fecha_iso)
            diff_dias = abs((loc_fecha - fg_fecha).days) if (loc_fecha and fg_fecha) else None
            fg_nro = _normalizar_nro_comp(fg.numero_comprobante)
            fg_prov = _normalizar_prov_cmp(fg.proveedor_nombre)

            nro_match = bool(loc_nro and fg_nro and (loc_nro == fg_nro or loc_nro.endswith(fg_nro) or fg_nro.endswith(loc_nro)))
            monto_match = diff_monto <= tolerancia_monto
            fecha_match = diff_dias is not None and diff_dias <= tolerancia_dias
            prov_match = bool(loc_prov and fg_prov and (loc_prov in fg_prov or fg_prov in loc_prov))

            puntaje = 0
            motivo = ""
            if nro_match and monto_match:
                puntaje = 100
                motivo = "número y monto"
            elif nro_match and fecha_match:
                puntaje = 90
                motivo = "número y fecha"
            elif monto_match and fecha_match and prov_match:
                puntaje = 80
                motivo = "proveedor, fecha y monto"
            elif monto_match and fecha_match:
                puntaje = 60
                motivo = "fecha y monto"

            if puntaje > mejor_puntaje:
                mejor_puntaje = puntaje
                mejor_idx = idx
                mejor_motivo = motivo

        if mejor_idx is not None:
            usados_fudo.add(mejor_idx)
            coincidentes.append({
                "local": loc,
                "fudo": fudo_gastos[mejor_idx],
                "motivo": mejor_motivo,
            })
        else:
            sin_match.append(loc)

    # Pasada 2: posibles diferencias de escala (×10 / ×100 / ×1000 o ÷10 / ÷100 / ÷1000)
    posibles_escala: List[Dict[str, Any]] = []
    faltantes: List[Dict[str, Any]] = []

    for loc in sin_match:
        loc_monto = round(float(loc.get("monto") or 0.0), 2)
        loc_fecha = _parse_iso(loc.get("fecha_iso") or loc.get("fecha") or "")
        loc_nro = _normalizar_nro_comp(loc.get("numero_norm") or loc.get("numero_comprobante") or "")
        loc_prov = _normalizar_prov_cmp(loc.get("proveedor_display") or loc.get("proveedor_nombre") or "")

        mejor_idx: Optional[int] = None
        mejor_factor = 1.0
        mejor_clave: Optional[Tuple[int, float]] = None

        if loc_monto > 0:
            for idx, fg in enumerate(fudo_gastos):
                if idx in usados_fudo or fg.monto <= 0:
                    continue
                fg_fecha = _parse_iso(fg.fecha_iso)
                diff_dias = abs((loc_fecha - fg_fecha).days) if (loc_fecha and fg_fecha) else None
                if diff_dias is None or diff_dias > tolerancia_dias:
                    continue

                fg_nro = _normalizar_nro_comp(fg.numero_comprobante)
                fg_prov = _normalizar_prov_cmp(fg.proveedor_nombre)
                nro_match = bool(loc_nro and fg_nro and (loc_nro == fg_nro or loc_nro.endswith(fg_nro) or fg_nro.endswith(loc_nro)))
                prov_match = bool(loc_prov and fg_prov and (loc_prov in fg_prov or fg_prov in loc_prov))
                if not (prov_match or nro_match):
                    continue

                tol_rel = max(tolerancia_monto, fg.monto * 0.01)
                for fac in factores_escala:
                    err = abs(loc_monto * fac - fg.monto)
                    if err <= tol_rel:
                        prioridad = 2 if (prov_match and nro_match) else (1 if prov_match else 0)
                        clave = (-prioridad, err / fg.monto)
                        if mejor_clave is None or clave < mejor_clave:
                            mejor_clave = clave
                            mejor_idx = idx
                            mejor_factor = fac

        if mejor_idx is not None:
            usados_fudo.add(mejor_idx)
            motivo = (
                f"posible escala ×{int(mejor_factor)}"
                if mejor_factor >= 1
                else f"posible escala ÷{int(round(1.0 / mejor_factor))}"
            )
            posibles_escala.append({
                "local": loc,
                "fudo": fudo_gastos[mejor_idx],
                "factor": mejor_factor,
                "motivo": motivo,
            })
        else:
            faltantes.append(loc)

    solo_en_fudo = [fg for idx, fg in enumerate(fudo_gastos) if idx not in usados_fudo]
    return {
        "coincidentes": coincidentes,
        "posibles_escala": posibles_escala,
        "faltantes": faltantes,
        "solo_en_fudo": solo_en_fudo,
    }


def _extraer_attr(attrs: Dict[str, Any], *claves: str, default: Any = None) -> Any:
    for k in claves:
        if k in attrs and attrs[k] is not None:
            return attrs[k]
    return default


def _normalizar_item_jsonapi(
    item: Dict[str, Any],
    fudo_tipo: str,
    categorias_map: Dict[str, str],
) -> Optional[ItemFudoStock]:
    fid = str(item.get("id") or "").strip()
    if not fid:
        return None
    attrs = item.get("attributes") or {}
    rels = item.get("relationships") or {}
    nombre = str(_extraer_attr(attrs, "name", "nombre", default="") or "").strip()
    if not nombre:
        return None

    cat_nombre = ""
    for rel_key in ("productCategory", "product-category", "ingredientCategory", "ingredient-category", "category"):
        rel_data = (rels.get(rel_key) or {}).get("data")
        if isinstance(rel_data, dict) and rel_data.get("id") is not None:
            cat_nombre = categorias_map.get(str(rel_data["id"]), "")
            if cat_nombre:
                break
    if not cat_nombre:
        cat_nombre = str(_extraer_attr(attrs, "categoryName", "category", default="") or "")

    unidad_raw = _extraer_attr(attrs, "unit", "unity", "measurementUnit", "unidad", default="un")
    if isinstance(unidad_raw, dict):
        unidad = str(unidad_raw.get("abbreviation") or unidad_raw.get("name") or "un")
    else:
        unidad = str(unidad_raw or "un").strip()

    stock = _a_float(_extraer_attr(attrs, "stock", "stockLevel", "quantity", default=0.0), 0.0)
    costo = _a_float(_extraer_attr(attrs, "cost", "unitCost", "costo", default=0.0), 0.0)
    precio = _a_float(_extraer_attr(attrs, "price", "salePrice", "precio", default=0.0), 0.0)
    control = _a_bool(_extraer_attr(attrs, "stockControl", "stock_control", "enableStockControl", "trackStock"), False)
    activo = _a_bool(_extraer_attr(attrs, "active", "enabled"), True)

    return ItemFudoStock(
        fudo_tipo=fudo_tipo,
        fudo_id=fid,
        nombre=nombre,
        categoria=cat_nombre,
        unidad=unidad,
        stock_actual=stock,
        costo_actual=costo,
        precio_venta=precio,
        control_stock=control,
        activo=activo,
        raw=item,
    )


def actualizar_env_fudo(env_path: Path, valores: Dict[str, Optional[str]]) -> None:
    """Actualiza solo las claves FUDO_* en .env preservando el resto del archivo."""
    env_path = Path(env_path)
    claves_objetivo = {k.strip(): v for k, v in valores.items() if k.strip().startswith("FUDO_")}
    if not claves_objetivo:
        return

    lineas: List[str] = []
    if env_path.exists():
        lineas = env_path.read_text(encoding="utf-8", errors="replace").splitlines()

    encontradas = set()
    nuevas_lineas: List[str] = []
    for linea in lineas:
        m = re.match(r"^\s*([A-Z0-9_]+)\s*=", linea)
        if m and m.group(1) in claves_objetivo:
            clave = m.group(1)
            encontradas.add(clave)
            val = claves_objetivo[clave]
            if val is None:
                nuevas_lineas.append(linea)
            else:
                nuevas_lineas.append(f"{clave}={val}")
        else:
            nuevas_lineas.append(linea)

    pendientes = [k for k, v in claves_objetivo.items() if k not in encontradas and v is not None]
    if pendientes:
        if nuevas_lineas and nuevas_lineas[-1].strip() != "":
            nuevas_lineas.append("")
        if not any("API pública de Fudo" in l for l in nuevas_lineas):
            nuevas_lineas.append("# API pública de Fudo POS (Stock e Inventario)")
        for k in pendientes:
            nuevas_lineas.append(f"{k}={claves_objetivo[k]}")

    env_path.write_text("\n".join(nuevas_lineas) + "\n", encoding="utf-8")


class ClienteFudoAPI:
    """Cliente autenticado JWT para consultar y ajustar inventario en Fudo POS."""

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        api_secret: Optional[str] = None,
        auth_url: Optional[str] = None,
        api_url: Optional[str] = None,
        mock_mode: Optional[bool] = None,
        timeout: int = 25,
    ):
        self.api_key = (Config.fudo_api_key if api_key is None else api_key).strip()
        self.api_secret = (Config.fudo_api_secret if api_secret is None else api_secret).strip()
        self.auth_url = (Config.fudo_auth_url if auth_url is None else auth_url).strip() or "https://auth.fu.do/api"
        self.api_url = ((Config.fudo_api_url if api_url is None else api_url).strip() or "https://api.fu.do/v1alpha1").rstrip("/")
        self.mock_mode = Config.fudo_mock_mode if mock_mode is None else bool(mock_mode)
        self.timeout = max(5, int(timeout))

        self._token: Optional[str] = None
        self._token_exp: float = 0.0
        self._cred_sig: str = ""
        self._mock_items: List[ItemFudoStock] = _crear_mock_catalogo()
        self._mock_proveedores: List[ProveedorFudo] = _crear_mock_proveedores()
        self._mock_gastos: List[GastoFudo] = _crear_mock_gastos()
        self.ultimo_diag_gastos: Dict[str, Any] = {}

    @property
    def tiene_credenciales(self) -> bool:
        return clave_valida(self.api_key) and clave_valida(self.api_secret)

    @property
    def esta_configurado(self) -> bool:
        return self.mock_mode or self.tiene_credenciales

    def actualizar_config(
        self,
        *,
        api_key: Optional[str] = None,
        api_secret: Optional[str] = None,
        auth_url: Optional[str] = None,
        api_url: Optional[str] = None,
        mock_mode: Optional[bool] = None,
    ) -> None:
        if api_key is not None:
            self.api_key = api_key.strip()
        if api_secret is not None:
            self.api_secret = api_secret.strip()
        if auth_url is not None:
            self.auth_url = auth_url.strip() or "https://auth.fu.do/api"
        if api_url is not None:
            self.api_url = (api_url.strip() or "https://api.fu.do/v1alpha1").rstrip("/")
        if mock_mode is not None:
            self.mock_mode = bool(mock_mode)
        self._token = None
        self._token_exp = 0.0
        self._cred_sig = ""

    def _firma_credenciales(self) -> str:
        return f"{len(self.api_key)}:{self.api_key[:3]}:{len(self.api_secret)}:{self.auth_url}:{self.api_url}"

    def obtener_token(self, *, forzar: bool = False) -> str:
        if self.mock_mode:
            return "mock_jwt_fudo_token"
        if not self.tiene_credenciales:
            raise RuntimeError("Faltan FUDO_API_KEY o FUDO_API_SECRET válidos.")

        ahora = time.time()
        firma = self._firma_credenciales()
        if not forzar and self._token and self._cred_sig == firma and self._token_exp > ahora + 60:
            return self._token

        status, data, raw = _request_json(
            "POST",
            self.auth_url,
            headers={},
            payload={"apiKey": self.api_key, "apiSecret": self.api_secret},
            timeout=self.timeout,
        )
        if status < 200 or status >= 300:
            raise RuntimeError(f"Error de autenticación Fudo (HTTP {status}): {raw[:200]}")
        token = str(data.get("token") or "").strip()
        if not token:
            raise RuntimeError("Fudo no devolvió un token JWT válido.")
        exp_raw = data.get("exp")
        self._token = token
        self._token_exp = float(exp_raw) if isinstance(exp_raw, (int, float)) else (ahora + 3600)
        self._cred_sig = firma
        return token

    def _headers_auth(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.obtener_token()}"}

    def _get_paginado(self, path: str, *, page_size: int = 250, max_paginas: int = 10) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Consulta un endpoint JSON:API paginado devolviendo (data_items, included_items)."""
        headers = self._headers_auth()
        todos_data: List[Dict[str, Any]] = []
        todos_incl: List[Dict[str, Any]] = []
        sep = "&" if "?" in path else "?"
        base_url = f"{self.api_url}/{path.lstrip('/')}{sep}page[size]={page_size}"
        url_actual: Optional[str] = base_url

        for page_idx in range(1, max_paginas + 1):
            if not url_actual:
                break
            status, payload, raw = _request_json("GET", url_actual, headers=headers, timeout=self.timeout)
            if status == 401:
                # Reintentar una vez renovando JWT
                headers = {"Authorization": f"Bearer {self.obtener_token(forzar=True)}"}
                status, payload, raw = _request_json("GET", url_actual, headers=headers, timeout=self.timeout)
            if status < 200 or status >= 300:
                raise RuntimeError(f"Fudo API GET {path} devolvió HTTP {status}: {raw[:200]}")

            data = payload.get("data") or []
            page_count = 0
            if isinstance(data, dict):
                todos_data.append(data)
                page_count = 1
            elif isinstance(data, list):
                page_items = [d for d in data if isinstance(d, dict)]
                todos_data.extend(page_items)
                page_count = len(page_items)

            incl = payload.get("included") or []
            if isinstance(incl, list):
                todos_incl.extend(i for i in incl if isinstance(i, dict))

            next_link = (payload.get("links") or {}).get("next")
            if isinstance(next_link, str) and next_link.strip():
                url_actual = next_link.strip()
                if url_actual.startswith("/"):
                    parsed = urllib.parse.urlparse(self.api_url)
                    url_actual = f"{parsed.scheme}://{parsed.netloc}{url_actual}"
            elif page_count >= page_size and page_idx < max_paginas:
                url_actual = f"{base_url}&page[number]={page_idx + 1}"
            else:
                break

        return todos_data, todos_incl

    def probar_conexion(self) -> ResultadoConexionFudo:
        if self.mock_mode:
            cats = self.listar_categorias_producto()
            return ResultadoConexionFudo(
                ok=True,
                modo="mock",
                mensaje=f"Modo Mock / Demo activo ({len(self._mock_items)} ítems simulados, sin red).",
                categorias_count=len(cats),
            )
        if not self.tiene_credenciales:
            return ResultadoConexionFudo(
                ok=False,
                modo="sin_credenciales",
                mensaje="Faltan FUDO_API_KEY / FUDO_API_SECRET en .env o activá el Modo Mock.",
            )
        try:
            cats = self.listar_categorias_producto()
            return ResultadoConexionFudo(
                ok=True,
                modo="real",
                mensaje=f"Conexión exitosa con Fudo API ({len(cats)} categorías de producto detectadas).",
                categorias_count=len(cats),
            )
        except Exception as exc:
            return ResultadoConexionFudo(
                ok=False,
                modo="error",
                mensaje=f"No se pudo conectar con Fudo API: {exc}",
            )

    def listar_categorias_producto(self) -> Dict[str, str]:
        if self.mock_mode:
            cats = sorted({i.categoria for i in self._mock_items if i.fudo_tipo == "product" and i.categoria})
            return {f"cat-{idx + 1}": nom for idx, nom in enumerate(cats)}
        data, _ = self._get_paginado("product-categories", page_size=250)
        res: Dict[str, str] = {}
        for c in data:
            cid = str(c.get("id") or "").strip()
            nom = str((c.get("attributes") or {}).get("name") or "").strip()
            if cid and nom:
                res[cid] = nom
        return res

    def listar_productos(
        self,
        *,
        solo_con_stock: bool = False,
        categorias_map: Optional[Dict[str, str]] = None,
    ) -> List[ItemFudoStock]:
        if self.mock_mode:
            items = [i for i in self._mock_items if i.fudo_tipo == "product"]
            return [i for i in items if i.control_stock] if solo_con_stock else list(items)

        cats = categorias_map if categorias_map is not None else self.listar_categorias_producto()
        data, incl = self._get_paginado("products?include=productCategory", page_size=500)
        for obj in incl:
            if str(obj.get("type") or "").lower() in ("product-category", "productcategory", "productcategories"):
                oid = str(obj.get("id") or "").strip()
                onom = str((obj.get("attributes") or {}).get("name") or "").strip()
                if oid and onom:
                    cats[oid] = onom

        items: List[ItemFudoStock] = []
        for raw in data:
            norm = _normalizar_item_jsonapi(raw, "product", cats)
            if norm is None:
                continue
            if solo_con_stock and not norm.control_stock:
                continue
            items.append(norm)
        return items

    def listar_ingredientes(self, *, solo_con_stock: bool = False) -> List[ItemFudoStock]:
        if self.mock_mode:
            items = [i for i in self._mock_items if i.fudo_tipo == "ingredient"]
            return [i for i in items if i.control_stock] if solo_con_stock else list(items)

        data, incl = self._get_paginado("ingredients", page_size=500)
        cats: Dict[str, str] = {}
        for obj in incl:
            oid = str(obj.get("id") or "").strip()
            onom = str((obj.get("attributes") or {}).get("name") or "").strip()
            if oid and onom:
                cats[oid] = onom

        items: List[ItemFudoStock] = []
        for raw in data:
            norm = _normalizar_item_jsonapi(raw, "ingredient", cats)
            if norm is None:
                continue
            if solo_con_stock and not norm.control_stock:
                continue
            items.append(norm)
        return items

    def listar_proveedores(self) -> List[ProveedorFudo]:
        """Lista proveedores de Fudo con nombre oficial, CUIT (si figura) y saldo de cuenta corriente."""
        if self.mock_mode:
            return list(self._mock_proveedores)
        data, _ = self._get_paginado("providers", page_size=250)
        res: List[ProveedorFudo] = []
        for raw in data:
            p = _normalizar_proveedor_jsonapi(raw)
            if p is not None:
                res.append(p)
        return res

    def listar_gastos(
        self,
        *,
        desde_iso: Optional[str] = None,
        hasta_iso: Optional[str] = None,
        dias_atras_max: int = 30,
        max_paginas: int = 20,
    ) -> List[GastoFudo]:
        """Lista gastos / comprobantes cargados en Fudo (por defecto, últimos 30 días como máximo)."""
        from datetime import timedelta

        limite_30d = (date.today() - timedelta(days=max(1, int(dias_atras_max)))).isoformat()
        if not desde_iso or desde_iso < limite_30d:
            desde_iso = limite_30d
        if not hasta_iso:
            hasta_iso = date.today().isoformat()

        if self.mock_mode:
            res_mock = list(self._mock_gastos)
            res_mock = [g for g in res_mock if not g.fecha_iso or g.fecha_iso >= desde_iso]
            res_mock = [g for g in res_mock if not g.fecha_iso or g.fecha_iso <= hasta_iso]
            self.ultimo_diag_gastos = {
                "ruta_usada": "mock",
                "total_crudos": len(res_mock),
                "total_filtrados": len(res_mock),
                "con_atributos": len(res_mock),
                "con_fecha": sum(1 for g in res_mock if g.fecha_iso),
                "con_monto": sum(1 for g in res_mock if g.monto > 0),
                "con_proveedor": sum(1 for g in res_mock if g.proveedor_nombre),
                "con_numero": sum(1 for g in res_mock if g.numero_comprobante),
                "intentos": [("mock", f"ok:{len(res_mock)}")],
                "muestra_raw": [],
            }
            return res_mock

        # Fudo devuelve solo IDs en /expenses si no se piden los atributos con fields[...]
        f_exp_singular = (
            "fields[expense]=amount,date,dueDate,description,status,receiptNumber,createdAt,provider,expenseCategory"
            "&fields[provider]=name&fields[expenseCategory]=name"
        )
        f_exp_solo_attrs = (
            "fields[expense]=amount,date,dueDate,description,status,receiptNumber"
            "&fields[provider]=name&fields[expenseCategory]=name"
        )
        f_exp_min = (
            "fields[expense]=amount,date,description,status,receiptNumber"
        )
        f_exp_plural = (
            "fields[expenses]=amount,date,dueDate,description,status,receiptNumber,createdAt,provider,expenseCategory"
            "&fields[providers]=name&fields[expenseCategories]=name"
        )
        f_exp_plural_solo = (
            "fields[expenses]=amount,date,dueDate,description,status,receiptNumber"
        )
        f_exp_snake = (
            "fields[expense]=amount,date,due_date,description,status,receipt_number,created_at"
        )

        base = "expenses?include=provider,expenseCategory"
        filtro_fecha = f"filter[date]=and(gte.{desde_iso},lte.{hasta_iso})"
        candidatos: List[str] = [
            f"{base}&{f_exp_singular}&{filtro_fecha}&sort=-date",
            f"{base}&{f_exp_singular}&{filtro_fecha}",
            f"{base}&{f_exp_solo_attrs}&{filtro_fecha}",
            f"{base}&{f_exp_min}&{filtro_fecha}",
            f"{base}&{f_exp_plural}&{filtro_fecha}",
            f"{base}&{f_exp_plural_solo}&{filtro_fecha}",
            f"{base}&{f_exp_snake}&{filtro_fecha}",
            f"{base}&{f_exp_singular}&sort=-date",
            f"{base}&{f_exp_solo_attrs}",
            f"{base}&{f_exp_min}",
            f"{base}&{f_exp_plural_solo}",
            f"{base}&{filtro_fecha}&sort=-date",
            f"{base}&{filtro_fecha}",
            f"{base}&sort=-date",
            base,
        ]

        data: List[Dict[str, Any]] = []
        incl: List[Dict[str, Any]] = []
        ruta_usada = ""
        fallback: Optional[Tuple[str, List[Dict[str, Any]], List[Dict[str, Any]]]] = None
        intentos: List[Tuple[str, str]] = []
        ultimo_err: Optional[Exception] = None

        for ruta in candidatos:
            try:
                cur_data, cur_incl = self._get_paginado(
                    ruta,
                    page_size=250,
                    max_paginas=max_paginas,
                )
                ultimo_err = None
                if not cur_data:
                    intentos.append((ruta, "ok:0"))
                    ruta_usada = ruta
                    data, incl = cur_data, cur_incl
                    break

                # Verificar si los registros realmente vinieron con atributos útiles
                tiene_attrs_utiles = False
                for raw_item in cur_data[:10]:
                    attrs_item = raw_item.get("attributes") if isinstance(raw_item.get("attributes"), dict) else {}
                    if attrs_item:
                        g_probe = _normalizar_gasto_jsonapi(raw_item)
                        if g_probe and (g_probe.fecha_iso or g_probe.monto > 0):
                            tiene_attrs_utiles = True
                            break

                if tiene_attrs_utiles:
                    intentos.append((ruta, f"ok:{len(cur_data)} (con atributos)"))
                    ruta_usada = ruta
                    data, incl = cur_data, cur_incl
                    break

                intentos.append((ruta, f"ok:{len(cur_data)} (sin fecha/monto)"))
                if fallback is None:
                    fallback = (ruta, cur_data, cur_incl)
            except Exception as exc:
                ultimo_err = exc
                msg = str(exc)
                # Reintentar variante de query ante HTTP 400/422 (parámetro no soportado)
                if "HTTP 400" in msg or "HTTP 422" in msg:
                    code_tag = "HTTP 400" if "HTTP 400" in msg else "HTTP 422"
                    intentos.append((ruta, code_tag))
                    continue
                raise

        if not data and fallback is not None:
            ruta_usada, data, incl = fallback
        elif not data and not ruta_usada and ultimo_err is not None:
            raise ultimo_err

        incl_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for obj in incl:
            oid = str(obj.get("id") or "").strip()
            otipo = str(obj.get("type") or "").strip().lower()
            if oid and otipo:
                incl_map[(otipo, oid)] = obj

        gastos: List[GastoFudo] = []
        con_attrs = 0
        for raw in data:
            if isinstance(raw.get("attributes"), dict) and raw.get("attributes"):
                con_attrs += 1
            g = _normalizar_gasto_jsonapi(raw, incl_map)
            if g is None:
                continue
            if desde_iso and g.fecha_iso and g.fecha_iso < desde_iso:
                continue
            if hasta_iso and g.fecha_iso and g.fecha_iso > hasta_iso:
                continue
            gastos.append(g)

        # Contingencia: si faltan nombres de proveedor pero hay IDs, completar desde /providers
        if any(g.proveedor_id and not g.proveedor_nombre for g in gastos):
            try:
                provs_map = {p.fudo_id: p.nombre for p in self.listar_proveedores()}
                for g in gastos:
                    if g.proveedor_id and not g.proveedor_nombre:
                        g.proveedor_nombre = provs_map.get(g.proveedor_id, "")
            except Exception:
                pass

        self.ultimo_diag_gastos = {
            "ruta_usada": ruta_usada,
            "total_crudos": len(data),
            "total_filtrados": len(gastos),
            "con_atributos": con_attrs,
            "con_fecha": sum(1 for g in gastos if g.fecha_iso),
            "con_monto": sum(1 for g in gastos if g.monto > 0),
            "con_proveedor": sum(1 for g in gastos if g.proveedor_nombre),
            "con_numero": sum(1 for g in gastos if g.numero_comprobante),
            "intentos": intentos,
            "muestra_raw": data[:2],
        }
        return gastos

    def listar_inventario_completo(self, *, solo_con_stock: bool = False) -> Tuple[List[ItemFudoStock], List[str]]:
        """Trae ingredientes y productos de Fudo; devuelve (items, advertencias)."""
        advertencias: List[str] = []
        items: List[ItemFudoStock] = []

        try:
            items.extend(self.listar_ingredientes(solo_con_stock=solo_con_stock))
        except Exception as exc:
            advertencias.append(f"Ingredientes no disponibles: {exc}")

        try:
            cats = self.listar_categorias_producto()
            items.extend(self.listar_productos(solo_con_stock=solo_con_stock, categorias_map=cats))
        except Exception as exc:
            advertencias.append(f"Productos no disponibles: {exc}")

        if not items and advertencias:
            raise RuntimeError(" | ".join(advertencias))
        return items, advertencias

    def actualizar_item_stock(
        self,
        fudo_tipo: str,
        fudo_id: str,
        *,
        stock: Optional[float] = None,
        costo: Optional[float] = None,
        stock_control: Optional[bool] = None,
    ) -> ResultadoPatchFudo:
        """Envía PATCH JSON:API a /ingredients/{id} o /products/{id} (o simula en Modo Mock)."""
        tipo = "ingredient" if fudo_tipo == "ingredient" else "product"
        jsonapi_type = "Ingredient" if tipo == "ingredient" else "Product"
        endpoint_seg = "ingredients" if tipo == "ingredient" else "products"
        attrs: Dict[str, Any] = {}
        if stock is not None:
            attrs["stock"] = round(float(stock), 4)
        if costo is not None:
            attrs["cost"] = round(float(costo), 2)
        if stock_control is not None:
            attrs["stockControl"] = bool(stock_control)

        if not attrs:
            return ResultadoPatchFudo(
                ok=False,
                fudo_tipo=tipo,
                fudo_id=str(fudo_id),
                estado="error_api",
                mensaje="No hay atributos para actualizar.",
            )

        if self.mock_mode:
            encontrado = next(
                (i for i in self._mock_items if i.fudo_tipo == tipo and i.fudo_id == str(fudo_id)),
                None,
            )
            if encontrado:
                if stock is not None:
                    encontrado.stock_actual = round(float(stock), 4)
                if costo is not None:
                    encontrado.costo_actual = round(float(costo), 2)
                if stock_control is not None:
                    encontrado.control_stock = bool(stock_control)
            return ResultadoPatchFudo(
                ok=True,
                fudo_tipo=tipo,
                fudo_id=str(fudo_id),
                estado="simulado_mock",
                http_status=200,
                mensaje=f"Actualización simulada en Modo Mock ({datetime.now().strftime('%H:%M:%S')}).",
                respuesta={"data": {"type": jsonapi_type, "id": str(fudo_id), "attributes": attrs}},
            )

        if not self.tiene_credenciales:
            return ResultadoPatchFudo(
                ok=False,
                fudo_tipo=tipo,
                fudo_id=str(fudo_id),
                estado="error_permiso",
                sin_permiso_escritura=True,
                mensaje="Sin credenciales de Fudo API configuradas.",
            )

        url = f"{self.api_url}/{endpoint_seg}/{urllib.parse.quote(str(fudo_id))}"
        body = {
            "data": {
                "type": jsonapi_type,
                "id": str(fudo_id),
                "attributes": attrs,
            }
        }
        try:
            intentos_headers = [
                {
                    **self._headers_auth(),
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                {
                    **self._headers_auth(),
                    "Content-Type": "application/vnd.api+json",
                    "Accept": "application/vnd.api+json, application/json",
                },
            ]
            status, parsed, raw = 0, {}, ""
            ct_usado = intentos_headers[0]["Content-Type"]
            for idx, headers in enumerate(intentos_headers):
                ct_usado = headers["Content-Type"]
                status, parsed, raw = _request_json(
                    "PATCH", url, headers=headers, payload=body, timeout=self.timeout
                )
                if 200 <= status < 300:
                    return ResultadoPatchFudo(
                        ok=True,
                        fudo_tipo=tipo,
                        fudo_id=str(fudo_id),
                        estado="aplicado_api",
                        http_status=status,
                        mensaje="Actualizado correctamente en Fudo.",
                        respuesta=parsed,
                    )
                raw_low = (raw or "").lower()
                reintentar_ct = (
                    idx == 0
                    and (
                        status == 415
                        or (
                            status == 400
                            and (
                                "missing required keys: data" in raw_low
                                or "unsupported media" in raw_low
                                or "content-type" in raw_low
                            )
                        )
                    )
                )
                if not reintentar_ct:
                    break
            sin_perm = _es_error_permiso_escritura(status)
            return ResultadoPatchFudo(
                ok=False,
                fudo_tipo=tipo,
                fudo_id=str(fudo_id),
                estado="error_permiso" if sin_perm else "error_api",
                sin_permiso_escritura=sin_perm,
                http_status=status,
                mensaje=(
                    f"Fudo no permitió escritura (HTTP {status}). Usá la exportación CSV/Excel."
                    if sin_perm
                    else f"Fudo API devolvió HTTP {status} (Content-Type: {ct_usado}): {raw[:220]}"
                ),
                respuesta=parsed,
            )
        except Exception as exc:
            return ResultadoPatchFudo(
                ok=False,
                fudo_tipo=tipo,
                fudo_id=str(fudo_id),
                estado="error_api",
                mensaje=f"Error de red al actualizar Fudo: {exc}",
            )
