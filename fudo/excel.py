"""Generación y lectura de archivos Excel para Fudo.
Maneja las 11 columnas oficiales de la hoja 'Gastos', la hoja 'Revisar' y el comando '--aprender'.
"""
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .catalogo import CatalogoFudo
from .memoria import Memoria
from .validaciones import cuit_valido, formatear_fecha_fudo, normalizar_numero_comprobante, solo_digitos


COLUMNAS_FUDO_OFICIALES = [
    "Fecha",
    "Monto",
    "Proveedor",
    "Categoría",
    "Comentario",
    "Tipo de comprobante",
    "Número de comprobante",
    "Medio de pago",
    "Caja",
    "Fecha de pago",
    "Fecha de vencimiento",
]

COLUMNAS_REVISAR = [
    "Archivo",
    "Motivo de Revisión",
    "Tipo Detectado",
    "CUIT",
    "Proveedor Asignado",
    "Candidatos Sugeridos (Huella)",
    "Monto",
    "Estrategia Usada",
]

COLUMNAS_IMPUESTOS = [
    "Fecha",
    "Proveedor",
    "Tipo de comprobante",
    "Número de comprobante",
    "Subtotal Neto",
    "IVA",
    "Imp. Internos",
    "Percep. IVA",
    "Percep. IIBB / DGR",
    "Percep. Municipal",
    "Otros Impuestos",
    "Descuentos",
    "Total Impuestos",
    "Total Factura",
]


class GestorExcel:
    def __init__(self, template_path: Optional[Path], catalogo: CatalogoFudo):
        self.template_path = template_path
        self.catalogo = catalogo

    def crear_workbook(self, destino: Path) -> openpyxl.Workbook:
        if self.template_path and self.template_path.exists():
            shutil.copy2(self.template_path, destino)
            wb = openpyxl.load_workbook(destino)
        else:
            wb = openpyxl.Workbook()
            ws_gastos = wb.active
            ws_gastos.title = "Gastos"
            for col_idx, col_name in enumerate(COLUMNAS_FUDO_OFICIALES, start=1):
                ws_gastos.cell(row=1, column=col_idx, value=col_name)

            ws_listas = wb.create_sheet(title="Listas")
            ws_listas.cell(row=1, column=1, value="Categoría")
            for r, c in enumerate(self.catalogo.categorias, start=2):
                ws_listas.cell(row=r, column=1, value=c)

            ws_listas.cell(row=1, column=2, value="Proveedor")
            for r, p in enumerate(self.catalogo.proveedores, start=2):
                ws_listas.cell(row=r, column=2, value=p)

            ws_listas.cell(row=1, column=3, value="Tipo de comprobante")
            for r, t in enumerate(self.catalogo.tipos_comprobante, start=2):
                ws_listas.cell(row=r, column=3, value=t)

            ws_listas.cell(row=1, column=4, value="Medio de pago")
            for r, m in enumerate(self.catalogo.medios_pago, start=2):
                ws_listas.cell(row=r, column=4, value=m)

            ws_listas.cell(row=1, column=5, value="Caja")
            for r, cj in enumerate(self.catalogo.cajas, start=2):
                ws_listas.cell(row=r, column=5, value=cj)

        return wb

    def escribir_lote(
        self,
        wb: openpyxl.Workbook,
        filas_gastos: List[Dict[str, Any]],
        filas_revisar: List[Dict[str, Any]],
        filas_impuestos: Optional[List[Dict[str, Any]]] = None,
    ):
        # 1. Hoja Gastos (11 columnas oficiales)
        if "Gastos" not in wb.sheetnames:
            ws_gastos = wb.create_sheet(title="Gastos")
            for col_idx, col_name in enumerate(COLUMNAS_FUDO_OFICIALES, start=1):
                ws_gastos.cell(row=1, column=col_idx, value=col_name)
        else:
            ws_gastos = wb["Gastos"]

        fila_inicio = 2
        while (ws_gastos.cell(row=fila_inicio, column=1).value is not None or
               ws_gastos.cell(row=fila_inicio, column=2).value is not None or
               ws_gastos.cell(row=fila_inicio, column=3).value is not None):
            fila_inicio += 1

        for idx, f in enumerate(filas_gastos):
            r = fila_inicio + idx
            ws_gastos.cell(row=r, column=1, value=formatear_fecha_fudo(f.get("fecha", "")))
            ws_gastos.cell(row=r, column=2, value=f.get("monto", 0.0))
            ws_gastos.cell(row=r, column=3, value=f.get("proveedor", ""))
            ws_gastos.cell(row=r, column=4, value=f.get("categoria", ""))
            ws_gastos.cell(row=r, column=5, value=f.get("comentario", ""))
            ws_gastos.cell(row=r, column=6, value=f.get("tipo_comprobante", ""))
            ws_gastos.cell(row=r, column=7, value=f.get("numero_comprobante", ""))
            ws_gastos.cell(row=r, column=8, value=f.get("medio_pago", ""))
            ws_gastos.cell(row=r, column=9, value=f.get("caja", ""))
            ws_gastos.cell(row=r, column=10, value=formatear_fecha_fudo(f.get("fecha_pago", f.get("fecha", ""))))
            venc = f.get("fecha_vencimiento")
            ws_gastos.cell(row=r, column=11, value=formatear_fecha_fudo(venc) if venc else None)

        # 2. Hoja Revisar (solo si hay comprobantes que requieran atención)
        if filas_revisar:
            if "Revisar" in wb.sheetnames:
                ws_rev = wb["Revisar"]
            else:
                ws_rev = wb.create_sheet(title="Revisar")

            header_fill = PatternFill(start_color="FFF3CD", end_color="FFF3CD", fill_type="solid")
            header_font = Font(bold=True, color="856404")

            for col_idx, col_name in enumerate(COLUMNAS_REVISAR, start=1):
                cell = ws_rev.cell(row=1, column=col_idx, value=col_name)
                cell.fill = header_fill
                cell.font = header_font

            for idx, r_data in enumerate(filas_revisar, start=2):
                ws_rev.cell(row=idx, column=1, value=r_data.get("archivo", ""))
                ws_rev.cell(row=idx, column=2, value=r_data.get("motivos", ""))
                ws_rev.cell(row=idx, column=3, value=r_data.get("tipo_detectado", ""))
                ws_rev.cell(row=idx, column=4, value=r_data.get("cuit", ""))
                ws_rev.cell(row=idx, column=5, value=r_data.get("proveedor_asignado", ""))
                ws_rev.cell(row=idx, column=6, value=r_data.get("candidatos_sugeridos", ""))
                ws_rev.cell(row=idx, column=7, value=r_data.get("monto", 0.0))
                ws_rev.cell(row=idx, column=8, value=r_data.get("estrategia", ""))

            # Ajustar anchos de columnas
            for col in ws_rev.columns:
                max_len = max(len(str(cell.value or "")) for cell in col)
                col_letter = get_column_letter(col[0].column)
                ws_rev.column_dimensions[col_letter].width = min(max(max_len + 2, 12), 40)

        # 3. Hoja Impuestos (desglose tributario de facturas con IVA / internos / percepciones)
        if filas_impuestos:
            if "Impuestos" in wb.sheetnames:
                ws_imp = wb["Impuestos"]
            else:
                ws_imp = wb.create_sheet(title="Impuestos")

            imp_fill = PatternFill(start_color="1B4F72", end_color="1B4F72", fill_type="solid")
            imp_font = Font(bold=True, color="FFFFFF")

            for col_idx, col_name in enumerate(COLUMNAS_IMPUESTOS, start=1):
                cell = ws_imp.cell(row=1, column=col_idx, value=col_name)
                cell.fill = imp_fill
                cell.font = imp_font
                cell.alignment = Alignment(horizontal="center", vertical="center")

            claves_num = [
                ("subtotal_neto", 5),
                ("iva_total", 6),
                ("impuestos_internos", 7),
                ("percepcion_iva", 8),
                ("percepcion_iibb", 9),
                ("percepcion_municipal", 10),
                ("otros_impuestos", 11),
                ("descuentos", 12),
                ("impuestos_total", 13),
                ("monto_total", 14),
            ]
            totales = {k: 0.0 for k, _ in claves_num}

            for idx, imp_data in enumerate(filas_impuestos, start=2):
                ws_imp.cell(row=idx, column=1, value=formatear_fecha_fudo(imp_data.get("fecha", ""))).alignment = Alignment(horizontal="center")
                ws_imp.cell(row=idx, column=2, value=imp_data.get("proveedor", ""))
                ws_imp.cell(row=idx, column=3, value=imp_data.get("tipo_comprobante", "")).alignment = Alignment(horizontal="center")
                ws_imp.cell(row=idx, column=4, value=imp_data.get("numero_comprobante", "")).alignment = Alignment(horizontal="center")
                for clave, col_num in claves_num:
                    val = round(float(imp_data.get(clave) or 0.0), 2)
                    totales[clave] = round(totales[clave] + val, 2)
                    c_val = ws_imp.cell(row=idx, column=col_num, value=val)
                    c_val.number_format = "$#,##0.00"

            fila_tot = len(filas_impuestos) + 2
            tot_fill = PatternFill(start_color="EAEDED", end_color="EAEDED", fill_type="solid")
            tot_font = Font(bold=True, color="1B4F72")
            ws_imp.cell(row=fila_tot, column=1, value="TOTALES").font = tot_font
            for col_idx in range(1, 5):
                ws_imp.cell(row=fila_tot, column=col_idx).fill = tot_fill
                ws_imp.cell(row=fila_tot, column=col_idx).font = tot_font
            for clave, col_num in claves_num:
                c_tot = ws_imp.cell(row=fila_tot, column=col_num, value=totales[clave])
                c_tot.number_format = "$#,##0.00"
                c_tot.fill = tot_fill
                c_tot.font = tot_font

            for col in ws_imp.columns:
                max_len = max(len(str(cell.value or "")) for cell in col)
                col_letter = get_column_letter(col[0].column)
                ws_imp.column_dimensions[col_letter].width = min(max(max_len + 3, 13), 36)


def aprender_de_excel(ruta_excel: Path, memoria: Memoria, catalogo: Optional[CatalogoFudo] = None) -> Dict[str, Any]:
    """Lee un archivo Excel corregido por el usuario e incorpora las correcciones a la memoria SQLite y al histórico de precios."""
    if not ruta_excel.exists():
        raise FileNotFoundError(f"No existe el archivo {ruta_excel}")

    import hashlib
    from .precios import extraer_articulos_de_comentario

    wb = openpyxl.load_workbook(ruta_excel, data_only=True)
    confirmados = 0
    actualizados = 0
    articulos_afectados = 0
    try:
        # 1. Si hay hoja Revisar, vincular las correcciones con los archivos, proveedores y artículos
        if "Revisar" in wb.sheetnames:
            ws_rev = wb["Revisar"]
            headers_rev = {}
            for col in range(1, ws_rev.max_column + 1):
                val = ws_rev.cell(row=1, column=col).value
                if val:
                    headers_rev[str(val).strip().lower()] = col

            col_arch = headers_rev.get("archivo")
            col_prov_asig = headers_rev.get("proveedor asignado")
            col_cuit = headers_rev.get("cuit")

            for r in range(2, ws_rev.max_row + 1):
                arch = ws_rev.cell(row=r, column=col_arch).value if col_arch else None
                prov_rev = ws_rev.cell(row=r, column=col_prov_asig).value if col_prov_asig else None
                cuit_rev = ws_rev.cell(row=r, column=col_cuit).value if col_cuit else None

                if prov_rev and str(prov_rev).strip() not in ("", "Sin identificar"):
                    p_str = str(prov_rev).strip()
                    c_clean = solo_digitos(cuit_rev) if cuit_rev and cuit_valido(solo_digitos(cuit_rev)) else None
                    pid = memoria.guardar_proveedor(
                        cuit=c_clean,
                        razon_social=p_str,
                        proveedor_fudo=p_str,
                        categoria=None,
                        caja=None,
                        medio_pago=None,
                        confirmado=True
                    )
                    actualizados += 1
                    if arch:
                        n_act = memoria.actualizar_proveedor_en_articulos(
                            archivo=str(arch).strip(),
                            proveedor_nombre=p_str,
                            proveedor_id=pid
                        )
                        articulos_afectados += n_act

        # 2. Hoja de datos (Gastos o Gabarito)
        hoja_datos = next((h for h in ("Gastos", "Gabarito") if h in wb.sheetnames), None)
        if hoja_datos:
            ws = wb[hoja_datos]
            headers = {}
            for col in range(1, ws.max_column + 1):
                val = ws.cell(row=1, column=col).value
                if val:
                    headers[str(val).strip().lower()] = col

            col_prov = headers.get("proveedor")
            col_cat = headers.get("categoría") or headers.get("categoria")
            col_pago = headers.get("medio de pago") or headers.get("medio_pago")
            col_caja = headers.get("caja")
            col_coment = headers.get("comentario")
            col_monto = headers.get("monto")
            col_fecha = headers.get("fecha")
            col_cuit = headers.get("cuit")
            col_nro = headers.get("número de comprobante") or headers.get("numero de comprobante") or headers.get("numero")
            col_tipo = headers.get("tipo de comprobante") or headers.get("tipo")

            for r in range(2, ws.max_row + 1):
                prov = ws.cell(row=r, column=col_prov).value if col_prov else None
                if not prov or str(prov).strip() in ("", "Sin identificar", "Proveedor No Identificado", "None"):
                    continue

                prov_str = str(prov).strip()
                cat_str = str(ws.cell(row=r, column=col_cat).value).strip() if col_cat and ws.cell(row=r, column=col_cat).value else None
                pago_str = str(ws.cell(row=r, column=col_pago).value).strip() if col_pago and ws.cell(row=r, column=col_pago).value else None
                caja_str = str(ws.cell(row=r, column=col_caja).value).strip() if col_caja and ws.cell(row=r, column=col_caja).value else None
                cuit_raw = str(ws.cell(row=r, column=col_cuit).value).strip() if col_cuit and ws.cell(row=r, column=col_cuit).value else None
                c_clean = solo_digitos(cuit_raw) if cuit_raw and cuit_valido(solo_digitos(cuit_raw)) else None

                nro_comp = str(ws.cell(row=r, column=col_nro).value).strip() if col_nro and ws.cell(row=r, column=col_nro).value is not None else None
                tipo_comp = str(ws.cell(row=r, column=col_tipo).value).strip() if col_tipo and ws.cell(row=r, column=col_tipo).value is not None else None
                fecha_raw = ws.cell(row=r, column=col_fecha).value if col_fecha else None
                fecha_str = formatear_fecha_fudo(fecha_raw) if fecha_raw else datetime.now().strftime("%d-%m-%Y")
                monto_raw = ws.cell(row=r, column=col_monto).value if col_monto else 0.0
                try:
                    monto_float = float(monto_raw or 0.0)
                except (ValueError, TypeError):
                    monto_float = 0.0
                coment_raw = str(ws.cell(row=r, column=col_coment).value or "").strip() if col_coment else ""

                # Guardar confirmación en memoria
                pid = memoria.guardar_proveedor(
                    cuit=c_clean,
                    razon_social=prov_str,
                    proveedor_fudo=prov_str,
                    categoria=cat_str,
                    caja=caja_str,
                    medio_pago=pago_str,
                    confirmado=True
                )
                if pid:
                    confirmados += 1

                # A) Si el usuario editó o ingresó artículos en el Comentario de la hoja Gastos:
                # Si el comentario tiene contenido, se re-extraen y se sincronizan los artículos
                articulos_extraidos = extraer_articulos_de_comentario(coment_raw, monto_total=monto_float) if coment_raw else []

                if articulos_extraidos:
                    h_comp = hashlib.sha256(f"{prov_str}_{nro_comp or ''}_{fecha_str}_{monto_float}_{r}".encode()).hexdigest()
                    if nro_comp and memoria.existen_articulos_para_comprobante(numero_comprobante=nro_comp):
                        # Reemplaza los artículos anteriores con las modificaciones hechas en el comentario del Excel
                        n_ins = memoria.reemplazar_articulos_comprobante(
                            numero_comprobante=nro_comp,
                            comprobante_hash=h_comp,
                            fecha=fecha_str,
                            proveedor_id=pid,
                            proveedor_nombre=prov_str,
                            articulos=articulos_extraidos,
                            tipo_comprobante=tipo_comp
                        )
                        articulos_afectados += n_ins
                    else:
                        n_ins = memoria.guardar_articulos(
                            comprobante_hash=h_comp,
                            fecha=fecha_str,
                            proveedor_id=pid,
                            proveedor_nombre=prov_str,
                            articulos=articulos_extraidos,
                            tipo_comprobante=tipo_comp,
                            numero_comprobante=nro_comp,
                            archivo=None
                        )
                        articulos_afectados += n_ins
                elif nro_comp:
                    # Si no hubo artículos nuevos en el comentario pero cambió el proveedor en la fila, actualiza el proveedor
                    n_act = memoria.actualizar_proveedor_en_articulos(
                        numero_comprobante=nro_comp,
                        proveedor_nombre=prov_str,
                        proveedor_id=pid
                    )
                    articulos_afectados += n_act

    finally:
        wb.close()

    return {
        "proveedores_confirmados": confirmados,
        "revisiones_procesadas": actualizados,
        "articulos_actualizados": articulos_afectados,
    }
