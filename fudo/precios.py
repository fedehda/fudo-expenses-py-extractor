"""Módulo analítico de Histórico de Precios, Comparador de Proveedores y Alertas."""
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from statistics import median
from typing import Any, Dict, Iterable, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .validaciones import parsear_fecha, parsear_monto_ar


def normalizar_producto(texto: Optional[str]) -> str:
    """Normaliza la descripción de un artículo para agruparlo y compararlo limpiamente."""
    if not texto:
        return ""
    # Quitar tildes y caracteres especiales
    t = unicodedata.normalize("NFKD", str(texto)).encode("ascii", "ignore").decode("ascii").lower()
    # Reemplazar símbolos y puntuación por espacios
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    # Quitar palabras de embalaje o unidades típicas sueltas
    t = re.sub(r"\b(cajon|cajones|bolsa|bolsas|pack|packs|bulto|bultos|unidades?|unid?|kgr?|lts?|gr?)\b", " ", t)
    # Quitar 'x' aislada o multiplicadores como 'x 10'
    t = re.sub(r"\b(x\s*\d+|x)\b", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t or str(texto).strip().lower()


def inferir_precio_unitario(importe: Optional[float], cantidad_num: Optional[float],
                            precio_unit_existente: Optional[float]) -> Optional[float]:
    """Calcula o valida el precio unitario de una línea, corrigiendo inconsistencias contra importe/cantidad."""
    calc = None
    if importe is not None and importe > 0 and cantidad_num is not None and cantidad_num > 0:
        calc = round(float(importe) / float(cantidad_num), 2)

    if precio_unit_existente is not None and precio_unit_existente > 0:
        pu = round(float(precio_unit_existente), 2)
        if calc is not None and calc > 0 and abs(pu - calc) / calc > 0.15:
            return calc
        return pu
    if calc is not None:
        return calc
    if importe is not None and importe > 0:
        return round(float(importe), 2)
    return None


@dataclass
class ItemHistorico:
    id: int
    comprobante_hash: str
    fecha: str
    proveedor_id: Optional[int]
    proveedor_nombre: str
    producto_original: str
    producto_normalizado: str
    cantidad_texto: Optional[str]
    cantidad_numerica: Optional[float]
    unidad_medida: Optional[str]
    precio_unitario: Optional[float]
    importe_total: Optional[float]
    tipo_comprobante: Optional[str]
    numero_comprobante: Optional[str]
    archivo: Optional[str]
    impuestos: Optional[float] = None


@dataclass
class ResumenProducto:
    producto_normalizado: str
    nombre_mostrar: str
    ultimo_precio: float
    ultima_fecha: str
    ultimo_proveedor: str
    precio_anterior: Optional[float] = None
    fecha_anterior: Optional[str] = None
    variacion_pct: float = 0.0
    mejor_precio: float = 0.0
    mejor_proveedor: str = ""
    peor_precio: float = 0.0
    peor_proveedor: str = ""
    total_compras: int = 0
    proveedores: List[str] = field(default_factory=list)
    precio_promedio: float = 0.0
    precio_mediana: float = 0.0
    gasto_total: float = 0.0
    cantidad_anomalias: int = 0


def detectar_factor_escala_probable(
    p_anterior: Optional[float],
    p_nuevo: Optional[float],
    tolerancia: float = 0.35,
) -> Optional[int]:
    """Devuelve 100 o 1000 si la diferencia entre dos precios parece un error de escala (ceros faltantes/sobrantes)."""
    if p_anterior is None or p_nuevo is None:
        return None
    try:
        a = float(p_anterior)
        b = float(p_nuevo)
    except (TypeError, ValueError):
        return None
    if a <= 0 or b <= 0:
        return None
    p_min, p_max = (a, b) if a <= b else (b, a)
    razon = p_max / p_min
    if abs(razon - 1000.0) / 1000.0 <= tolerancia:
        return 1000
    if abs(razon - 100.0) / 100.0 <= tolerancia:
        return 100
    if razon >= 50.0:
        return 1000 if razon >= 400.0 else 100
    return None


def _filtrar_outliers_escala(con_precio: List[ItemHistorico]) -> Tuple[List[ItemHistorico], int]:
    """Separa valores atípicos por error de escala (ej. ÷100, ÷1000 o ×100) para no arruinar métricas."""
    ps = [float(it.precio_unitario) for it in con_precio if it.precio_unitario and float(it.precio_unitario) > 0]
    if len(ps) < 2:
        return con_precio, 0

    if len(ps) == 2:
        p_min, p_max = min(ps), max(ps)
        if detectar_factor_escala_probable(p_min, p_max) is not None:
            limpios = [it for it in con_precio if float(it.precio_unitario or 0) > p_min]
            return (limpios, 1) if limpios else (con_precio, 0)
        return con_precio, 0

    mayores = [p for p in ps if p >= 100.0]
    med = float(median(mayores if mayores else ps))
    if med <= 0:
        return con_precio, 0

    limpios = [
        it for it in con_precio
        if it.precio_unitario is not None and (med * 0.05) <= float(it.precio_unitario) <= (med * 20.0)
    ]
    if not limpios:
        return con_precio, 0
    return limpios, len(con_precio) - len(limpios)


def calcular_resumen_producto(items: List[ItemHistorico]) -> Optional[ResumenProducto]:
    """A partir de la lista cronológica de compras de un producto, genera el análisis de precios."""
    if not items:
        return None

    # Ordenar por fecha cronológica (más antiguo a más reciente)
    def clave_fecha(it: ItemHistorico):
        d = parsear_fecha(it.fecha)
        return (d if d else datetime.min.date(), it.id)

    items_ordenados = sorted(items, key=clave_fecha)
    gasto_total = round(sum(float(it.importe_total or 0.0) for it in items_ordenados), 2)

    # Filtrar aquellos con precio unitario válido y aislar anomalías de escala
    con_precio = [it for it in items_ordenados if it.precio_unitario is not None and it.precio_unitario > 0]
    if not con_precio:
        con_precio = items_ordenados
        limpios = con_precio
        cant_anomalias = 0
    else:
        limpios, cant_anomalias = _filtrar_outliers_escala(con_precio)

    ultimo = limpios[-1]
    anterior = limpios[-2] if len(limpios) >= 2 else None

    p_ultimo = ultimo.precio_unitario or 0.0
    p_anterior = anterior.precio_unitario if anterior else None

    var_pct = 0.0
    if p_anterior and p_anterior > 0:
        var_pct = round(((p_ultimo - p_anterior) / p_anterior) * 100.0, 1)

    precios_limpios = [float(x.precio_unitario) for x in limpios if x.precio_unitario and x.precio_unitario > 0]
    p_prom = round(sum(precios_limpios) / len(precios_limpios), 2) if precios_limpios else 0.0
    p_med = round(float(median(precios_limpios)), 2) if precios_limpios else 0.0

    # Determinar mejor y peor proveedor por precio unitario (sobre datos limpios)
    mejor_item = min(limpios, key=lambda x: x.precio_unitario or float("inf"))
    peor_item = max(limpios, key=lambda x: x.precio_unitario or 0.0)

    provs = sorted(list(dict.fromkeys(it.proveedor_nombre for it in items if it.proveedor_nombre)))
    nombre_mostrar = ultimo.producto_original or items[0].producto_original

    return ResumenProducto(
        producto_normalizado=items[0].producto_normalizado,
        nombre_mostrar=nombre_mostrar,
        ultimo_precio=p_ultimo,
        ultima_fecha=ultimo.fecha,
        ultimo_proveedor=ultimo.proveedor_nombre,
        precio_anterior=p_anterior,
        fecha_anterior=anterior.fecha if anterior else None,
        variacion_pct=var_pct,
        mejor_precio=mejor_item.precio_unitario or p_ultimo,
        mejor_proveedor=mejor_item.proveedor_nombre,
        peor_precio=peor_item.precio_unitario or p_ultimo,
        peor_proveedor=peor_item.proveedor_nombre,
        total_compras=len(items),
        proveedores=provs,
        precio_promedio=p_prom,
        precio_mediana=p_med,
        gasto_total=gasto_total,
        cantidad_anomalias=cant_anomalias,
    )


def exportar_historico_precios_excel(items_todos: List[ItemHistorico],
                                     resumenes: List[ResumenProducto],
                                     ruta_destino: Path):
    """Genera un libro de Excel analítico con resumen de precios, alertas e historial."""
    wb = openpyxl.Workbook()
    # -------------------------------------------------------------
    # Hoja 1: Resumen y Comparador
    # -------------------------------------------------------------
    ws_resumen = wb.active
    ws_resumen.title = "Resumen y Comparador"

    headers_resumen = [
        "Producto", "Mejor Proveedor", "Mejor Precio Unit.", "Precio Promedio",
        "Último Proveedor", "Último Precio Unit.", "Precio Anterior",
        "Variación %", "Gasto Total", "Última Compra", "Total Compras", "Proveedores Distintos"
    ]

    header_fill = PatternFill(start_color="1B4F72", end_color="1B4F72", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF")
    border_fino = Border(
        left=Side(style="thin", color="D0D3D4"),
        right=Side(style="thin", color="D0D3D4"),
        top=Side(style="thin", color="D0D3D4"),
        bottom=Side(style="thin", color="D0D3D4"),
    )

    for col_idx, h in enumerate(headers_resumen, start=1):
        c = ws_resumen.cell(row=1, column=col_idx, value=h)
        c.fill = header_fill
        c.font = header_font
        c.alignment = Alignment(horizontal="center" if col_idx > 1 else "left", vertical="center")

    fill_rojo = PatternFill(start_color="FADBD8", end_color="FADBD8", fill_type="solid")
    fill_verde = PatternFill(start_color="D4EFDF", end_color="D4EFDF", fill_type="solid")

    for r_idx, r in enumerate(resumenes, start=2):
        ws_resumen.cell(row=r_idx, column=1, value=r.nombre_mostrar)
        ws_resumen.cell(row=r_idx, column=2, value=r.mejor_proveedor)
        c_mp = ws_resumen.cell(row=r_idx, column=3, value=r.mejor_precio)
        c_mp.number_format = "$#,##0.00"
        c_prom = ws_resumen.cell(row=r_idx, column=4, value=r.precio_promedio)
        c_prom.number_format = "$#,##0.00"
        ws_resumen.cell(row=r_idx, column=5, value=r.ultimo_proveedor)
        c_up = ws_resumen.cell(row=r_idx, column=6, value=r.ultimo_precio)
        c_up.number_format = "$#,##0.00"

        c_ant = ws_resumen.cell(row=r_idx, column=7, value=r.precio_anterior if r.precio_anterior else "-")
        if r.precio_anterior:
            c_ant.number_format = "$#,##0.00"

        c_var = ws_resumen.cell(row=r_idx, column=8, value=f"{r.variacion_pct:+.1f}%")
        c_var.alignment = Alignment(horizontal="center")
        if r.variacion_pct >= 10.0:
            c_var.fill = fill_rojo
            c_var.font = Font(bold=True, color="922B21")
        elif r.variacion_pct <= -5.0:
            c_var.fill = fill_verde
            c_var.font = Font(bold=True, color="196F3D")

        c_gt = ws_resumen.cell(row=r_idx, column=9, value=r.gasto_total)
        c_gt.number_format = "$#,##0.00"
        ws_resumen.cell(row=r_idx, column=10, value=r.ultima_fecha).alignment = Alignment(horizontal="center")
        ws_resumen.cell(row=r_idx, column=11, value=r.total_compras).alignment = Alignment(horizontal="center")
        ws_resumen.cell(row=r_idx, column=12, value=", ".join(r.proveedores))

        for c_i in range(1, len(headers_resumen) + 1):
            ws_resumen.cell(row=r_idx, column=c_i).border = border_fino

    # -------------------------------------------------------------
    # Hoja 2: Alertas de Aumentos
    # -------------------------------------------------------------
    ws_alertas = wb.create_sheet(title="Alertas de Aumento")
    headers_alertas = [
        "Producto", "Proveedor Actual", "Precio Anterior", "Precio Nuevo",
        "Aumento ($)", "Aumento (%)", "Fecha Compra"
    ]
    header_fill_alerta = PatternFill(start_color="922B21", end_color="922B21", fill_type="solid")
    for col_idx, h in enumerate(headers_alertas, start=1):
        c = ws_alertas.cell(row=1, column=col_idx, value=h)
        c.fill = header_fill_alerta
        c.font = header_font
        c.alignment = Alignment(horizontal="center" if col_idx > 1 else "left", vertical="center")

    fila_alerta = 2
    for r in resumenes:
        if (
            r.variacion_pct >= 10.0
            and r.precio_anterior
            and detectar_factor_escala_probable(r.precio_anterior, r.ultimo_precio) is None
        ):
            dif_pesos = r.ultimo_precio - r.precio_anterior
            ws_alertas.cell(row=fila_alerta, column=1, value=r.nombre_mostrar)
            ws_alertas.cell(row=fila_alerta, column=2, value=r.ultimo_proveedor)
            c1 = ws_alertas.cell(row=fila_alerta, column=3, value=r.precio_anterior)
            c1.number_format = "$#,##0.00"
            c2 = ws_alertas.cell(row=fila_alerta, column=4, value=r.ultimo_precio)
            c2.number_format = "$#,##0.00"
            c3 = ws_alertas.cell(row=fila_alerta, column=5, value=dif_pesos)
            c3.number_format = "$#,##0.00"
            c4 = ws_alertas.cell(row=fila_alerta, column=6, value=f"+{r.variacion_pct:.1f}%")
            c4.fill = fill_rojo
            c4.font = Font(bold=True, color="922B21")
            c4.alignment = Alignment(horizontal="center")
            ws_alertas.cell(row=fila_alerta, column=7, value=r.ultima_fecha).alignment = Alignment(horizontal="center")
            fila_alerta += 1

    # -------------------------------------------------------------
    # Hoja 3: Detalle Histórico
    # -------------------------------------------------------------
    ws_detalle = wb.create_sheet(title="Detalle Histórico")
    headers_detalle = [
        "Fecha", "Proveedor", "Producto Original", "Cantidad",
        "Unidad", "Impuestos", "Precio Unitario (c/Imp.)", "Importe Total (c/Imp.)",
        "Tipo Comprobante", "Número", "Archivo"
    ]
    header_fill_det = PatternFill(start_color="2E4053", end_color="2E4053", fill_type="solid")
    for col_idx, h in enumerate(headers_detalle, start=1):
        c = ws_detalle.cell(row=1, column=col_idx, value=h)
        c.fill = header_fill_det
        c.font = header_font
        c.alignment = Alignment(horizontal="center" if col_idx in (1, 4, 5, 9, 10) else "left", vertical="center")

    for r_idx, it in enumerate(items_todos, start=2):
        ws_detalle.cell(row=r_idx, column=1, value=it.fecha).alignment = Alignment(horizontal="center")
        ws_detalle.cell(row=r_idx, column=2, value=it.proveedor_nombre)
        ws_detalle.cell(row=r_idx, column=3, value=it.producto_original)
        ws_detalle.cell(row=r_idx, column=4, value=it.cantidad_numerica or it.cantidad_texto or "-")
        ws_detalle.cell(row=r_idx, column=5, value=it.unidad_medida or "-").alignment = Alignment(horizontal="center")
        c_imp = ws_detalle.cell(row=r_idx, column=6, value=it.impuestos or 0.0)
        c_imp.number_format = "$#,##0.00"
        c_pu = ws_detalle.cell(row=r_idx, column=7, value=it.precio_unitario or 0.0)
        c_pu.number_format = "$#,##0.00"
        c_tot = ws_detalle.cell(row=r_idx, column=8, value=it.importe_total or 0.0)
        c_tot.number_format = "$#,##0.00"
        ws_detalle.cell(row=r_idx, column=9, value=it.tipo_comprobante or "-").alignment = Alignment(horizontal="center")
        ws_detalle.cell(row=r_idx, column=10, value=it.numero_comprobante or "-").alignment = Alignment(horizontal="center")
        ws_detalle.cell(row=r_idx, column=11, value=it.archivo or "-")

    # Ajuste de ancho de columnas en todas las hojas
    for ws in (ws_resumen, ws_alertas, ws_detalle):
        for col in ws.columns:
            longitud = max(len(str(cell.value or "")) for cell in col)
            col_letter = get_column_letter(col[0].column)
            ws.column_dimensions[col_letter].width = max(longitud + 3, 12)

    ruta_destino.parent.mkdir(parents=True, exist_ok=True)
    wb.save(ruta_destino)
    wb.close()


def extraer_articulos_de_comentario(comentario: Optional[str], monto_total: float = 0.0) -> List[Dict[str, Any]]:
    """Extrae productos, cantidades, unidades y precios del texto del comentario de Fudo."""
    if not comentario or not str(comentario).strip():
        return []
    texto = str(comentario).strip()
    # Eliminar prefijos informativos al principio tipo '[Huella 95%] ' o '[REVISAR - OCR LOCAL] '
    texto = re.sub(r"^(?:\[.*?\]\s*)+", "", texto).strip()
    if not texto:
        return []

    # Detectar items que tienen formato "descripcion ($importe)"
    # Ejemplo: '10 kg Harina 000 ($15,000.00), 2 lts Aceite ($4,500.00)'
    patron_item = re.compile(r"([^,()]+(?:\([^$()]*\)[^,()]*)*)\s*\(\$([0-9.,]+)\)")
    coincidencias = list(patron_item.finditer(texto))

    items = []
    if coincidencias:
        for m in coincidencias:
            desc_raw = m.group(1).strip()
            imp_raw = m.group(2).strip()
            importe = parsear_monto_ar(imp_raw)

            # Detectar cantidad y unidad prefijada: '10 kg Harina 000'
            m_cant = re.match(
                r"^(\d+(?:[.,]\d+)?)\s*(kg|kgr|gr|g|lts|lt|l|un|unid|unidades|pack|packs|bolsa|bolsas|cajon|cajones|doc|docenas)?\b\s*(.*)$",
                desc_raw, re.I
            )
            cant_num = None
            cant_txt = None
            unidad = None
            prod = desc_raw
            if m_cant:
                raw_c = m_cant.group(1).replace(",", ".")
                try:
                    cant_num = float(raw_c)
                    cant_txt = m_cant.group(1)
                except ValueError:
                    pass
                unidad = m_cant.group(2)
                prod = m_cant.group(3).strip() or desc_raw

            p_unit = round(importe / cant_num, 2) if (importe and cant_num and cant_num > 0) else importe
            items.append({
                "descripcion": prod,
                "cantidad": cant_txt,
                "cantidad_numerica": cant_num,
                "unidad_medida": unidad,
                "importe": importe,
                "precio_unitario": p_unit
            })
    else:
        # Texto plano sin formato ($monto), ej: 'Pollo fresco y verduras'
        sub_items = [s.strip() for s in texto.split(",") if s.strip()]
        if len(sub_items) > 1:
            for s in sub_items:
                items.append({
                    "descripcion": s,
                    "cantidad": None,
                    "cantidad_numerica": None,
                    "unidad_medida": None,
                    "importe": None,
                    "precio_unitario": None
                })
        else:
            items.append({
                "descripcion": texto,
                "cantidad": None,
                "cantidad_numerica": None,
                "unidad_medida": None,
                "importe": monto_total if monto_total > 0 else None,
                "precio_unitario": monto_total if monto_total > 0 else None
            })

    return items


_RE_PREFIJO_CORCHETES = re.compile(r"^((?:\[[^\]]*\]\s*)+)")


def separar_prefijo_comentario(comentario: Optional[str]) -> Tuple[str, str]:
    """Separa prefijos iniciales entre corchetes (ej. '[Huella 95%] ') del detalle de artículos."""
    if not comentario:
        return "", ""
    texto = str(comentario).strip()
    if not texto:
        return "", ""
    m = _RE_PREFIJO_CORCHETES.match(texto)
    if not m:
        return "", texto
    prefijo = m.group(1).strip()
    if prefijo:
        prefijo = f"{prefijo} "
    resto = texto[m.end():].strip()
    return prefijo, resto


def _a_float_opcional(valor: Any) -> Optional[float]:
    """Convierte valores numéricos o cadenas ARS en float opcional preservando None/vacíos."""
    if valor is None or isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        return round(float(valor), 4)
    s = str(valor).strip()
    if not s:
        return None
    val = parsear_monto_ar(s)
    if val == 0.0 and not re.search(r"\d", s):
        return None
    return val


def normalizar_dict_articulo(art: Any) -> Dict[str, Any]:
    """Normaliza Articulo (Pydantic), ItemHistorico (dataclass) o dict de UI a un dict homogéneo."""
    if isinstance(art, dict):
        desc = art.get("descripcion") or art.get("producto_original") or ""
        cant_raw = art.get("cantidad")
        if cant_raw is None:
            cant_raw = art.get("cantidad_texto")
        cant_num_raw = art.get("cantidad_numerica")
        unidad_raw = art.get("unidad_medida")
        p_unit_raw = art.get("precio_unitario")
        imp_raw = art.get("importe")
        if imp_raw is None:
            imp_raw = art.get("importe_total")
        imp_trib_raw = art.get("impuestos")
    else:
        desc = getattr(art, "descripcion", None) or getattr(art, "producto_original", None) or ""
        cant_raw = getattr(art, "cantidad", None)
        if cant_raw is None:
            cant_raw = getattr(art, "cantidad_texto", None)
        cant_num_raw = getattr(art, "cantidad_numerica", None)
        unidad_raw = getattr(art, "unidad_medida", None)
        p_unit_raw = getattr(art, "precio_unitario", None)
        imp_raw = getattr(art, "importe", None)
        if imp_raw is None:
            imp_raw = getattr(art, "importe_total", None)
        imp_trib_raw = getattr(art, "impuestos", None)

    descripcion = str(desc).strip()
    cant_txt = str(cant_raw).strip() if cant_raw is not None and str(cant_raw).strip() else None
    cant_num = _a_float_opcional(cant_num_raw)
    if cant_num is None and cant_txt:
        m_num = re.match(r"^\s*(\d+(?:[.,]\d+)?)\b", cant_txt)
        if m_num:
            try:
                cant_num = float(m_num.group(1).replace(",", "."))
            except ValueError:
                cant_num = None
    if cant_txt is None and cant_num is not None:
        cant_txt = str(int(cant_num)) if float(cant_num).is_integer() else f"{cant_num:g}"

    unidad = str(unidad_raw).strip() if unidad_raw is not None and str(unidad_raw).strip() else None
    importe = _a_float_opcional(imp_raw)
    if importe is not None:
        importe = round(importe, 2)
    p_unit_in = _a_float_opcional(p_unit_raw)
    if p_unit_in is not None:
        p_unit_in = round(p_unit_in, 2)
    p_unit = inferir_precio_unitario(importe, cant_num, p_unit_in)
    if p_unit is None and p_unit_in is not None:
        p_unit = p_unit_in

    impuestos = _a_float_opcional(imp_trib_raw)
    impuestos = round(impuestos, 2) if impuestos is not None else 0.0

    return {
        "descripcion": descripcion,
        "cantidad": cant_txt,
        "cantidad_numerica": cant_num,
        "unidad_medida": unidad,
        "precio_unitario": p_unit,
        "importe": importe,
        "impuestos": impuestos,
    }


def formatear_comentario_desde_articulos(
    articulos: Iterable[Any],
    razon_social: Optional[str] = None,
    prefijo: str = "",
) -> str:
    """Construye el comentario estándar de Fudo a partir de la lista de artículos del ticket."""
    partes: List[str] = []
    for raw in articulos or []:
        art = normalizar_dict_articulo(raw)
        desc = art["descripcion"]
        if not desc:
            continue
        txt = desc
        cant = art["cantidad"]
        unidad = art["unidad_medida"]
        if cant:
            if unidad and not re.search(r"[a-zA-Z]", cant):
                txt = f"{cant} {unidad} {txt}"
            else:
                txt = f"{cant} {txt}"
        imp = art["importe"]
        if imp is not None and imp > 0:
            txt = f"{txt} (${imp:,.2f})"
        partes.append(txt)

    detalle = ", ".join(partes) or (razon_social.strip() if razon_social else "") or "Comprobante de compra"
    pref = prefijo or ""
    if pref and not pref.endswith(" "):
        pref = f"{pref} "
    return f"{pref}{detalle}".strip()
