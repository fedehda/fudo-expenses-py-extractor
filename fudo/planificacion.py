"""Motor puro de memoria de artículos, frecuencias de pedidos y presupuesto semanal para bajar deudas."""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from statistics import median
from typing import Any, Dict, Iterable, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .precios import normalizar_producto
from .validaciones import normalizar_texto, parsear_fecha

_DIAS_CORTOS = ("Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom")


@dataclass
class EstadisticaArticuloPedido:
    producto_normalizado: str
    nombre_mostrar: str
    proveedor_principal: str
    unidad_medida: str
    total_pedidos: int
    gap_promedio_dias: Optional[float]
    gap_mediana_dias: Optional[float]
    frecuencia_label: str
    cantidad_total: float
    cantidad_prom_pedido: float
    cantidad_semanal_prom: float
    gasto_total: float
    gasto_semanal_prom: float
    gasto_mensual_proy: float
    ultima_compra_iso: str
    dias_desde_ultima: int
    proxima_estimada_iso: Optional[str]
    estado_pedido: str  # "Atrasado" | "Pedir pronto" | "En fecha" | "Sin patrón"


@dataclass
class EstadisticaProveedorPedido:
    proveedor_norm: str
    proveedor_nombre: str
    pedidos_count: int
    gap_promedio_dias: Optional[float]
    gap_mediana_dias: Optional[float]
    frecuencia_detectada: str
    frecuencia_esperada: str
    dias_habituales: str
    ticket_promedio: float
    gasto_total: float
    gasto_semanal_prom: float
    gasto_mensual_proy: float
    ultima_compra_iso: str
    dias_desde_ultima: int
    proxima_estimada_iso: Optional[str]
    estado_pedido: str
    saldo_deuda: float = 0.0
    fuente_deuda: str = "-"  # "Fudo" | "Ticket" | "-"
    semanas_deuda: float = 0.0


@dataclass
class SerieSemanal:
    semana_iso: str
    rango_label: str
    cantidad_pedidos: int
    cantidad_proveedores: int
    total_gasto: float
    top_proveedor: str
    variacion_vs_promedio_pct: float = 0.0


@dataclass
class PlanPagoProveedor:
    proveedor_norm: str
    proveedor_nombre: str
    frecuencia: str
    estado_pedido: str
    compra_semanal_est: float
    saldo_deuda: float
    fuente_deuda: str
    semanas_deuda: float
    cuota_deuda_semanal: float
    pago_semanal_objetivo: float
    es_meta_manual: bool
    prioridad: str  # "Alta" | "Media" | "Normal"
    nota: str = ""


@dataclass
class ResumenPresupuestoSemanal:
    horizonte_semanas: int
    pct_reduccion_deuda: float
    total_compra_semanal: float
    total_deuda: float
    total_cuota_deuda_semanal: float
    total_objetivo_semanal: float
    presupuesto_disponible: Optional[float] = None
    diferencia_vs_disponible: Optional[float] = None
    semanas_estimadas_con_disponible: Optional[float] = None
    filas: List[PlanPagoProveedor] = field(default_factory=list)


def clasificar_frecuencia(gap_dias: Optional[float]) -> str:
    if gap_dias is None:
        return "Ocasional"
    if gap_dias <= 1.5:
        return "Diario"
    if gap_dias <= 3.8:
        return "Cada 2-3 días"
    if gap_dias <= 8.5:
        return "Semanal"
    if gap_dias <= 17.0:
        return "Quincenal"
    if gap_dias <= 38.0:
        return "Mensual"
    return "Ocasional"


def _calcular_gaps_y_estado(
    fechas_unicas: List[date],
    hoy: date,
) -> Tuple[Optional[float], Optional[float], str, int, Optional[str], str]:
    """Devuelve (gap_prom, gap_med, frec_label, dias_desde_ultima, proxima_iso, estado)."""
    ordenadas = sorted(set(fechas_unicas))
    ultima = ordenadas[-1]
    dias_desde = max(0, (hoy - ultima).days)

    if len(ordenadas) < 2:
        return None, None, "Ocasional", dias_desde, None, "Sin patrón"

    gaps = [(ordenadas[i] - ordenadas[i - 1]).days for i in range(1, len(ordenadas)) if ordenadas[i] > ordenadas[i - 1]]
    if not gaps:
        return None, None, "Ocasional", dias_desde, None, "Sin patrón"

    gap_prom = round(sum(gaps) / len(gaps), 1)
    gap_med = round(float(median(gaps)), 1)
    frec = clasificar_frecuencia(gap_med)

    paso = max(1, int(round(gap_med)))
    prox = ultima + timedelta(days=paso)
    dias_hasta = (prox - hoy).days
    if dias_hasta < -max(1, int(round(gap_med * 0.25))):
        estado = "Atrasado"
    elif dias_hasta <= 2:
        estado = "Pedir pronto"
    else:
        estado = "En fecha"
    return gap_prom, gap_med, frec, dias_desde, prox.isoformat(), estado


def _semanas_ventana(fechas: List[date], desde: Optional[date], hasta: date) -> float:
    if desde is not None:
        dias = max(7, (hasta - desde).days + 1)
        return max(1.0, dias / 7.0)
    if not fechas:
        return 1.0
    dias = max(7, (hasta - min(fechas)).days + 1)
    return max(1.0, dias / 7.0)


def _fecha_item(row: Dict[str, Any]) -> Optional[date]:
    return parsear_fecha(row.get("fecha_iso") or row.get("fecha"))


def _en_rango(dt: Optional[date], desde: Optional[date], hasta: Optional[date]) -> bool:
    if dt is None:
        return False
    if desde is not None and dt < desde:
        return False
    if hasta is not None and dt > hasta:
        return False
    return True


def calcular_frecuencia_articulos(
    articulos: Iterable[Dict[str, Any]],
    *,
    desde_iso: Optional[str] = None,
    hasta_iso: Optional[str] = None,
    hoy: Optional[date] = None,
) -> List[EstadisticaArticuloPedido]:
    """Calcula frecuencia real de compra, cantidades y gasto semanal por artículo."""
    hoy_ref = hoy or date.today()
    desde_dt = parsear_fecha(desde_iso) if desde_iso else None
    hasta_dt = parsear_fecha(hasta_iso) if hasta_iso else hoy_ref

    grupos: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    todas_fechas: List[date] = []
    for raw in articulos:
        d = raw if isinstance(raw, dict) else vars(raw)
        dt = _fecha_item(d)
        if not _en_rango(dt, desde_dt, hasta_dt):
            continue
        pn = normalizar_producto(d.get("producto_normalizado") or d.get("producto_original") or "")
        if not pn:
            continue
        row = dict(d)
        row["_dt"] = dt
        grupos[pn].append(row)
        if dt is not None:
            todas_fechas.append(dt)

    if not grupos:
        return []

    semanas = _semanas_ventana(todas_fechas, desde_dt, hasta_dt or hoy_ref)
    resultados: List[EstadisticaArticuloPedido] = []

    for pn, rows in grupos.items():
        rows.sort(key=lambda r: r["_dt"])
        nombre_mostrar = str(rows[-1].get("producto_original") or pn).strip()
        provs = Counter(str(r.get("proveedor_nombre") or "Sin identificar").strip() for r in rows)
        prov_princ = provs.most_common(1)[0][0]
        unids = Counter(str(r.get("unidad_medida") or "").strip() for r in rows if r.get("unidad_medida"))
        unidad = unids.most_common(1)[0][0] if unids else "un"

        hashes = {str(r.get("comprobante_hash") or f"{r['_dt']}_{i}") for i, r in enumerate(rows)}
        total_pedidos = len(hashes)
        fechas_unicas = [r["_dt"] for r in rows if r["_dt"] is not None]
        gap_prom, gap_med, frec, dias_desde, prox_iso, estado = _calcular_gaps_y_estado(fechas_unicas, hoy_ref)

        cant_total = round(sum(float(r.get("cantidad_numerica") or 0.0) for r in rows), 2)
        cant_prom = round(cant_total / total_pedidos, 2) if total_pedidos > 0 else 0.0
        cant_sem = round(cant_total / semanas, 2)

        gasto_total = round(sum(float(r.get("importe_total") or 0.0) for r in rows), 2)
        gasto_sem = round(gasto_total / semanas, 2)
        gasto_mes = round(gasto_sem * 4.33, 2)

        resultados.append(
            EstadisticaArticuloPedido(
                producto_normalizado=pn,
                nombre_mostrar=nombre_mostrar,
                proveedor_principal=prov_princ,
                unidad_medida=unidad,
                total_pedidos=total_pedidos,
                gap_promedio_dias=gap_prom,
                gap_mediana_dias=gap_med,
                frecuencia_label=frec,
                cantidad_total=cant_total,
                cantidad_prom_pedido=cant_prom,
                cantidad_semanal_prom=cant_sem,
                gasto_total=gasto_total,
                gasto_semanal_prom=gasto_sem,
                gasto_mensual_proy=gasto_mes,
                ultima_compra_iso=max(fechas_unicas).isoformat(),
                dias_desde_ultima=dias_desde,
                proxima_estimada_iso=prox_iso,
                estado_pedido=estado,
            )
        )

    orden_estado = {"Atrasado": 0, "Pedir pronto": 1, "En fecha": 2, "Sin patrón": 3}
    resultados.sort(key=lambda r: (orden_estado.get(r.estado_pedido, 9), -r.gasto_semanal_prom, r.nombre_mostrar))
    return resultados


def calcular_frecuencia_proveedores(
    comprobantes: Iterable[Dict[str, Any]],
    proveedores_mem: Iterable[Dict[str, Any]] = (),
    proveedores_fudo_cache: Iterable[Dict[str, Any]] = (),
    *,
    desde_iso: Optional[str] = None,
    hasta_iso: Optional[str] = None,
    hoy: Optional[date] = None,
) -> List[EstadisticaProveedorPedido]:
    """Calcula frecuencia real, días habituales, $/semana y deuda Cta. Cte. por proveedor."""
    hoy_ref = hoy or date.today()
    desde_dt = parsear_fecha(desde_iso) if desde_iso else None
    hasta_dt = parsear_fecha(hasta_iso) if hasta_iso else hoy_ref

    frec_esp_map: Dict[str, str] = {}
    for pm in proveedores_mem:
        for key_field in ("proveedor_fudo", "razon_social"):
            norm = normalizar_texto(pm.get(key_field))
            if norm:
                frec_esp_map[norm] = str(pm.get("frecuencia_esperada") or "ninguna").strip().lower()

    deuda_fudo_map: Dict[str, Tuple[float, str]] = {}
    for pf in proveedores_fudo_cache:
        norm = normalizar_texto(pf.get("nombre"))
        if norm:
            deuda_fudo_map[norm] = (round(float(pf.get("saldo_deuda") or 0.0), 2), str(pf.get("nombre") or ""))

    grupos: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    nombres_display: Dict[str, str] = {}
    todas_fechas: List[date] = []

    for c in comprobantes:
        dt = _fecha_item(c)
        if not _en_rango(dt, desde_dt, hasta_dt):
            continue
        nom = str(c.get("proveedor_display") or c.get("proveedor_nombre") or "Sin identificar").strip()
        norm = normalizar_texto(nom)
        if not norm:
            continue
        row = dict(c)
        row["_dt"] = dt
        grupos[norm].append(row)
        nombres_display[norm] = nom
        if dt is not None:
            todas_fechas.append(dt)

    # Incluir proveedores que tienen deuda sincronizada en Fudo aunque no tengan facturas en la ventana
    for norm, (deuda_val, nom_fudo) in deuda_fudo_map.items():
        if norm not in grupos and deuda_val > 0:
            grupos[norm] = []
            nombres_display[norm] = nom_fudo

    if not grupos:
        return []

    semanas = _semanas_ventana(todas_fechas, desde_dt, hasta_dt or hoy_ref)
    resultados: List[EstadisticaProveedorPedido] = []

    for norm, rows in grupos.items():
        nom = nombres_display[norm]
        frec_esp = frec_esp_map.get(norm, "ninguna")
        frec_esp_lbl = frec_esp.capitalize() if frec_esp and frec_esp != "ninguna" else "-"

        if norm in deuda_fudo_map:
            saldo_deuda = deuda_fudo_map[norm][0]
            fuente_deuda = "Fudo" if saldo_deuda > 0 else "-"
        else:
            # Respaldo: último saldo_actual positivo registrado en comprobantes del proveedor
            saldo_ticket = 0.0
            for r in sorted(rows, key=lambda x: x["_dt"], reverse=True):
                sa = r.get("saldo_actual")
                if sa is not None and float(sa or 0.0) > 0:
                    saldo_ticket = round(float(sa), 2)
                    break
            saldo_deuda = saldo_ticket
            fuente_deuda = "Ticket" if saldo_deuda > 0 else "-"

        if not rows:
            resultados.append(
                EstadisticaProveedorPedido(
                    proveedor_norm=norm,
                    proveedor_nombre=nom,
                    pedidos_count=0,
                    gap_promedio_dias=None,
                    gap_mediana_dias=None,
                    frecuencia_detectada="Sin compras",
                    frecuencia_esperada=frec_esp_lbl,
                    dias_habituales="-",
                    ticket_promedio=0.0,
                    gasto_total=0.0,
                    gasto_semanal_prom=0.0,
                    gasto_mensual_proy=0.0,
                    ultima_compra_iso="-",
                    dias_desde_ultima=0,
                    proxima_estimada_iso=None,
                    estado_pedido="Sin patrón",
                    saldo_deuda=saldo_deuda,
                    fuente_deuda=fuente_deuda,
                    semanas_deuda=0.0,
                )
            )
            continue

        fechas_unicas = [r["_dt"] for r in rows if r["_dt"] is not None]
        gap_prom, gap_med, frec, dias_desde, prox_iso, estado = _calcular_gaps_y_estado(fechas_unicas, hoy_ref)

        conteo_dias = Counter(_DIAS_CORTOS[d.weekday()] for d in fechas_unicas)
        top_dias = [d for d, _cnt in conteo_dias.most_common(3)]
        dias_hab = ", ".join(top_dias) if top_dias else "-"

        pedidos_cnt = len(rows)
        gasto_total = round(sum(float(r.get("monto") or 0.0) for r in rows), 2)
        ticket_prom = round(gasto_total / pedidos_cnt, 2) if pedidos_cnt > 0 else 0.0
        gasto_sem = round(gasto_total / semanas, 2)
        gasto_mes = round(gasto_sem * 4.33, 2)
        semanas_deuda = round(saldo_deuda / gasto_sem, 1) if (saldo_deuda > 0 and gasto_sem > 0) else 0.0

        resultados.append(
            EstadisticaProveedorPedido(
                proveedor_norm=norm,
                proveedor_nombre=nom,
                pedidos_count=pedidos_cnt,
                gap_promedio_dias=gap_prom,
                gap_mediana_dias=gap_med,
                frecuencia_detectada=frec,
                frecuencia_esperada=frec_esp_lbl,
                dias_habituales=dias_hab,
                ticket_promedio=ticket_prom,
                gasto_total=gasto_total,
                gasto_semanal_prom=gasto_sem,
                gasto_mensual_proy=gasto_mes,
                ultima_compra_iso=max(fechas_unicas).isoformat(),
                dias_desde_ultima=dias_desde,
                proxima_estimada_iso=prox_iso,
                estado_pedido=estado,
                saldo_deuda=saldo_deuda,
                fuente_deuda=fuente_deuda,
                semanas_deuda=semanas_deuda,
            )
        )

    resultados.sort(key=lambda r: (-r.saldo_deuda, -r.gasto_semanal_prom, r.proveedor_nombre))
    return resultados


def calcular_serie_semanal(
    comprobantes: Iterable[Dict[str, Any]],
    *,
    hoy: Optional[date] = None,
    semanas: int = 12,
) -> List[SerieSemanal]:
    """Agrupa gastos reales semana por semana ISO con variación frente al promedio."""
    hoy_ref = hoy or date.today()
    lunes_actual = hoy_ref - timedelta(days=hoy_ref.weekday())
    lunes_inicio = lunes_actual - timedelta(days=7 * max(0, semanas - 1))

    cubos: Dict[date, List[Dict[str, Any]]] = defaultdict(list)
    for c in comprobantes:
        dt = _fecha_item(c)
        if dt is None or dt < lunes_inicio or dt > hoy_ref:
            continue
        lun = dt - timedelta(days=dt.weekday())
        cubos[lun].append(c)

    series: List[SerieSemanal] = []
    totales_activos: List[float] = []
    for i in range(semanas):
        lun = lunes_inicio + timedelta(days=7 * i)
        dom = lun + timedelta(days=6)
        iso_y, iso_w, _ = lun.isocalendar()
        rows = cubos.get(lun, [])
        total = round(sum(float(r.get("monto") or 0.0) for r in rows), 2)
        if total > 0:
            totales_activos.append(total)

        por_prov: Dict[str, float] = defaultdict(float)
        for r in rows:
            pnom = str(r.get("proveedor_display") or r.get("proveedor_nombre") or "Sin identificar").strip()
            por_prov[pnom] += float(r.get("monto") or 0.0)
        top_prov = max(por_prov.items(), key=lambda kv: kv[1])[0] if por_prov else "-"

        series.append(
            SerieSemanal(
                semana_iso=f"{iso_y}-W{iso_w:02d}",
                rango_label=f"{lun.strftime('%d/%m')} - {dom.strftime('%d/%m')}",
                cantidad_pedidos=len(rows),
                cantidad_proveedores=len(por_prov),
                total_gasto=total,
                top_proveedor=top_prov,
            )
        )

    prom = (sum(totales_activos) / len(totales_activos)) if totales_activos else 0.0
    if prom > 0:
        for s in series:
            s.variacion_vs_promedio_pct = round(((s.total_gasto - prom) / prom) * 100.0, 1) if s.total_gasto > 0 else -100.0

    series.reverse()
    return series


def calcular_plan_pagos_semanal(
    stats_proveedores: Iterable[EstadisticaProveedorPedido],
    metas_manuales: Optional[Dict[str, Dict[str, Any]]] = None,
    *,
    horizonte_semanas: int = 8,
    pct_reduccion_deuda: float = 100.0,
    presupuesto_disponible: Optional[float] = None,
) -> ResumenPresupuestoSemanal:
    """Calcula cuánto destinar por semana para cubrir compras corrientes y reducir deudas."""
    horizonte = max(1, int(horizonte_semanas))
    pct = max(0.0, min(100.0, float(pct_reduccion_deuda)))
    metas = metas_manuales or {}

    filas: List[PlanPagoProveedor] = []
    tot_compra = 0.0
    tot_deuda = 0.0
    tot_cuota = 0.0
    tot_obj = 0.0

    for sp in stats_proveedores:
        compra_sem = round(sp.gasto_semanal_prom, 2)
        deuda = round(sp.saldo_deuda, 2)
        cuota = round((deuda * (pct / 100.0)) / horizonte, 2) if deuda > 0 else 0.0

        meta_row = metas.get(sp.proveedor_norm)
        meta_val = meta_row.get("pago_semanal_meta") if meta_row else None
        nota = str(meta_row.get("nota") or "") if meta_row else ""
        if meta_val is not None and float(meta_val) >= 0:
            obj_sem = round(float(meta_val), 2)
            es_manual = True
        else:
            obj_sem = round(compra_sem + cuota, 2)
            es_manual = False

        if deuda > 0 and (sp.semanas_deuda >= 2.0 or sp.estado_pedido == "Atrasado"):
            prioridad = "Alta"
        elif deuda > 0:
            prioridad = "Media"
        else:
            prioridad = "Normal"

        filas.append(
            PlanPagoProveedor(
                proveedor_norm=sp.proveedor_norm,
                proveedor_nombre=sp.proveedor_nombre,
                frecuencia=sp.frecuencia_detectada,
                estado_pedido=sp.estado_pedido,
                compra_semanal_est=compra_sem,
                saldo_deuda=deuda,
                fuente_deuda=sp.fuente_deuda,
                semanas_deuda=sp.semanas_deuda,
                cuota_deuda_semanal=cuota,
                pago_semanal_objetivo=obj_sem,
                es_meta_manual=es_manual,
                prioridad=prioridad,
                nota=nota,
            )
        )
        tot_compra += compra_sem
        tot_deuda += deuda
        tot_cuota += cuota
        tot_obj += obj_sem

    orden_prio = {"Alta": 0, "Media": 1, "Normal": 2}
    filas.sort(key=lambda f: (orden_prio.get(f.prioridad, 9), -f.pago_semanal_objetivo, f.proveedor_nombre))

    tot_compra = round(tot_compra, 2)
    tot_deuda = round(tot_deuda, 2)
    tot_cuota = round(tot_cuota, 2)
    tot_obj = round(tot_obj, 2)

    dif_disp: Optional[float] = None
    sem_est: Optional[float] = None
    if presupuesto_disponible is not None and presupuesto_disponible >= 0:
        dif_disp = round(float(presupuesto_disponible) - tot_obj, 2)
        excedente_para_deuda = float(presupuesto_disponible) - tot_compra
        if tot_deuda > 0 and excedente_para_deuda > 0:
            sem_est = round((tot_deuda * (pct / 100.0)) / excedente_para_deuda, 1)

    return ResumenPresupuestoSemanal(
        horizonte_semanas=horizonte,
        pct_reduccion_deuda=pct,
        total_compra_semanal=tot_compra,
        total_deuda=tot_deuda,
        total_cuota_deuda_semanal=tot_cuota,
        total_objetivo_semanal=tot_obj,
        presupuesto_disponible=round(float(presupuesto_disponible), 2) if presupuesto_disponible is not None else None,
        diferencia_vs_disponible=dif_disp,
        semanas_estimadas_con_disponible=sem_est,
        filas=filas,
    )


def _escribir_hoja(wb: openpyxl.Workbook, nombre: str, headers: List[str], rows: List[List[Any]], first: bool = False):
    ws = wb.active if first else wb.create_sheet()
    ws.title = nombre[:31]
    hdr_fill = PatternFill(start_color="1B4F72", end_color="1B4F72", fill_type="solid")
    hdr_font = Font(color="FFFFFF", bold=True, size=10)
    for idx, h in enumerate(headers, start=1):
        c = ws.cell(row=1, column=idx, value=h)
        c.fill = hdr_fill
        c.font = hdr_font
        c.alignment = Alignment(horizontal="center", vertical="center")
    for r_idx, row in enumerate(rows, start=2):
        for c_idx, val in enumerate(row, start=1):
            ws.cell(row=r_idx, column=c_idx, value=val)
    for c_idx in range(1, len(headers) + 1):
        letter = get_column_letter(c_idx)
        max_len = max((len(str(ws.cell(row=r, column=c_idx).value or "")) for r in range(1, ws.max_row + 1)), default=10)
        ws.column_dimensions[letter].width = min(max(max_len + 3, 12), 40)


def exportar_planificacion_excel(
    ruta_destino: Path,
    resumen: ResumenPresupuestoSemanal,
    stats_provs: List[EstadisticaProveedorPedido],
    stats_arts: List[EstadisticaArticuloPedido],
    serie_semanal: List[SerieSemanal],
) -> None:
    """Exporta un libro Excel de 4 hojas: Presupuesto, Proveedores, Artículos e Histórico Semanal."""
    wb = openpyxl.Workbook()

    _escribir_hoja(
        wb,
        "Presupuesto Semanal",
        ["Prioridad", "Proveedor", "Frecuencia", "Estado", "Compra $/sem", "Deuda Cta. Cte.", "Fuente", "Sem. deuda", "Cuota deuda $/sem", "Total $/sem", "Meta manual", "Nota"],
        [
            [
                f.prioridad, f.proveedor_nombre, f.frecuencia, f.estado_pedido,
                f.compra_semanal_est, f.saldo_deuda, f.fuente_deuda, f.semanas_deuda,
                f.cuota_deuda_semanal, f.pago_semanal_objetivo,
                "Sí" if f.es_meta_manual else "No", f.nota,
            ]
            for f in resumen.filas
        ] + [[
            "TOTAL", f"Obj: -{resumen.pct_reduccion_deuda:g}% en {resumen.horizonte_semanas} sem.", "", "",
            resumen.total_compra_semanal, resumen.total_deuda, "", "",
            resumen.total_cuota_deuda_semanal, resumen.total_objetivo_semanal, "", "",
        ]],
        first=True,
    )

    _escribir_hoja(
        wb,
        "Frecuencia Proveedores",
        ["Proveedor", "Pedidos", "Cada (días)", "Frec. detectada", "Frec. esperada", "Días habituales", "Ticket prom.", "Gasto total", "$/Semana", "$/Mes proy.", "Última compra", "Próx. est.", "Estado"],
        [
            [
                p.proveedor_nombre, p.pedidos_count, p.gap_mediana_dias,
                p.frecuencia_detectada, p.frecuencia_esperada, p.dias_habituales,
                p.ticket_promedio, p.gasto_total, p.gasto_semanal_prom, p.gasto_mensual_proy,
                p.ultima_compra_iso, p.proxima_estimada_iso or "-", p.estado_pedido,
            ]
            for p in stats_provs
        ],
    )

    _escribir_hoja(
        wb,
        "Memoria Artículos",
        ["Artículo", "Proveedor princ.", "Pedidos", "Cada (días)", "Frecuencia", "Unidad", "Cant. prom./pedido", "Cant./semana", "$/Semana", "$/Mes proy.", "Última compra", "Próx. est.", "Estado"],
        [
            [
                a.nombre_mostrar, a.proveedor_principal, a.total_pedidos,
                a.gap_mediana_dias, a.frecuencia_label, a.unidad_medida,
                a.cantidad_prom_pedido, a.cantidad_semanal_prom,
                a.gasto_semanal_prom, a.gasto_mensual_proy,
                a.ultima_compra_iso, a.proxima_estimada_iso or "-", a.estado_pedido,
            ]
            for a in stats_arts
        ],
    )

    _escribir_hoja(
        wb,
        "Histórico por Semana",
        ["Semana ISO", "Rango", "Pedidos", "Proveedores", "Total ($)", "Var. vs prom. (%)", "Mayor proveedor"],
        [
            [
                s.semana_iso, s.rango_label, s.cantidad_pedidos, s.cantidad_proveedores,
                s.total_gasto, s.variacion_vs_promedio_pct, s.top_proveedor,
            ]
            for s in serie_semanal
        ],
    )

    ruta_destino = Path(ruta_destino)
    ruta_destino.parent.mkdir(parents=True, exist_ok=True)
    wb.save(ruta_destino)
    wb.close()
