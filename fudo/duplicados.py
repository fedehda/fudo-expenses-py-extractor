"""Detector de duplicados exactos (hash/fiscal) y probables (proveedor + fecha cercana + monto similar)."""
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Optional

from .memoria import Memoria
from .validaciones import formatear_fecha_fudo, normalizar_texto, parsear_fecha, solo_digitos


@dataclass
class InfoDuplicado:
    nivel: str            # "EXACTO_HASH", "EXACTO_FISCAL", "PROBABLE_BD", "PROBABLE_LOTE"
    origen: str           # "memoria" o "lote"
    archivo_previo: str
    fecha_previa: Optional[str] = None
    monto_previo: Optional[float] = None
    numero_previo: Optional[str] = None
    proveedor_previo: Optional[str] = None
    motivo: str = ""


def _mismo_numero_valido(n1: str, n2: str) -> bool:
    if not n1 or not n2:
        return False
    return n1.strip() == n2.strip()


def verificar_duplicado_en_lote_exacto(
    hash_sha256: str,
    cuit: Optional[str],
    tipo: Optional[str],
    numero_norm: str,
    registros_lote: Iterable[Dict[str, Any]],
) -> Optional[InfoDuplicado]:
    """Detecta duplicado exacto por hash o por clave fiscal dentro del mismo lote en curso."""
    d_cuit = solo_digitos(cuit)
    num_valido = bool(numero_norm and ("-" in numero_norm or len(solo_digitos(numero_norm)) >= 4))
    for reg in registros_lote or ():
        if reg.get("hash") == hash_sha256:
            arch = reg.get("archivo") or ""
            return InfoDuplicado(
                nivel="EXACTO_HASH",
                origen="lote",
                archivo_previo=arch,
                fecha_previa=reg.get("fecha"),
                monto_previo=reg.get("monto"),
                numero_previo=reg.get("numero_norm"),
                proveedor_previo=reg.get("proveedor_nombre"),
                motivo=f"Archivo duplicado dentro del mismo lote (original: {arch})",
            )
        if (
            len(d_cuit) == 11
            and num_valido
            and solo_digitos(reg.get("cuit")) == d_cuit
            and (reg.get("tipo") or "") == (tipo or "")
            and _mismo_numero_valido(reg.get("numero_norm") or "", numero_norm)
        ):
            arch = reg.get("archivo") or ""
            return InfoDuplicado(
                nivel="EXACTO_FISCAL",
                origen="lote",
                archivo_previo=arch,
                fecha_previa=reg.get("fecha"),
                monto_previo=reg.get("monto"),
                numero_previo=reg.get("numero_norm"),
                proveedor_previo=reg.get("proveedor_nombre"),
                motivo=f"Factura duplicada en el mismo lote ({arch}: CUIT {d_cuit} {tipo} {numero_norm})",
            )
    return None


def verificar_duplicado_probable(
    *,
    memoria: Memoria,
    registros_lote: Iterable[Dict[str, Any]],
    hash_actual: str,
    proveedor_id: Optional[int],
    proveedor_nombre: Optional[str],
    fecha_iso: Optional[str],
    monto: float,
    numero_norm: str = "",
    tol_abs: float = 10.0,
    tol_pct: float = 1.0,
    ventana_dias: int = 1,
) -> Optional[InfoDuplicado]:
    """Busca posibles duplicados en el lote actual y luego en memoria.db.

    Regla inteligente: si ambos comprobantes tienen número válido y distinto,
    NO se marca como duplicado probable (dos facturas consecutivas por igual monto).
    """
    if monto is None or monto <= 0 or not fecha_iso:
        return None
    f_act = parsear_fecha(fecha_iso)
    if not f_act:
        return None
    prov_clean = (proveedor_nombre or "").strip()
    if not proveedor_id and (not prov_clean or prov_clean == "Sin identificar"):
        return None

    prov_norm = normalizar_texto(prov_clean)
    tol_monto = max(float(tol_abs), abs(float(monto)) * float(tol_pct) / 100.0)
    num_act = (numero_norm or "").strip()

    # 1. Revisar en el lote actual primero (dos fotos distintas sacadas el mismo día)
    for reg in registros_lote or ():
        if reg.get("hash") == hash_actual:
            continue
        r_monto = float(reg.get("monto") or 0.0)
        if abs(r_monto - float(monto)) > tol_monto:
            continue

        r_f = parsear_fecha(reg.get("fecha_iso") or reg.get("fecha"))
        if not r_f or abs((f_act - r_f).days) > max(0, int(ventana_dias)):
            continue

        mismo_prov = False
        if proveedor_id is not None and reg.get("proveedor_id") == proveedor_id:
            mismo_prov = True
        elif prov_norm and normalizar_texto(reg.get("proveedor_nombre")) == prov_norm:
            mismo_prov = True
        if not mismo_prov:
            continue

        r_num = (reg.get("numero_norm") or "").strip()
        if r_num and num_act and r_num != num_act:
            continue

        arch = reg.get("archivo") or "(lote actual)"
        f_prev = formatear_fecha_fudo(r_f)
        return InfoDuplicado(
            nivel="PROBABLE_LOTE",
            origen="lote",
            archivo_previo=arch,
            fecha_previa=f_prev,
            monto_previo=r_monto,
            numero_previo=reg.get("numero_comprobante") or r_num,
            proveedor_previo=reg.get("proveedor_nombre") or prov_clean,
            motivo=(
                f"Posible duplicado en el mismo lote: '{arch}' "
                f"({prov_clean}, {f_prev}, ${r_monto:,.2f})"
            ),
        )

    # 2. Revisar en memoria.db (lotes anteriores)
    coincidencias_bd = memoria.buscar_duplicados_probables(
        proveedor_id=proveedor_id,
        proveedor_nombre=prov_clean,
        fecha_iso=f_act.isoformat(),
        monto=monto,
        numero_norm=num_act,
        tol_abs=tol_abs,
        tol_pct=tol_pct,
        ventana_dias=ventana_dias,
        excluir_hash=hash_actual,
    )
    if coincidencias_bd:
        comp = coincidencias_bd[0]
        arch = comp.get("archivo") or "(historial)"
        f_prev = formatear_fecha_fudo(comp.get("fecha_iso") or comp.get("fecha"))
        m_prev = float(comp.get("monto") or 0.0)
        p_prev = comp.get("proveedor_display") or prov_clean
        return InfoDuplicado(
            nivel="PROBABLE_BD",
            origen="memoria",
            archivo_previo=arch,
            fecha_previa=f_prev,
            monto_previo=m_prev,
            numero_previo=comp.get("numero_norm") or "",
            proveedor_previo=p_prev,
            motivo=(
                f"Posible duplicado ya cargado: '{arch}' "
                f"({p_prev}, {f_prev}, ${m_prev:,.2f})"
            ),
        )

    return None
