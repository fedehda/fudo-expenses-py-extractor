"""Motor puro de conciliación de stock, mapeo de artículos, costos y exportación Excel/CSV."""
import csv
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .precios import normalizar_producto


@dataclass
class SugerenciaMapeo:
    producto_normalizado: str
    nombre_factura: str
    fudo_tipo: str
    fudo_id: str
    fudo_nombre: str
    unidad_fudo: str
    puntaje: float


@dataclass
class PreviewAjusteCompra:
    articulo_id: int
    fecha: str
    proveedor_nombre: str
    producto_factura: str
    producto_normalizado: str
    fudo_tipo: str
    fudo_id: str
    fudo_nombre: str
    unidad_fudo: str
    cantidad_compra: float
    factor_conversion: float
    delta_fudo: float
    stock_actual: float
    stock_nuevo: float
    costo_actual: float
    costo_compra_unit_fudo: float
    metodo_costo: str          # "ultimo_costo" | "promedio_ponderado" | "mantener"
    costo_nuevo: float
    importe_total: float
    comprobante_hash: str


def _similitud_nombre(a_norm: str, b_norm: str) -> float:
    if not a_norm or not b_norm:
        return 0.0
    if a_norm == b_norm:
        return 1.0
    if a_norm in b_norm or b_norm in a_norm:
        ratio_len = min(len(a_norm), len(b_norm)) / max(len(a_norm), len(b_norm))
        return round(0.72 + 0.25 * ratio_len, 3)
    ta = set(a_norm.split())
    tb = set(b_norm.split())
    jaccard = (len(ta & tb) / len(ta | tb)) if (ta and tb) else 0.0
    seq = SequenceMatcher(None, a_norm, b_norm).ratio()
    return round(max(seq, 0.55 * jaccard + 0.45 * seq), 3)


def sugerir_mapeos_fudo(
    productos_factura: Iterable[Dict[str, Any]],
    items_fudo: Iterable[Dict[str, Any]],
    *,
    umbral: float = 0.55,
) -> List[SugerenciaMapeo]:
    """Sugiere el ítem Fudo más parecido para cada artículo normalizado de facturas."""
    lista_fudo = list(items_fudo)
    fudo_norm = [
        (it, normalizar_producto(it.get("nombre", "")))
        for it in lista_fudo
        if it.get("nombre")
    ]
    sugerencias: List[SugerenciaMapeo] = []
    vistos = set()

    for pf in productos_factura:
        pn = normalizar_producto(pf.get("producto_normalizado") or pf.get("nombre_mostrar") or "")
        if not pn or pn in vistos:
            continue
        vistos.add(pn)

        mejor_score = 0.0
        mejor_it: Optional[Dict[str, Any]] = None
        for it, fn in fudo_norm:
            score = _similitud_nombre(pn, fn)
            if it.get("control_stock"):
                score = min(1.0, score + 0.03)
            if it.get("fudo_tipo") == "ingredient":
                score = min(1.0, score + 0.01)
            if score > mejor_score:
                mejor_score = score
                mejor_it = it

        if mejor_it is not None and mejor_score >= umbral:
            sugerencias.append(
                SugerenciaMapeo(
                    producto_normalizado=pn,
                    nombre_factura=str(pf.get("nombre_mostrar") or pn),
                    fudo_tipo=str(mejor_it.get("fudo_tipo") or "ingredient"),
                    fudo_id=str(mejor_it.get("fudo_id") or ""),
                    fudo_nombre=str(mejor_it.get("nombre") or ""),
                    unidad_fudo=str(mejor_it.get("unidad") or "un"),
                    puntaje=round(mejor_score, 3),
                )
            )

    sugerencias.sort(key=lambda s: s.puntaje, reverse=True)
    return sugerencias


def calcular_conversion_compra(
    cantidad_compra: Optional[float],
    importe_total_con_imp: Optional[float],
    precio_unitario_compra: Optional[float],
    factor_conversion: float = 1.0,
) -> Tuple[float, float]:
    """Devuelve (cantidad_fudo, costo_unitario_fudo) aplicando factor_conversion (ej. 1 pack = 6 un)."""
    factor = float(factor_conversion or 1.0)
    if factor <= 0:
        factor = 1.0
    cant_base = float(cantidad_compra) if (cantidad_compra is not None and cantidad_compra > 0) else 1.0
    cant_fudo = round(cant_base * factor, 4)

    if importe_total_con_imp is not None and importe_total_con_imp > 0 and cant_fudo > 0:
        costo_unit_fudo = round(float(importe_total_con_imp) / cant_fudo, 2)
    elif precio_unitario_compra is not None and precio_unitario_compra > 0:
        costo_unit_fudo = round(float(precio_unitario_compra) / factor, 2)
    else:
        costo_unit_fudo = 0.0
    return cant_fudo, costo_unit_fudo


def calcular_costo_propuesto(
    stock_actual: float,
    costo_actual: float,
    cant_ingreso: float,
    costo_ingreso: float,
    metodo: str = "ultimo_costo",
) -> float:
    """Calcula el nuevo costo unitario para Fudo según el método elegido."""
    m = (metodo or "ultimo_costo").strip().lower()
    if m == "mantener":
        return round(float(costo_actual or 0.0), 2)
    if costo_ingreso <= 0:
        return round(float(costo_actual or 0.0), 2)
    if m == "promedio_ponderado":
        st_pos = max(float(stock_actual or 0.0), 0.0)
        cant_pos = max(float(cant_ingreso or 0.0), 0.0)
        denom = st_pos + cant_pos
        if denom <= 0 or float(costo_actual or 0.0) <= 0:
            return round(float(costo_ingreso), 2)
        prom = (st_pos * float(costo_actual) + cant_pos * float(costo_ingreso)) / denom
        return round(prom, 2)
    # Default: ultimo_costo
    return round(float(costo_ingreso), 2)


def calcular_diferencia_conteo(
    stock_fudo: float,
    stock_real: float,
    costo_unit: float,
) -> Tuple[float, float]:
    """Devuelve (diferencia = real - fudo, valor_merma = diferencia * costo_unit)."""
    dif = round(float(stock_real) - float(stock_fudo), 4)
    valor = round(dif * max(float(costo_unit or 0.0), 0.0), 2)
    return dif, valor


def armar_preview_ajustes_compra(
    articulos_pendientes: Iterable[Dict[str, Any]],
    mapeos: Dict[str, Dict[str, Any]],
    cache_inventario: Iterable[Dict[str, Any]],
    *,
    metodo_costo_default: str = "ultimo_costo",
) -> List[PreviewAjusteCompra]:
    """Cruza compras pendientes con mapeos y cache de Fudo para armar la vista previa de PATCH."""
    idx_cache: Dict[Tuple[str, str], Dict[str, Any]] = {
        (str(it["fudo_tipo"]), str(it["fudo_id"])): it for it in cache_inventario
    }
    previews: List[PreviewAjusteCompra] = []

    for art in articulos_pendientes:
        pn = normalizar_producto(art.get("producto_normalizado") or art.get("producto_original") or "")
        mp = mapeos.get(pn)
        if not mp:
            continue
        f_tipo = str(mp["fudo_tipo"])
        f_id = str(mp["fudo_id"])
        item_fudo = idx_cache.get((f_tipo, f_id))
        if not item_fudo:
            continue

        factor = float(mp.get("factor_conversion") or 1.0)
        cant_orig = art.get("cantidad_numerica")
        importe = art.get("importe_total")
        p_unit = art.get("precio_unitario")
        delta_fudo, costo_compra_fudo = calcular_conversion_compra(
            cant_orig, importe, p_unit, factor_conversion=factor
        )

        st_act = float(item_fudo.get("stock_actual") or 0.0)
        st_new = round(st_act + delta_fudo, 4)
        co_act = float(item_fudo.get("costo_actual") or 0.0)
        co_new = calcular_costo_propuesto(
            st_act, co_act, delta_fudo, costo_compra_fudo, metodo=metodo_costo_default
        )

        previews.append(
            PreviewAjusteCompra(
                articulo_id=int(art["id"]),
                fecha=str(art.get("fecha") or ""),
                proveedor_nombre=str(art.get("proveedor_nombre") or ""),
                producto_factura=str(art.get("producto_original") or ""),
                producto_normalizado=pn,
                fudo_tipo=f_tipo,
                fudo_id=f_id,
                fudo_nombre=str(item_fudo.get("nombre") or mp.get("fudo_nombre") or ""),
                unidad_fudo=str(item_fudo.get("unidad") or mp.get("unidad_fudo") or "un"),
                cantidad_compra=float(cant_orig) if (cant_orig is not None and cant_orig > 0) else 1.0,
                factor_conversion=factor,
                delta_fudo=delta_fudo,
                stock_actual=st_act,
                stock_nuevo=st_new,
                costo_actual=co_act,
                costo_compra_unit_fudo=costo_compra_fudo,
                metodo_costo=metodo_costo_default,
                costo_nuevo=co_new,
                importe_total=round(float(importe or 0.0), 2),
                comprobante_hash=str(art.get("comprobante_hash") or ""),
            )
        )

    return previews


def exportar_ajustes_stock_excel(
    ruta_destino: Path,
    columnas: List[Tuple[str, str]],
    filas: List[Dict[str, Any]],
    *,
    titulo_hoja: str = "Stock Fudo",
) -> None:
    """Exporta reposición, ajustes pendientes o conteo físico a un archivo Excel limpio."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = titulo_hoja[:31]

    hdr_fill = PatternFill(start_color="1B4F72", end_color="1B4F72", fill_type="solid")
    hdr_font = Font(color="FFFFFF", bold=True, size=10)

    for col_idx, (_key, label) in enumerate(columnas, start=1):
        cell = ws.cell(row=1, column=col_idx, value=label)
        cell.fill = hdr_fill
        cell.font = hdr_font
        cell.alignment = Alignment(horizontal="center", vertical="center")

    for row_idx, fila in enumerate(filas, start=2):
        for col_idx, (key, _label) in enumerate(columnas, start=1):
            ws.cell(row=row_idx, column=col_idx, value=fila.get(key))

    for col_idx, (_key, _label) in enumerate(columnas, start=1):
        col_letter = get_column_letter(col_idx)
        max_len = max((len(str(ws.cell(row=r, column=col_idx).value or "")) for r in range(1, ws.max_row + 1)), default=10)
        ws.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 42)

    ruta_destino = Path(ruta_destino)
    ruta_destino.parent.mkdir(parents=True, exist_ok=True)
    wb.save(ruta_destino)
    wb.close()


def exportar_ajustes_stock_csv(
    ruta_destino: Path,
    columnas: List[Tuple[str, str]],
    filas: List[Dict[str, Any]],
) -> None:
    """Exporta ajustes de stock en CSV UTF-8 (útil como respaldo cuando Fudo restringe PATCH)."""
    ruta_destino = Path(ruta_destino)
    ruta_destino.parent.mkdir(parents=True, exist_ok=True)
    with ruta_destino.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow([label for _k, label in columnas])
        for fila in filas:
            writer.writerow([fila.get(key, "") for key, _label in columnas])
