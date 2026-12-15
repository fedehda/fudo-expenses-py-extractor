"""Motor de fechas, metadatos EXIF/WhatsApp y análisis de correlatividad entre días."""
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from PIL import Image


@dataclass
class PistaFechaArchivo:
    fecha: date
    fuente: str      # "exif", "nombre_whatsapp", "nombre_archivo", "carpeta", "mtime"
    confianza: float # 0.0 .. 1.0
    detalle: str = ""


@dataclass
class CandidatoFecha:
    fecha: date
    fuente: str
    razon: str
    puntaje: float

    @property
    def fecha_fudo(self) -> str:
        return self.fecha.strftime("%d-%m-%Y")

    @property
    def etiqueta_ui(self) -> str:
        return f"{self.fecha_fudo} — {self.razon}"


@dataclass
class ResultadoFecha:
    fecha_final: Optional[date]
    fecha_original: Optional[date]
    origen: str               # "qr_arca", "impresa", "autocorregida_ddmm", "exif_regla", "sin_fecha_sugerida"
    fue_autocorregida: bool = False
    alertas: List[str] = field(default_factory=list)
    notas_log: List[str] = field(default_factory=list)
    candidatos: List[CandidatoFecha] = field(default_factory=list)


@dataclass
class ResumenCorrelatividad:
    desde: date
    hasta: date
    dias_cubiertos: List[date] = field(default_factory=list)
    dias_excepcion: Dict[date, str] = field(default_factory=dict)
    huecos: List[date] = field(default_factory=list)
    detalle_por_dia: Dict[date, Dict[str, Any]] = field(default_factory=dict)

    @property
    def cobertura_pct(self) -> float:
        esperados = len(self.dias_cubiertos) + len(self.huecos)
        if esperados == 0:
            return 100.0
        return round((len(self.dias_cubiertos) / esperados) * 100.0, 1)


_FECHA_MINIMA_VALIDA = date(2020, 1, 1)

# Patrones de fecha explícitos en nombres de archivos / carpetas (año 4 dígitos)
_RE_WA_IMG = re.compile(r"(?:IMG|VID)[-_](\d{4})(\d{2})(\d{2})[-_]WA\d+", re.IGNORECASE)
_RE_WA_TXT = re.compile(r"WhatsApp\s+(?:Image|Video)\s+(\d{4})[-_](\d{2})[-_](\d{2})", re.IGNORECASE)
_RE_YMD = re.compile(r"(?<!\d)(20\d{2})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)")
_RE_DMY = re.compile(r"(?<!\d)(\d{2})[-_.](\d{2})[-_.](20\d{2})(?!\d)")


def _safe_date(y: int, m: int, d: int, hoy: date) -> Optional[date]:
    try:
        dt = date(y, m, d)
    except ValueError:
        return None
    if dt < _FECHA_MINIMA_VALIDA or dt > hoy:
        return None
    return dt


def _extraer_fechas_texto(texto: str, hoy: date) -> List[Tuple[date, str, float, str]]:
    """Extrae posibles fechas de un nombre de archivo o carpeta."""
    encontradas: List[Tuple[date, str, float, str]] = []
    if not texto:
        return encontradas

    for m in _RE_WA_IMG.finditer(texto):
        dt = _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)), hoy)
        if dt:
            encontradas.append((dt, "nombre_whatsapp", 0.90, f"Nombre WhatsApp ({m.group(0)})"))

    for m in _RE_WA_TXT.finditer(texto):
        dt = _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)), hoy)
        if dt:
            encontradas.append((dt, "nombre_whatsapp", 0.90, f"Nombre WhatsApp ({m.group(0)})"))

    for m in _RE_YMD.finditer(texto):
        dt = _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)), hoy)
        if dt:
            encontradas.append((dt, "nombre_archivo", 0.88, f"Fecha en nombre ({m.group(0)})"))

    for m in _RE_DMY.finditer(texto):
        dt = _safe_date(int(m.group(3)), int(m.group(2)), int(m.group(1)), hoy)
        if dt:
            encontradas.append((dt, "nombre_archivo", 0.88, f"Fecha en nombre ({m.group(0)})"))

    return encontradas


def _leer_fecha_exif(ruta: Path, hoy: date) -> Optional[Tuple[date, str]]:
    """Lee EXIF DateTimeOriginal / DateTimeDigitized / DateTime directamente del archivo."""
    if ruta.suffix.lower() in (".pdf", ".bmp"):
        return None
    try:
        with Image.open(ruta) as img:
            exif = img.getexif()
            if not exif:
                return None
            # Revisar IFD Exif específico (0x8769) primero si existe, y luego el IFD principal
            candidatos_tag: List[Tuple[str, str]] = []
            try:
                ifd_exif = exif.get_ifd(0x8769)
            except Exception:
                ifd_exif = {}

            for fuente_dict, etiq in ((ifd_exif, "EXIF"), (exif, "EXIF")):
                for tag_id, tag_nom in (
                    (36867, "DateTimeOriginal"),
                    (36868, "DateTimeDigitized"),
                    (306, "DateTime"),
                ):
                    val = fuente_dict.get(tag_id) if fuente_dict else None
                    if val:
                        candidatos_tag.append((str(val).strip(), f"{etiq} {tag_nom}"))

            for raw_val, desc in candidatos_tag:
                m = re.match(r"^(20\d{2})[:\-](\d{2})[:\-](\d{2})", raw_val)
                if m:
                    dt = _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)), hoy)
                    if dt:
                        return dt, desc
    except Exception:
        return None
    return None


def extraer_pistas_fecha_archivo(ruta: Path, hoy: Optional[date] = None) -> List[PistaFechaArchivo]:
    """Recopila pistas de fecha de EXIF, nombre de archivo (WhatsApp), carpeta y mtime."""
    hoy_ref = hoy or date.today()
    pistas: List[PistaFechaArchivo] = []
    vistos: Set[Tuple[date, str]] = set()

    def _agregar(dt: date, fuente: str, conf: float, detalle: str):
        clave = (dt, fuente)
        if clave not in vistos:
            vistos.add(clave)
            pistas.append(PistaFechaArchivo(fecha=dt, fuente=fuente, confianza=conf, detalle=detalle))

    # 1. Nombre del archivo (incluye WhatsApp IMG-YYYYMMDD-WA... / WhatsApp Image YYYY-MM-DD)
    for dt, fuente, conf, det in _extraer_fechas_texto(ruta.stem, hoy_ref):
        _agregar(dt, fuente, conf, det)

    # 2. Metadatos EXIF directos de la imagen original
    if ruta.exists() and ruta.is_file():
        exif_res = _leer_fecha_exif(ruta, hoy_ref)
        if exif_res:
            dt_ex, det_ex = exif_res
            _agregar(dt_ex, "exif", 0.92, f"Foto {det_ex}")

    # 3. Carpeta contenedora (ej. comprobantes_2026-12-10/)
    if ruta.parent and ruta.parent.name and ruta.parent.name.lower() not in ("input_tickets", "procesados"):
        for dt, _f, _c, det in _extraer_fechas_texto(ruta.parent.name, hoy_ref):
            _agregar(dt, "carpeta", 0.70, f"Carpeta '{ruta.parent.name}'")

    # 4. Fecha de modificación del archivo (baja confianza)
    if ruta.exists() and ruta.is_file():
        try:
            dt_m = datetime.fromtimestamp(ruta.stat().st_mtime).date()
            if _FECHA_MINIMA_VALIDA <= dt_m <= hoy_ref:
                _agregar(dt_m, "mtime", 0.30, "Fecha de archivo en disco")
        except Exception:
            pass

    pistas.sort(key=lambda p: (p.confianza, p.fecha), reverse=True)
    return pistas


def intentar_inversion_ddmm(f: Optional[date]) -> Optional[date]:
    """Si día y mes son <= 12 y distintos, devuelve la fecha invertida (MM/DD <-> DD/MM)."""
    if f is None:
        return None
    if f.day == f.month or f.day > 12 or f.month > 12:
        return None
    try:
        return date(f.year, f.day, f.month)
    except ValueError:
        return None


def analizar_correlatividad(
    fechas_cubiertas: Iterable[date],
    dias_excepcion: Dict[date, str],
    desde: date,
    hasta: date,
) -> ResumenCorrelatividad:
    """Analiza cobertura día por día entre `desde` y `hasta`, respetando días de excepción (francos)."""
    if hasta < desde:
        desde, hasta = hasta, desde

    set_cubiertas = {f for f in fechas_cubiertas if desde <= f <= hasta}
    set_excepciones = {f: tipo for f, tipo in dias_excepcion.items() if desde <= f <= hasta}

    cubiertos: List[date] = []
    huecos: List[date] = []
    detalle: Dict[date, Dict[str, Any]] = {}

    cur = desde
    while cur <= hasta:
        if cur in set_cubiertas:
            cubiertos.append(cur)
            detalle[cur] = {"estado": "cubierto", "excepcion": set_excepciones.get(cur)}
        elif cur in set_excepciones:
            detalle[cur] = {"estado": "excepcion", "excepcion": set_excepciones[cur]}
        else:
            huecos.append(cur)
            detalle[cur] = {"estado": "hueco", "excepcion": None}
        cur += timedelta(days=1)

    return ResumenCorrelatividad(
        desde=desde,
        hasta=hasta,
        dias_cubiertos=cubiertos,
        dias_excepcion=set_excepciones,
        huecos=huecos,
        detalle_por_dia=detalle,
    )


def _en_ventana(
    f: date,
    hoy: date,
    max_dias: int,
    *,
    exigir_mes_actual: bool = False,
) -> bool:
    if f > hoy or (hoy - f).days > max_dias:
        return False
    if exigir_mes_actual and (f.year != hoy.year or f.month != hoy.month):
        return False
    return True


def _dia_en_mes_actual(f: Optional[date], hoy: date) -> Optional[date]:
    """Reconstruye la fecha manteniendo el día pero forzando año y mes en curso."""
    if f is None:
        return None
    try:
        return date(hoy.year, hoy.month, f.day)
    except ValueError:
        return None


def convertir_fecha_mes_en_curso(
    fecha_origen: Optional[date] = None,
    *,
    pistas_archivo: Optional[List[PistaFechaArchivo]] = None,
    fechas_cubiertas_proveedor: Iterable[date] = (),
    es_proveedor_recurrente: bool = False,
    dias_excepcion: Optional[Dict[date, str]] = None,
    fechas_lote: Iterable[date] = (),
    fechas_lote_proveedor: Iterable[date] = (),
    max_dias_atras: int = 7,
    exigir_mes_actual: bool = True,
    hoy: Optional[date] = None,
) -> Tuple[date, str]:
    """Convierte una fecha ausente o errónea al año y mes en curso dentro de `max_dias_atras` días."""
    hoy_ref = hoy or date.today()
    pistas = list(pistas_archivo or [])
    excepciones = dict(dias_excepcion or {})
    cub_prov = set(fechas_cubiertas_proveedor)
    lote_todas = list(fechas_lote)
    lote_prov = set(fechas_lote_proveedor)

    # 1. Pista fuerte del archivo (EXIF / WhatsApp) dentro de ventana del mes actual
    for p in pistas:
        if p.confianza >= 0.80 and p.fecha not in excepciones:
            if _en_ventana(p.fecha, hoy_ref, max_dias_atras, exigir_mes_actual=exigir_mes_actual):
                return p.fecha, f"Conversor mes actual ({p.detalle or p.fuente})"

    # 2. Hueco de proveedor recurrente dentro de ventana del mes actual
    vistas_prov = cub_prov | lote_prov
    if es_proveedor_recurrente and vistas_prov:
        inicio_v = hoy_ref - timedelta(days=max_dias_atras)
        if exigir_mes_actual:
            inicio_v = max(inicio_v, hoy_ref.replace(day=1))
        res_prov = analizar_correlatividad(vistas_prov, excepciones, inicio_v, hoy_ref)
        huecos = [
            h for h in sorted(res_prov.huecos, reverse=True)
            if _en_ventana(h, hoy_ref, max_dias_atras, exigir_mes_actual=exigir_mes_actual)
        ]
        if huecos:
            return huecos[0], "Conversor mes actual (hueco de proveedor recurrente)"

    # 3. Día de la fecha leída proyectado al año/mes en curso (si cae en la semana reciente)
    cand_dia = _dia_en_mes_actual(fecha_origen, hoy_ref)
    if cand_dia and cand_dia not in excepciones:
        if _en_ventana(cand_dia, hoy_ref, max_dias_atras, exigir_mes_actual=exigir_mes_actual):
            return cand_dia, f"Conversor mes actual (día {cand_dia.day:02d} en {hoy_ref.strftime('%m-%Y')})"

    # 4. Fecha predominante del lote dentro de ventana del mes actual
    validas_lote = [
        f for f in lote_todas
        if f not in excepciones and _en_ventana(f, hoy_ref, max_dias_atras, exigir_mes_actual=exigir_mes_actual)
    ]
    if validas_lote:
        f_moda, _ = Counter(validas_lote).most_common(1)[0]
        return f_moda, "Conversor mes actual (fecha predominante del lote)"

    # 5. Hoy o último día válido dentro de los últimos `max_dias_atras` días sin ser franco
    for offset in range(max(0, max_dias_atras) + 1):
        cand = hoy_ref - timedelta(days=offset)
        if cand in excepciones:
            continue
        if _en_ventana(cand, hoy_ref, max_dias_atras, exigir_mes_actual=exigir_mes_actual):
            etiq = "fecha de hoy" if offset == 0 else f"hace {offset} día(s)"
            return cand, f"Conversor mes actual ({etiq})"

    return hoy_ref, "Conversor mes actual (respaldo hoy)"


def _agregar_candidato(
    mapa: Dict[date, CandidatoFecha],
    f: date,
    fuente: str,
    razon: str,
    puntaje: float,
):
    prev = mapa.get(f)
    if prev is None or puntaje > prev.puntaje:
        mapa[f] = CandidatoFecha(fecha=f, fuente=fuente, razon=razon, puntaje=round(puntaje, 3))


def evaluar_fecha_comprobante(
    *,
    fecha_extraida: Optional[date],
    tiene_qr: bool,
    pistas_archivo: Optional[List[PistaFechaArchivo]] = None,
    fechas_cubiertas_global: Iterable[date] = (),
    fechas_cubiertas_proveedor: Iterable[date] = (),
    es_proveedor_recurrente: bool = False,
    dias_excepcion: Optional[Dict[date, str]] = None,
    fechas_lote: Iterable[date] = (),
    fechas_lote_proveedor: Iterable[date] = (),
    politica_fecha: Optional[str] = None,
    max_dias: int = 21,
    max_dias_sin_fecha: int = 7,
    conversor_mes_actual_sin_fecha: bool = True,
    autocorregir_ddmm: bool = True,
    hoy: Optional[date] = None,
) -> ResultadoFecha:
    """Evalúa, valida, autocorrige (DD/MM) o sugiere candidatos para la fecha de un comprobante."""
    hoy_ref = hoy or date.today()
    pistas = list(pistas_archivo or [])
    excepciones = dict(dias_excepcion or {})
    cub_global = set(fechas_cubiertas_global)
    cub_prov = set(fechas_cubiertas_proveedor)
    lote_todas = list(fechas_lote)
    lote_prov = set(fechas_lote_proveedor)

    alertas: List[str] = []
    notas_log: List[str] = []
    cands_map: Dict[date, CandidatoFecha] = {}

    def _poblar_candidatos_contexto(
        excluir_fecha: Optional[date] = None,
        *,
        ventana_dias: Optional[int] = None,
        exigir_mes_actual: bool = False,
    ):
        v_dias = max_dias if ventana_dias is None else max(0, int(ventana_dias))
        # 1. Pistas fuertes del archivo (EXIF / WhatsApp / nombre)
        for p in pistas:
            if p.fecha == excluir_fecha or p.fecha in excepciones or p.fecha > hoy_ref:
                continue
            if p.confianza >= 0.80 and _en_ventana(
                p.fecha, hoy_ref, v_dias, exigir_mes_actual=exigir_mes_actual
            ):
                _agregar_candidato(cands_map, p.fecha, p.fuente, p.detalle or p.fuente, p.confianza)

        # 2. Huecos de proveedor recurrente (prioridad muy alta para diarios)
        ventana_inicio = hoy_ref - timedelta(days=min(v_dias, 14))
        if exigir_mes_actual:
            ventana_inicio = max(ventana_inicio, hoy_ref.replace(day=1))
        vistas_prov = cub_prov | lote_prov
        if es_proveedor_recurrente and vistas_prov:
            ref_desde = max(ventana_inicio, min(vistas_prov))
            res_prov = analizar_correlatividad(vistas_prov, excepciones, ref_desde, hoy_ref)
            # Priorizar huecos recientes no cubiertos (más cercano hacia atrás sin ser franco)
            huecos_recientes = [
                h_dt for h_dt in sorted(res_prov.huecos, reverse=True)
                if _en_ventana(h_dt, hoy_ref, v_dias, exigir_mes_actual=exigir_mes_actual)
            ]
            for idx_h, h_dt in enumerate(huecos_recientes[:4]):
                if h_dt == excluir_fecha:
                    continue
                boost = 0.06 if any(p.fecha == h_dt for p in pistas if p.confianza >= 0.70) else 0.0
                score = max(0.65, 0.87 - idx_h * 0.05) + boost
                _agregar_candidato(
                    cands_map,
                    h_dt,
                    "hueco_proveedor",
                    "Hueco libre del proveedor (recurrente)",
                    score,
                )

        # 3. Huecos globales entre fechas del lote e historial
        vistas_todas = cub_global | set(lote_todas)
        if lote_todas:
            en_v = [
                f for f in lote_todas
                if _en_ventana(f, hoy_ref, v_dias, exigir_mes_actual=exigir_mes_actual)
            ]
            lote_min = min(en_v) if en_v else None
            lote_max = max(f for f in lote_todas if f <= hoy_ref) if any(f <= hoy_ref for f in lote_todas) else None
            if lote_min and lote_max and lote_min <= lote_max:
                res_glob = analizar_correlatividad(vistas_todas, excepciones, lote_min, lote_max)
                for h_dt in sorted(res_glob.huecos, reverse=True)[:3]:
                    if h_dt == excluir_fecha:
                        continue
                    if not _en_ventana(h_dt, hoy_ref, v_dias, exigir_mes_actual=exigir_mes_actual):
                        continue
                    _agregar_candidato(
                        cands_map,
                        h_dt,
                        "hueco_lote",
                        "Hueco correlativo del rango del lote",
                        0.68,
                    )

        # 4. Fecha más frecuente del lote
        validas_lote = [
            f for f in lote_todas
            if _en_ventana(f, hoy_ref, v_dias, exigir_mes_actual=exigir_mes_actual)
            and f not in excepciones
            and f != excluir_fecha
        ]
        if validas_lote:
            f_moda, _cnt = Counter(validas_lote).most_common(1)[0]
            _agregar_candidato(cands_map, f_moda, "moda_lote", "Fecha predominante del lote actual", 0.58)

        # 5. Pistas débiles (carpeta / mtime)
        for p in pistas:
            if p.fecha == excluir_fecha or p.fecha in excepciones or p.fecha > hoy_ref:
                continue
            if p.confianza < 0.80 and _en_ventana(
                p.fecha, hoy_ref, v_dias, exigir_mes_actual=exigir_mes_actual
            ):
                _agregar_candidato(cands_map, p.fecha, p.fuente, p.detalle or p.fuente, p.confianza)

    def _ordenar_candidatos() -> List[CandidatoFecha]:
        return sorted(cands_map.values(), key=lambda c: (c.puntaje, c.fecha), reverse=True)

    # ------------------------------------------------------------------ CASO 1: QR ARCA (fuente fiscal autoritativa)
    if tiene_qr and fecha_extraida is not None:
        if fecha_extraida > hoy_ref:
            alertas.append(f"Fecha futura en QR ARCA ({fecha_extraida.strftime('%d-%m-%Y')})")
        elif (hoy_ref - fecha_extraida).days > max_dias and politica_fecha != "ignorar_antiguedad":
            alertas.append(
                f"Comprobante de hace {(hoy_ref - fecha_extraida).days} días (máx. {max_dias})"
            )
        if fecha_extraida in excepciones:
            tipo_exc = excepciones[fecha_extraida]
            alertas.append(
                f"La fecha {fecha_extraida.strftime('%d-%m-%Y')} cae en un día marcado como '{tipo_exc}'"
            )
        return ResultadoFecha(
            fecha_final=fecha_extraida,
            fecha_original=fecha_extraida,
            origen="qr_arca",
            fue_autocorregida=False,
            alertas=alertas,
            notas_log=notas_log,
            candidatos=[],
        )

    # ------------------------------------------------------------------ CASO 2A: Regla 'convertir_mes_actual' (ej. Abuelo Francisco)
    if politica_fecha == "convertir_mes_actual":
        _poblar_candidatos_contexto(
            excluir_fecha=fecha_extraida,
            ventana_dias=max_dias_sin_fecha,
            exigir_mes_actual=True,
        )
        fecha_conv, razon_conv = convertir_fecha_mes_en_curso(
            fecha_origen=fecha_extraida,
            pistas_archivo=pistas,
            fechas_cubiertas_proveedor=cub_prov,
            es_proveedor_recurrente=es_proveedor_recurrente,
            dias_excepcion=excepciones,
            fechas_lote=lote_todas,
            fechas_lote_proveedor=lote_prov,
            max_dias_atras=max_dias_sin_fecha,
            exigir_mes_actual=True,
            hoy=hoy_ref,
        )
        orig_txt = fecha_extraida.strftime("%d-%m-%Y") if fecha_extraida else "sin fecha"
        notas_log.append(
            f"Fecha convertida por regla ({orig_txt} -> {fecha_conv.strftime('%d-%m-%Y')}): {razon_conv}"
        )
        return ResultadoFecha(
            fecha_final=fecha_conv,
            fecha_original=fecha_extraida,
            origen="convertida_mes_actual",
            fue_autocorregida=(fecha_extraida != fecha_conv),
            alertas=[],
            notas_log=notas_log,
            candidatos=_ordenar_candidatos(),
        )

    # ------------------------------------------------------------------ CASO 2: Regla explícita 'forzar_exif'
    if politica_fecha == "forzar_exif":
        pista_fuerte = next(
            (p for p in pistas if p.confianza >= 0.80 and _en_ventana(p.fecha, hoy_ref, max_dias) and p.fecha not in excepciones),
            None,
        )
        if pista_fuerte:
            notas_log.append(
                f"Fecha tomada por regla de foto/EXIF: {pista_fuerte.fecha.strftime('%d-%m-%Y')} ({pista_fuerte.detalle})"
            )
            return ResultadoFecha(
                fecha_final=pista_fuerte.fecha,
                fecha_original=fecha_extraida,
                origen="exif_regla",
                fue_autocorregida=(fecha_extraida != pista_fuerte.fecha),
                alertas=[],
                notas_log=notas_log,
                candidatos=[],
            )

    # ------------------------------------------------------------------ CASO 3: La IA/OCR leyó una fecha
    if fecha_extraida is not None:
        es_futura = fecha_extraida > hoy_ref
        dias_atras = (hoy_ref - fecha_extraida).days
        es_muy_antigua = dias_atras > max_dias
        inv = intentar_inversion_ddmm(fecha_extraida)
        inv_valida = inv is not None and _en_ventana(inv, hoy_ref, max_dias)

        if es_futura or es_muy_antigua:
            # 3A) ¿Invertir DD/MM corrige la fecha y cae en ventana sin pisar un franco?
            if inv_valida:
                if autocorregir_ddmm and inv not in excepciones:
                    notas_log.append(
                        f"Fecha autocorregida DD/MM: {fecha_extraida.strftime('%d-%m-%Y')} -> "
                        f"{inv.strftime('%d-%m-%Y')} (fuera de ventana/futura al leerse invertida)"
                    )
                    return ResultadoFecha(
                        fecha_final=inv,
                        fecha_original=fecha_extraida,
                        origen="autocorregida_ddmm",
                        fue_autocorregida=True,
                        alertas=[],
                        notas_log=notas_log,
                        candidatos=[],
                    )
                _agregar_candidato(
                    cands_map,
                    inv,
                    "inversion_ddmm",
                    "Inversión DD/MM" + (" (cae en franco marcado)" if inv in excepciones else ""),
                    0.95 if inv not in excepciones else 0.45,
                )

            # 3B) ¿Año mal leído (impresora vieja o dígito de año confundido)?
            if fecha_extraida.year != hoy_ref.year:
                try:
                    cand_anio = date(hoy_ref.year, fecha_extraida.month, fecha_extraida.day)
                except ValueError:
                    cand_anio = None
                if cand_anio and _en_ventana(cand_anio, hoy_ref, max_dias) and cand_anio not in excepciones:
                    _agregar_candidato(
                        cands_map,
                        cand_anio,
                        "anio_corregido",
                        f"Mismo día/mes en {hoy_ref.year} (posible año mal impreso)",
                        0.89,
                    )

            _poblar_candidatos_contexto(excluir_fecha=fecha_extraida)
            if es_futura:
                alertas.append(f"Fecha futura ({fecha_extraida.strftime('%d-%m-%Y')})")
            elif politica_fecha != "ignorar_antiguedad":
                alertas.append(f"Comprobante de hace {dias_atras} días (máx. {max_dias})")

            if inv is not None and inv in excepciones and not inv_valida:
                pass
            return ResultadoFecha(
                fecha_final=fecha_extraida,
                fecha_original=fecha_extraida,
                origen="impresa",
                fue_autocorregida=False,
                alertas=alertas,
                notas_log=notas_log,
                candidatos=_ordenar_candidatos(),
            )

        # Fecha dentro de la ventana normal [hoy - max_dias, hoy]
        if fecha_extraida in excepciones:
            tipo_exc = excepciones[fecha_extraida]
            alertas.append(
                f"La fecha {fecha_extraida.strftime('%d-%m-%Y')} cae en un día marcado como '{tipo_exc}'"
            )
            if inv_valida and inv not in excepciones:
                _agregar_candidato(
                    cands_map,
                    inv,
                    "inversion_ddmm",
                    "Inversión DD/MM (evita día marcado como franco)",
                    0.91,
                )
            _poblar_candidatos_contexto(excluir_fecha=fecha_extraida)
            return ResultadoFecha(
                fecha_final=fecha_extraida,
                fecha_original=fecha_extraida,
                origen="impresa",
                fue_autocorregida=False,
                alertas=alertas,
                notas_log=notas_log,
                candidatos=_ordenar_candidatos(),
            )

        # Adicional: si es proveedor recurrente y esa fecha YA estaba cubierta por el proveedor,
        # y al invertir DD/MM cae en un hueco libre dentro de ventana, advertir si podría estar invertida
        if es_proveedor_recurrente and fecha_extraida in (cub_prov | lote_prov) and inv_valida and inv not in excepciones:
            if inv not in (cub_prov | lote_prov):
                _agregar_candidato(
                    cands_map,
                    inv,
                    "inversion_ddmm",
                    "Inversión DD/MM (cubre hueco del proveedor)",
                    0.90,
                )
                alertas.append(
                    f"Fecha {fecha_extraida.strftime('%d-%m-%Y')} repetida para proveedor recurrente; "
                    f"¿podría ser {inv.strftime('%d-%m-%Y')}?"
                )
                return ResultadoFecha(
                    fecha_final=fecha_extraida,
                    fecha_original=fecha_extraida,
                    origen="impresa",
                    fue_autocorregida=False,
                    alertas=alertas,
                    notas_log=notas_log,
                    candidatos=_ordenar_candidatos(),
                )

        return ResultadoFecha(
            fecha_final=fecha_extraida,
            fecha_original=fecha_extraida,
            origen="impresa",
            fue_autocorregida=False,
            alertas=[],
            notas_log=notas_log,
            candidatos=[],
        )

    # ------------------------------------------------------------------ CASO 4: Sin fecha legible
    v_sin_fecha = max_dias_sin_fecha if conversor_mes_actual_sin_fecha else max_dias
    _poblar_candidatos_contexto(
        ventana_dias=v_sin_fecha,
        exigir_mes_actual=conversor_mes_actual_sin_fecha,
    )
    candidatos = _ordenar_candidatos()

    if politica_fecha == "usar_exif_si_falta":
        pista_fuerte = next(
            (
                p for p in pistas
                if p.confianza >= 0.80
                and _en_ventana(
                    p.fecha,
                    hoy_ref,
                    v_sin_fecha,
                    exigir_mes_actual=conversor_mes_actual_sin_fecha,
                )
                and p.fecha not in excepciones
            ),
            None,
        )
        if pista_fuerte:
            notas_log.append(
                f"Fecha aplicada por regla (sin fecha impresa -> {pista_fuerte.detalle}): "
                f"{pista_fuerte.fecha.strftime('%d-%m-%Y')}"
            )
            return ResultadoFecha(
                fecha_final=pista_fuerte.fecha,
                fecha_original=None,
                origen="exif_regla",
                fue_autocorregida=True,
                alertas=[],
                notas_log=notas_log,
                candidatos=candidatos,
            )

    if candidatos:
        fecha_sugerida = candidatos[0].fecha
        razon_sug = candidatos[0].razon
    elif conversor_mes_actual_sin_fecha:
        fecha_sugerida, razon_sug = convertir_fecha_mes_en_curso(
            fecha_origen=None,
            pistas_archivo=pistas,
            fechas_cubiertas_proveedor=cub_prov,
            es_proveedor_recurrente=es_proveedor_recurrente,
            dias_excepcion=excepciones,
            fechas_lote=lote_todas,
            fechas_lote_proveedor=lote_prov,
            max_dias_atras=max_dias_sin_fecha,
            exigir_mes_actual=True,
            hoy=hoy_ref,
        )
    else:
        fecha_sugerida = hoy_ref
        razon_sug = ""

    if candidatos:
        alertas.append(
            f"Comprobante sin fecha legible (convertida a {fecha_sugerida.strftime('%d-%m-%Y')}: {razon_sug})"
        )
    elif conversor_mes_actual_sin_fecha:
        alertas.append(
            f"Comprobante sin fecha legible (convertida a {fecha_sugerida.strftime('%d-%m-%Y')}: {razon_sug})"
        )
    else:
        alertas.append("Comprobante sin fecha legible (confirmar fecha)")

    return ResultadoFecha(
        fecha_final=fecha_sugerida,
        fecha_original=None,
        origen="sin_fecha_sugerida",
        fue_autocorregida=False,
        alertas=alertas,
        notas_log=notas_log,
        candidatos=candidatos,
    )
