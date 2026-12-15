"""Validaciones determinísticas, reconciliación tributaria y normalizaciones."""
import copy
from dataclasses import dataclass, field
from datetime import date, datetime
import re
from typing import Any, Dict, Iterable, List, Optional
import unicodedata


def solo_digitos(texto: Optional[str]) -> str:
    return "".join(ch for ch in str(texto or "") if ch.isdigit())


_RE_MILES_PUNTO = re.compile(r"^-?\d{1,3}(?:\.\d{3})+$")
_RE_MILES_COMA = re.compile(r"^-?\d{1,3}(?:,\d{3})+$")


def parsear_monto_ar(valor: Any) -> Optional[float]:
    """Parsea importes argentinos/internacionales sin confundir '.' de miles ('15.000') con decimal."""
    if valor is None:
        return None
    if isinstance(valor, (int, float)) and not isinstance(valor, bool):
        return round(float(valor), 2)

    t = str(valor).replace("$", "").replace("\u00a0", "").replace(" ", "").strip()
    if not t:
        return None

    # Mantener solo signos, dígitos, puntos y comas
    if "." in t and "," in t:
        if t.rfind(".") > t.rfind(","):
            # US: 15,000.50
            t = t.replace(",", "")
        else:
            # AR: 15.000,50
            t = t.replace(".", "").replace(",", ".")
    elif "." in t:
        if _RE_MILES_PUNTO.match(t):
            # Ej: '15.000' o '1.250.000' -> separador de miles argentino
            t = t.replace(".", "")
        elif t.count(".") > 1:
            t = t.replace(".", "")
    elif "," in t:
        if _RE_MILES_COMA.match(t):
            # Ej: '15,000' -> separador de miles US
            t = t.replace(",", "")
        elif t.count(",") > 1:
            t = t.replace(",", "")
        else:
            t = t.replace(",", ".")

    try:
        return round(float(t), 2)
    except ValueError:
        return None


def cuit_valido(cuit: Optional[str]) -> bool:
    """Dígito verificador módulo 11 de CUIT/CUIL."""
    d = solo_digitos(cuit)
    if len(d) != 11 or d[:2] not in {"20", "23", "24", "25", "26", "27", "30", "33", "34"}:
        return False
    pesos = [5, 4, 3, 2, 7, 6, 5, 4, 3, 2]
    suma = sum(int(a) * b for a, b in zip(d[:10], pesos))
    resto = 11 - (suma % 11)
    verificador = 0 if resto == 11 else (9 if resto == 10 else resto)
    return verificador == int(d[10])


def formatear_cuit(cuit: Optional[str]) -> Optional[str]:
    d = solo_digitos(cuit)
    return f"{d[:2]}-{d[2:10]}-{d[10]}" if len(d) == 11 else (cuit or None)


def parsear_fecha(texto: Optional[str]) -> Optional[date]:
    if not texto:
        return None
    t = str(texto).strip()[:10]
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d.%m.%Y"):
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            continue
    return None


def formatear_fecha_fudo(valor: object) -> str:
    """Devuelve la fecha en formato 'DD-MM-AAAA' exigido por Fudo."""
    if not valor:
        return ""
    if isinstance(valor, (datetime, date)):
        return valor.strftime("%d-%m-%Y")
    d = parsear_fecha(str(valor))
    if d:
        return d.strftime("%d-%m-%Y")
    return str(valor).strip()


def formatear_fecha_iso(valor: object) -> Optional[str]:
    """Devuelve la fecha en formato 'YYYY-MM-DD' para ordenamiento e índices SQLite, o None."""
    if not valor:
        return None
    if isinstance(valor, (datetime, date)):
        return valor.strftime("%Y-%m-%d")
    d = parsear_fecha(str(valor))
    if d:
        return d.strftime("%Y-%m-%d")
    return None


def validar_fecha(f: Optional[date], max_dias: int, hoy: Optional[date] = None) -> Optional[str]:
    """Devuelve el motivo de revisión o None si la fecha es razonable."""
    hoy = hoy or date.today()
    if f is None:
        return "Fecha no legible (se usó la de hoy)"
    if f > hoy:
        return f"Fecha futura ({f.strftime('%d-%m-%Y')})"
    if (hoy - f).days > max_dias:
        return f"Comprobante de hace {(hoy - f).days} días (máx. {max_dias})"
    return None


def _campo(obj: Any, nombre: str, defecto: Any = None) -> Any:
    if obj is None:
        return defecto
    if isinstance(obj, dict):
        return obj.get(nombre, defecto)
    return getattr(obj, nombre, defecto)


def _float_no_neg(val: Any) -> float:
    if val is None:
        return 0.0
    try:
        return round(abs(float(val)), 2)
    except (TypeError, ValueError):
        return 0.0


def _clonar_articulo(art: Any) -> Any:
    if hasattr(art, "model_copy"):
        return art.model_copy()
    if isinstance(art, dict):
        return dict(art)
    return copy.copy(art)


def _set_art(art: Any, nombre: str, valor: Any) -> None:
    if isinstance(art, dict):
        art[nombre] = valor
    else:
        setattr(art, nombre, valor)


def _prorratear_monto_en_indices(valores_base: List[float], monto_a_repartir: float) -> List[float]:
    """Reparte `monto_a_repartir` proporcionalmente con exactitud de centavos."""
    total_base = sum(valores_base)
    if not valores_base or total_base <= 0 or abs(monto_a_repartir) <= 0.005:
        return [0.0] * len(valores_base)
    repartidos = [round(monto_a_repartir * (v / total_base), 2) for v in valores_base]
    residuo = round(monto_a_repartir - sum(repartidos), 2)
    if residuo != 0:
        idx_max = max(range(len(valores_base)), key=lambda i: valores_base[i])
        repartidos[idx_max] = round(repartidos[idx_max] + residuo, 2)
    return repartidos


@dataclass
class ResultadoImpuestos:
    cuadra: bool = True
    modo: str = "directo"
    suma_articulos_base: float = 0.0
    subtotal_neto: Optional[float] = None
    iva_total: float = 0.0
    impuestos_internos: float = 0.0
    percepcion_iva: float = 0.0
    percepcion_iibb: float = 0.0
    percepcion_municipal: float = 0.0
    otros_impuestos: float = 0.0
    descuentos: float = 0.0
    percepciones_total: float = 0.0
    impuestos_totales: float = 0.0
    extra_fuera_de_items: float = 0.0
    articulos_con_impuestos: List[Any] = field(default_factory=list)
    resumen_texto: str = ""
    alerta: Optional[str] = None
    detalle_dict: Dict[str, Any] = field(default_factory=dict)


def evaluar_y_prorratear_impuestos(
    articulos: Iterable[Any],
    total: Optional[float],
    impuestos: Any = None,
) -> ResultadoImpuestos:
    """Evalúa la cuadratura matemática con IVA/internos/percepciones y prorratea en los artículos."""
    lista_orig = list(articulos or [])

    sub_neto_raw = _campo(impuestos, "subtotal_neto", None)
    subtotal_neto = round(float(sub_neto_raw), 2) if sub_neto_raw is not None else None
    iva_total = _float_no_neg(_campo(impuestos, "iva_total", 0.0))
    imp_internos = _float_no_neg(_campo(impuestos, "impuestos_internos", 0.0))
    perc_iva = _float_no_neg(_campo(impuestos, "percepcion_iva", 0.0))
    perc_iibb = _float_no_neg(_campo(impuestos, "percepcion_iibb", 0.0))
    perc_mun = _float_no_neg(_campo(impuestos, "percepcion_municipal", 0.0))
    otros_imp = _float_no_neg(_campo(impuestos, "otros_impuestos", 0.0))
    descuentos = _float_no_neg(_campo(impuestos, "descuentos", 0.0))
    incluyen_iva_hint = _campo(impuestos, "importes_articulos_incluyen_iva", None)

    percepciones_total = round(perc_iva + perc_iibb + perc_mun + otros_imp, 2)
    impuestos_totales = round(iva_total + imp_internos + percepciones_total, 2)

    # Detalle estructurado y legible
    detalle: Dict[str, Any] = {}
    partes_resumen: List[str] = []
    if subtotal_neto is not None and subtotal_neto > 0:
        detalle["subtotal_neto"] = subtotal_neto
    for k, etiq, val in (
        ("iva_total", "IVA", iva_total),
        ("impuestos_internos", "Imp. Int.", imp_internos),
        ("percepcion_iva", "Perc. IVA", perc_iva),
        ("percepcion_iibb", "IIBB", perc_iibb),
        ("percepcion_municipal", "Mun.", perc_mun),
        ("otros_impuestos", "Otros Imp.", otros_imp),
    ):
        if val > 0:
            detalle[k] = val
            partes_resumen.append(f"{etiq} ${val:,.2f}")
    if descuentos > 0:
        detalle["descuentos"] = descuentos
        partes_resumen.append(f"- Desc. ${descuentos:,.2f}")
    if impuestos_totales > 0:
        detalle["impuestos_total"] = impuestos_totales
    resumen_texto = " + ".join(partes_resumen).replace(" + - ", " - ")

    valores = [
        round(float(_campo(a, "importe")), 2)
        for a in lista_orig
        if _campo(a, "importe") is not None
    ]
    suma_base = round(sum(valores), 2) if valores else 0.0

    clonados = [_clonar_articulo(a) for a in lista_orig]

    if total is None or total <= 0 or not valores or suma_base <= 0:
        for art_c in clonados:
            if _campo(art_c, "impuestos") is None:
                _set_art(art_c, "impuestos", 0.0)
        return ResultadoImpuestos(
            cuadra=True,
            modo="sin_datos",
            suma_articulos_base=suma_base,
            subtotal_neto=subtotal_neto,
            iva_total=iva_total,
            impuestos_internos=imp_internos,
            percepcion_iva=perc_iva,
            percepcion_iibb=perc_iibb,
            percepcion_municipal=perc_mun,
            otros_impuestos=otros_imp,
            descuentos=descuentos,
            percepciones_total=percepciones_total,
            impuestos_totales=impuestos_totales,
            articulos_con_impuestos=clonados,
            resumen_texto=resumen_texto,
            detalle_dict=detalle,
        )

    total_round = round(float(total), 2)
    tol = max(10.0, total_round * 0.02)

    # Construir candidatos válidos dentro de la tolerancia y elegir el de menor error
    # Tupla: (error_abs, prioridad, modo, extra_fuera, es_iva_fallback, alicuota_fb)
    candidatos = []

    err_directo = abs(suma_base - total_round)
    if err_directo <= tol:
        prio_dir = 0 if (impuestos_totales == 0 and descuentos == 0) else 3
        candidatos.append((err_directo, prio_dir, "directo", 0.0, False, 1.0))

    if impuestos_totales > 0 or descuentos > 0:
        pred_neto = suma_base + impuestos_totales - descuentos
        err_neto = abs(pred_neto - total_round)
        if err_neto <= tol:
            prio_n = 1 if incluyen_iva_hint is False else 2
            candidatos.append((err_neto, prio_n, "neto_mas_impuestos", round(total_round - suma_base, 2), False, 1.0))

    if percepciones_total > 0 or descuentos > 0:
        pred_sub = suma_base + percepciones_total - descuentos
        err_sub = abs(pred_sub - total_round)
        if err_sub <= tol:
            prio_s = 1 if incluyen_iva_hint is True else 2
            candidatos.append((err_sub, prio_s, "subtotal_mas_percepciones", round(total_round - suma_base, 2), False, 1.0))

    if imp_internos > 0:
        pred_h1 = suma_base + iva_total + percepciones_total - descuentos
        if abs(pred_h1 - total_round) <= tol:
            candidatos.append((abs(pred_h1 - total_round), 2, "hibrido", round(total_round - suma_base, 2), False, 1.0))
        pred_h2 = suma_base + imp_internos + percepciones_total - descuentos
        if abs(pred_h2 - total_round) <= tol:
            candidatos.append((abs(pred_h2 - total_round), 2, "hibrido", round(total_round - suma_base, 2), False, 1.0))

    if subtotal_neto is not None and subtotal_neto > 0 and impuestos_totales > 0:
        pred_pie = subtotal_neto + impuestos_totales - descuentos
        err_pie = abs(pred_pie - total_round)
        if err_pie <= tol and (
            abs(suma_base - subtotal_neto) <= tol
            or abs(suma_base - (subtotal_neto + iva_total + imp_internos)) <= tol
        ):
            candidatos.append((err_pie, 2, "subtotal_neto_verificado", round(total_round - suma_base, 2), False, 1.0))

    if iva_total == 0:
        for alicuota in (1.21, 1.105):
            pred_fb = (suma_base * alicuota) + percepciones_total - descuentos
            err_fb = abs(pred_fb - total_round)
            if err_fb <= tol:
                candidatos.append((err_fb, 4, "iva_fallback", round(total_round - suma_base, 2), True, alicuota))

    alerta: Optional[str] = None
    if candidatos:
        candidatos.sort(key=lambda c: (round(c[0], 2), c[1]))
        _err, _prio, modo, extra_fuera, es_fb, aliq_fb = candidatos[0]
        cuadra = True
        if es_fb and impuestos_totales == 0:
            impuestos_totales = max(0.0, round(total_round - suma_base + descuentos, 2))
            if aliq_fb > 1.0:
                iva_total = round(suma_base * (aliq_fb - 1.0), 2)
            if impuestos_totales > 0:
                detalle.setdefault("iva_total", iva_total)
                detalle["impuestos_total"] = impuestos_totales
                if not resumen_texto:
                    resumen_texto = f"IVA est. ${iva_total:,.2f}"
    else:
        modo = "no_cuadra"
        extra_fuera = 0.0
        if len(valores) < 2 and impuestos_totales == 0 and descuentos == 0:
            cuadra = True
            modo = "sin_datos"
        else:
            cuadra = False
            if impuestos_totales > 0:
                alerta = (
                    f"Suma de artículos (${suma_base:,.2f}) + impuestos/percepciones "
                    f"(${impuestos_totales:,.2f}) no coincide con el total (${total_round:,.2f})"
                )
            else:
                alerta = f"Suma de artículos ${suma_base:,.2f} no coincide con el total ${total_round:,.2f}"

    # Prorratear impuestos (y sumar porciones faltantes a los importes) sobre ítems positivos
    idxs_pos = [
        i for i, art_c in enumerate(clonados)
        if _campo(art_c, "importe") is not None and float(_campo(art_c, "importe")) > 0
    ]
    vals_pos = [float(_campo(clonados[i], "importe")) for i in idxs_pos]

    if cuadra and idxs_pos:
        extras = _prorratear_monto_en_indices(vals_pos, extra_fuera) if abs(extra_fuera) > 0.005 else [0.0] * len(idxs_pos)
        base_imp = impuestos_totales if impuestos_totales > 0 else max(0.0, extra_fuera)
        imps = _prorratear_monto_en_indices(vals_pos, base_imp) if base_imp > 0 else [0.0] * len(idxs_pos)

        pos_map = {idx: pos for pos, idx in enumerate(idxs_pos)}
        for idx, art_c in enumerate(clonados):
            if idx not in pos_map:
                _set_art(art_c, "impuestos", 0.0)
                continue
            pos = pos_map[idx]
            imp_orig = round(float(_campo(art_c, "importe")), 2)
            imp_final = round(imp_orig + extras[pos], 2)
            _set_art(art_c, "importe", imp_final)
            _set_art(art_c, "impuestos", round(imps[pos], 2))

            if abs(extras[pos]) > 0.005:
                cant_n = _campo(art_c, "cantidad_numerica")
                if cant_n is not None and float(cant_n) > 0:
                    _set_art(art_c, "precio_unitario", round(imp_final / float(cant_n), 2))
                else:
                    _set_art(art_c, "precio_unitario", imp_final)
    else:
        for art_c in clonados:
            if _campo(art_c, "impuestos") is None:
                _set_art(art_c, "impuestos", 0.0)

    return ResultadoImpuestos(
        cuadra=cuadra,
        modo=modo,
        suma_articulos_base=suma_base,
        subtotal_neto=subtotal_neto,
        iva_total=iva_total,
        impuestos_internos=imp_internos,
        percepcion_iva=perc_iva,
        percepcion_iibb=perc_iibb,
        percepcion_municipal=perc_mun,
        otros_impuestos=otros_imp,
        descuentos=descuentos,
        percepciones_total=percepciones_total,
        impuestos_totales=impuestos_totales,
        extra_fuera_de_items=extra_fuera,
        articulos_con_impuestos=clonados,
        resumen_texto=resumen_texto,
        alerta=alerta,
        detalle_dict=detalle,
    )


def validar_total(
    importes: Iterable[Optional[float]],
    total: Optional[float],
    impuestos: Any = None,
) -> Optional[str]:
    """Compara la suma de líneas con el total considerando IVA, percepciones e impuestos."""
    items_tmp = [{"importe": v} for v in importes if v is not None]
    return evaluar_y_prorratear_impuestos(items_tmp, total, impuestos=impuestos).alerta


def normalizar_texto(texto: Optional[str]) -> str:
    t = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode("ascii").lower()
    t = re.sub(r"\b(s\.?a\.?|s\.?r\.?l\.?|s\.?a\.?s\.?|s\.?h\.?|y cia|hnos?)\b", " ", t)
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def normalizar_numero_comprobante(numero: Optional[str]) -> str:
    """'B 0003-00012345' -> '3-12345' para comparar duplicados sin depender del formato."""
    partes = [p.lstrip("0") or "0" for p in re.findall(r"\d+", str(numero or ""))]
    return "-".join(partes[-2:]) if partes else ""


def normalizar_medio_pago(texto: Optional[str], opciones: List[str]) -> Optional[str]:
    if not texto:
        return None
    t = normalizar_texto(texto)
    reglas = [
        (("efectivo", "cash", "contado"), "Efectivo"),
        (("cuenta corriente", "cta cte", "cte cte", "a pagar", "a cuenta"), "Cta. Cte."),
        (("mercadopago", "mercado pago", " mp ", "qr mp"), "MercadoPago"),
        (("payway", "posnet", "lapos", "tarjeta", "debito", "credito", "visa", "master"), "Payway"),
        (("transferencia", "transf", "cbu", "cvu", "alias"), "Transferencia"),
    ]
    tt = f" {t} "
    for claves, valor in reglas:
        if any(c in tt for c in claves) and valor in opciones:
            return valor
    for op in opciones:
        if normalizar_texto(op) == t:
            return op
    return None


PATRON_LINEA_SALDO_ACTUAL = re.compile(
    r"\b(?:saldo\s+(?:actual|final|acumulado)|nuevo\s+saldo|total\s+(?:con\s+saldo|general\s+con\s+saldo))\b"
)
PATRON_LINEA_SALDO = re.compile(
    r"\b(?:saldo\s+(?:anterior|ant|previo|inicial|pendiente|cta\s+cte|cuenta\s+corriente|actual|final|acumulado|a\s+favor)|"
    r"s\s+(?:anterior|ant)|deuda\s+(?:anterior|ant|previa)|venia|nuevo\s+saldo|"
    r"pago\s+anterior|entrega\s+a\s+cuenta|su\s+pago|total\s+(?:con\s+saldo|general\s+con\s+saldo))\b"
)


def es_linea_saldo_anterior(descripcion: Optional[str]) -> bool:
    """Devuelve True si una línea de artículo corresponde en realidad a saldo anterior/cta. cte."""
    norm = normalizar_texto(descripcion)
    return bool(norm and PATRON_LINEA_SALDO.search(norm))


@dataclass
class ResultadoSaldoAnterior:
    saldo_anterior: Optional[float] = None
    saldo_actual: Optional[float] = None
    monto_compra_sugerido: float = 0.0
    monto_con_saldo: Optional[float] = None
    fue_ajustado: bool = False
    es_cuenta_corriente: bool = False
    evidencia: Optional[str] = None
    articulos_limpios: List[Any] = field(default_factory=list)
    articulos_filtrados: List[Any] = field(default_factory=list)
    alertas: List[str] = field(default_factory=list)


def analizar_saldo_anterior(extraccion: Any, tiene_qr: bool = False) -> ResultadoSaldoAnterior:
    """Separa saldos anteriores de la compra actual y depura los artículos extraídos."""
    articulos_orig = list(getattr(extraccion, "articulos", None) or [])
    articulos_limpios: List[Any] = []
    articulos_filtrados: List[Any] = []

    saldo_ant_raw = getattr(extraccion, "saldo_anterior", None)
    saldo_ant: Optional[float] = (
        round(float(saldo_ant_raw), 2) if saldo_ant_raw is not None and float(saldo_ant_raw) != 0 else None
    )
    saldo_act_raw = getattr(extraccion, "saldo_actual", None)
    saldo_act: Optional[float] = (
        round(float(saldo_act_raw), 2) if saldo_act_raw is not None and float(saldo_act_raw) != 0 else None
    )
    evidencia = getattr(extraccion, "evidencia_saldo_anterior", None)

    for art in articulos_orig:
        desc = getattr(art, "descripcion", "") or ""
        if es_linea_saldo_anterior(desc):
            articulos_filtrados.append(art)
            imp = getattr(art, "importe", None)
            norm = normalizar_texto(desc)
            if PATRON_LINEA_SALDO_ACTUAL.search(norm):
                if saldo_act is None and imp is not None:
                    saldo_act = round(float(imp), 2)
            else:
                if saldo_ant is None and imp is not None and float(imp) != 0:
                    saldo_ant = round(float(imp), 2)
                    if not evidencia:
                        evidencia = desc.strip()
        else:
            articulos_limpios.append(art)

    es_cta_cte = bool(
        getattr(extraccion, "es_cuenta_corriente", False)
        or saldo_ant is not None
        or saldo_act is not None
        or articulos_filtrados
    )

    monto_raw = round(float(getattr(extraccion, "monto_total", None) or 0.0), 2)
    monto_compra = monto_raw
    monto_con_saldo: Optional[float] = None
    fue_ajustado = False
    alertas: List[str] = []

    if tiene_qr:
        if saldo_ant is not None:
            monto_con_saldo = saldo_act if (saldo_act is not None and saldo_act > 0) else round(monto_raw + saldo_ant, 2)
            alertas.append(
                f"Recuadro de saldo anterior detectado (${saldo_ant:,.2f}); se mantiene total fiscal QR (${monto_compra:,.2f})"
            )
    elif saldo_ant is not None and saldo_ant > 0:
        ajustado_ahora = False
        if monto_raw > saldo_ant:
            importes_limpios = [
                float(getattr(a, "importe"))
                for a in articulos_limpios
                if getattr(a, "importe", None) is not None
            ]
            suma_items = round(sum(importes_limpios), 2) if importes_limpios else None
            posible_compra = round(monto_raw - saldo_ant, 2)
            tol = max(10.0, monto_raw * 0.02)

            impuestos_ext = getattr(extraccion, "impuestos", None)

            def _coincide_con(target: float) -> bool:
                if suma_items is None or suma_items <= 0:
                    return False
                if abs(suma_items - target) <= tol:
                    return True
                if any(abs(suma_items * alicuota - target) <= tol for alicuota in (1.21, 1.105)):
                    return True
                if impuestos_ext is not None:
                    res_imp = evaluar_y_prorratear_impuestos(articulos_limpios, target, impuestos_ext)
                    if res_imp.cuadra and res_imp.modo not in ("sin_datos", "no_cuadra"):
                        return True
                return False

            cond_saldo_actual = (
                saldo_act is not None
                and saldo_act > 0
                and abs(monto_raw - saldo_act) <= tol
                and (suma_items is None or _coincide_con(posible_compra))
            )
            cond_items_restados = (
                suma_items is not None
                and suma_items > 0
                and _coincide_con(posible_compra)
                and not _coincide_con(monto_raw)
            )

            if cond_saldo_actual or cond_items_restados:
                monto_compra = posible_compra
                monto_con_saldo = monto_raw
                if saldo_act is None:
                    saldo_act = monto_raw
                fue_ajustado = True
                ajustado_ahora = True
                alertas.append(
                    f"Saldo anterior detectado (${saldo_ant:,.2f}): se separó la compra actual (${monto_compra:,.2f}) del total con saldo (${monto_con_saldo:,.2f})"
                )

        if not ajustado_ahora:
            monto_con_saldo = saldo_act if (saldo_act is not None and saldo_act > 0) else round(monto_raw + saldo_ant, 2)
            alertas.append(
                f"Saldo anterior en cuenta corriente (${saldo_ant:,.2f}) excluido del gasto (compra actual: ${monto_compra:,.2f}; saldo acumulado: ${monto_con_saldo:,.2f})"
            )
    elif saldo_ant is not None and saldo_ant < 0:
        alertas.append(
            f"Saldo a favor anterior detectado (${abs(saldo_ant):,.2f}) — verificar importe a cargar (${monto_compra:,.2f})"
        )

    if articulos_filtrados and not alertas:
        nombres_filt = ", ".join((getattr(a, "descripcion", "") or "").strip() for a in articulos_filtrados[:2])
        alertas.append(
            f"Se excluyeron líneas de saldo de cuenta corriente ({nombres_filt}); verificar monto (${monto_compra:,.2f})"
        )

    return ResultadoSaldoAnterior(
        saldo_anterior=saldo_ant,
        saldo_actual=saldo_act,
        monto_compra_sugerido=monto_compra,
        monto_con_saldo=monto_con_saldo,
        fue_ajustado=fue_ajustado,
        es_cuenta_corriente=es_cta_cte,
        evidencia=evidencia,
        articulos_limpios=articulos_limpios,
        articulos_filtrados=articulos_filtrados,
        alertas=alertas,
    )
