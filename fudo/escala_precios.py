"""Detección y reconciliación de errores de escala (x100 / x1000) en precios y totales ARS."""
import copy
from dataclasses import dataclass, field
from statistics import median
from typing import Any, Dict, Iterable, List, Optional

from .precios import normalizar_producto


@dataclass
class SugerenciaEscala:
    objetivo: str        # "monto_total" o "articulo:<idx>"
    factor: int          # 100 o 1000
    valor_actual: float
    valor_sugerido: float
    razon: str


@dataclass
class ResultadoEscala:
    monto_final: float
    articulos_finales: List[Any] = field(default_factory=list)
    fue_autocorregido: bool = False
    notas_log: List[str] = field(default_factory=list)
    alertas: List[str] = field(default_factory=list)
    sugerencias: List[SugerenciaEscala] = field(default_factory=list)


@dataclass
class AnomaliaHistorica:
    tipo: str            # "articulo" o "comprobante"
    registro_id: Any     # int (articulo id) o str (comprobante hash)
    fecha: str
    proveedor: str
    producto: str        # descripción del artículo o archivo del comprobante
    valor_actual: float
    mediana_ref: float
    factor_sugerido: int
    valor_sugerido: float
    razon: str
    comprobante_hash: Optional[str] = None


def _get_art(art: Any, campo: str, defecto: Any = None) -> Any:
    if isinstance(art, dict):
        return art.get(campo, defecto)
    return getattr(art, campo, defecto)


def _set_art(art: Any, campo: str, valor: Any) -> None:
    if isinstance(art, dict):
        art[campo] = valor
    else:
        setattr(art, campo, valor)


def _clonar_art(art: Any) -> Any:
    if hasattr(art, "model_copy"):
        return art.model_copy()
    if isinstance(art, dict):
        return dict(art)
    return copy.copy(art)


def _mediana_robusta(valores: Iterable[float]) -> Optional[float]:
    positivos = [float(v) for v in valores if v is not None and float(v) > 0]
    if not positivos:
        return None
    mayores = [v for v in positivos if v >= 100.0]
    base = mayores if mayores else positivos
    return round(float(median(base)), 2)


def reconciliar_escala_comprobante(
    *,
    monto_total: float,
    articulos: Optional[List[Any]],
    tiene_qr: bool = False,
    medianas_productos: Optional[Dict[str, float]] = None,
    mediana_proveedor: Optional[float] = None,
    umbral_monto_bajo: float = 500.0,
) -> ResultadoEscala:
    """Detecta y corrige errores de escala (2 o 3 ceros menos) con cuadratura interna y alertas históricas."""
    monto = round(float(monto_total or 0.0), 2)
    clonados = [_clonar_art(a) for a in (articulos or [])]
    notas_log: List[str] = []
    alertas: List[str] = []
    sugerencias: List[SugerenciaEscala] = []
    fue_auto = False

    # 1. Consistencia interna por línea: cantidad * precio_unitario == importe
    for idx, art in enumerate(clonados):
        cant = _get_art(art, "cantidad_numerica")
        p_unit = _get_art(art, "precio_unitario")
        imp = _get_art(art, "importe")
        if cant is None or float(cant) <= 0 or p_unit is None or float(p_unit) <= 0 or imp is None or float(imp) <= 0:
            continue
        cant_f = float(cant)
        pu_f = float(p_unit)
        imp_f = float(imp)
        esperado_pu = imp_f / cant_f

        for factor in (100, 1000):
            # Caso 1A: precio_unitario quedó x100 o x1000 menor que importe / cantidad
            if abs(pu_f * factor - esperado_pu) / esperado_pu <= 0.05:
                nuevo_pu = round(esperado_pu, 2)
                _set_art(art, "precio_unitario", nuevo_pu)
                fue_auto = True
                desc = _get_art(art, "descripcion", f"Ítem #{idx + 1}")
                notas_log.append(
                    f"Precio unitario de '{desc}' autocorregido por cantidad×importe: "
                    f"${pu_f:,.2f} -> ${nuevo_pu:,.2f}"
                )
                break
            # Caso 1B: importe quedó x100 o x1000 menor que cantidad * precio_unitario
            prod_pu = cant_f * pu_f
            if abs(imp_f * factor - prod_pu) / prod_pu <= 0.05 and (monto <= 0 or prod_pu <= monto * 1.10):
                nuevo_imp = round(imp_f * factor, 2)
                _set_art(art, "importe", nuevo_imp)
                fue_auto = True
                desc = _get_art(art, "descripcion", f"Ítem #{idx + 1}")
                notas_log.append(
                    f"Importe de '{desc}' autocorregido ×{factor} por cantidad×p.unit: "
                    f"${imp_f:,.2f} -> ${nuevo_imp:,.2f}"
                )
                break

    # 2. Cuadratura interna factura: suma de artículos vs monto_total
    importes_pos = [float(_get_art(a, "importe")) for a in clonados if _get_art(a, "importe") and float(_get_art(a, "importe")) > 0]
    suma_items = round(sum(importes_pos), 2) if importes_pos else 0.0

    if suma_items > 0 and monto > 0:
        # Caso 2A: monto_total con ceros de menos mientras los ítems ya suman miles de pesos (solo sin QR)
        if not tiene_qr and suma_items >= 500.0:
            for factor in (100, 1000):
                cand = round(monto * factor, 2)
                tol = max(20.0, suma_items * 0.05)
                if (
                    abs(cand - suma_items) <= tol
                    or abs(cand - suma_items * 1.21) <= max(20.0, cand * 0.05)
                    or abs(cand - suma_items * 1.105) <= max(20.0, cand * 0.05)
                ):
                    notas_log.append(
                        f"Monto total autocorregido ×{factor} para cuadrar con suma de artículos: "
                        f"${monto:,.2f} -> ${cand:,.2f}"
                    )
                    monto = cand
                    fue_auto = True
                    break

        # Caso 2B: todos los artículos con ceros de menos mientras monto_total es normal (>= 500)
        if monto >= 500.0:
            suma_actual = round(
                sum(float(_get_art(a, "importe")) for a in clonados if _get_art(a, "importe") and float(_get_art(a, "importe")) > 0),
                2,
            )
            if suma_actual > 0:
                for factor in (100, 1000):
                    cand_suma = round(suma_actual * factor, 2)
                    tol = max(20.0, monto * 0.05)
                    if (
                        abs(cand_suma - monto) <= tol
                        or abs(cand_suma * 1.21 - monto) <= tol
                        or abs(cand_suma * 1.105 - monto) <= tol
                    ):
                        for art in clonados:
                            imp_v = _get_art(art, "importe")
                            if imp_v is not None and float(imp_v) > 0:
                                nuevo_imp = round(float(imp_v) * factor, 2)
                                _set_art(art, "importe", nuevo_imp)
                                cant_v = _get_art(art, "cantidad_numerica")
                                if cant_v is not None and float(cant_v) > 0:
                                    _set_art(art, "precio_unitario", round(nuevo_imp / float(cant_v), 2))
                                else:
                                    pu_v = _get_art(art, "precio_unitario")
                                    if pu_v is not None and float(pu_v) > 0:
                                        _set_art(art, "precio_unitario", round(float(pu_v) * factor, 2))
                        fue_auto = True
                        notas_log.append(
                            f"Artículos autocorregidos ×{factor} para cuadrar con total de factura: "
                            f"${suma_actual:,.2f} -> ${cand_suma:,.2f}"
                        )
                        break

    # 3. Alertas heurísticas e históricas (no autocorregir a ciegas -> botones 1 clic en pop-up)
    sugerido_total = False
    if not tiene_qr and monto > 0 and mediana_proveedor is not None and mediana_proveedor >= 1000.0:
        for factor in (100, 1000):
            ratio = (monto * factor) / mediana_proveedor
            if 0.55 <= ratio <= 1.85:
                cand = round(monto * factor, 2)
                razon = f"~{factor}x menor a lo habitual del proveedor (mediana ${mediana_proveedor:,.2f})"
                alertas.append(f"Posible monto con ceros de menos (${monto:,.2f} vs ${cand:,.2f} — {razon})")
                sugerencias.append(SugerenciaEscala("monto_total", factor, monto, cand, razon))
                sugerido_total = True
                break

    if not sugerido_total and not tiene_qr and 0 < monto < umbral_monto_bajo:
        alertas.append(f"Monto sospechosamente bajo en ARS (${monto:,.2f}) — verificar si faltan ceros")
        sugerencias.append(
            SugerenciaEscala(
                "monto_total",
                100,
                monto,
                round(monto * 100, 2),
                "Monto muy bajo en pesos argentinos (×100)",
            )
        )
        if monto < 50.0:
            sugerencias.append(
                SugerenciaEscala(
                    "monto_total",
                    1000,
                    monto,
                    round(monto * 1000, 2),
                    "Monto muy bajo en pesos argentinos (×1000)",
                )
            )

    if medianas_productos:
        for idx, art in enumerate(clonados):
            desc = str(_get_art(art, "descripcion", "") or "").strip()
            if not desc:
                continue
            cant_v = _get_art(art, "cantidad_numerica")
            imp_v = _get_art(art, "importe")
            pu_v = _get_art(art, "precio_unitario")
            if pu_v is not None and float(pu_v) > 0:
                pu_eval = float(pu_v)
            elif imp_v is not None and float(imp_v) > 0 and cant_v is not None and float(cant_v) > 0:
                pu_eval = round(float(imp_v) / float(cant_v), 2)
            elif imp_v is not None and float(imp_v) > 0:
                pu_eval = float(imp_v)
            else:
                continue

            prod_norm = normalizar_producto(desc)
            med = medianas_productos.get(prod_norm)
            if med is None or med < 200.0:
                continue

            for factor in (100, 1000):
                ratio = (pu_eval * factor) / med
                if 0.50 <= ratio <= 2.0:
                    cand_pu = round(pu_eval * factor, 2)
                    razon = f"'{desc}': ${pu_eval:,.2f} es ~{factor}x menor a su mediana (${med:,.2f})"
                    alertas.append(f"Precio atípico en {razon}")
                    sugerencias.append(SugerenciaEscala(f"articulo:{idx}", factor, pu_eval, cand_pu, razon))
                    break

    return ResultadoEscala(
        monto_final=monto,
        articulos_finales=clonados,
        fue_autocorregido=fue_auto,
        notas_log=notas_log,
        alertas=alertas,
        sugerencias=sugerencias,
    )


def detectar_anomalias_escala_en_memoria(
    memoria: Any,
    umbral_monto_bajo: float = 500.0,
) -> List[AnomaliaHistorica]:
    """Escanea articulos_historico y comprobantes en SQLite buscando posibles errores ÷100 o ÷1000."""
    anomalias: List[AnomaliaHistorica] = []

    # 1. Artículos históricos agrupados por producto normalizado
    todos_arts = memoria.consultar_todos_los_articulos(limite=20000)
    por_producto: Dict[str, List[Any]] = {}
    for it in todos_arts:
        por_producto.setdefault(it.producto_normalizado, []).append(it)

    for prod_norm, items in por_producto.items():
        precios = [float(it.precio_unitario) for it in items if it.precio_unitario and float(it.precio_unitario) > 0]
        if len(precios) < 2:
            continue
        med = _mediana_robusta(precios)
        if not med or med < 200.0:
            continue

        for it in items:
            pu = float(it.precio_unitario or 0.0)
            if pu <= 0:
                continue
            factor_hit = None
            for f in (100, 1000):
                if 0.40 <= (pu * f) / med <= 2.5:
                    factor_hit = f
                    break
            if factor_hit is None and pu < 50.0 and med >= 1000.0:
                factor_hit = 1000 if (pu * 1000) <= med * 2.5 and abs((pu * 1000) - med) < abs((pu * 100) - med) else 100

            if factor_hit is not None:
                anomalias.append(
                    AnomaliaHistorica(
                        tipo="articulo",
                        registro_id=it.id,
                        fecha=it.fecha,
                        proveedor=it.proveedor_nombre,
                        producto=it.producto_original,
                        valor_actual=pu,
                        mediana_ref=med,
                        factor_sugerido=factor_hit,
                        valor_sugerido=round(pu * factor_hit, 2),
                        razon=f"Precio unitario ~{factor_hit}x debajo de la mediana (${med:,.2f})",
                        comprobante_hash=it.comprobante_hash,
                    )
                )

    # 2. Comprobantes agrupados por proveedor y detección de montos bajos globales
    comps = memoria.listar_comprobantes(limite=5000)
    montos_por_prov: Dict[str, List[float]] = {}
    for c in comps:
        m = float(c.get("monto") or 0.0)
        if m > 0:
            prov_k = (c.get("proveedor_display") or "Sin identificar").strip().lower()
            montos_por_prov.setdefault(prov_k, []).append(m)

    medianas_prov = {
        k: _mediana_robusta(v) for k, v in montos_por_prov.items() if len(v) >= 2
    }

    for c in comps:
        m = float(c.get("monto") or 0.0)
        if m <= 0:
            continue
        prov_nom = c.get("proveedor_display") or "Sin identificar"
        med_p = medianas_prov.get(prov_nom.strip().lower())

        factor_hit = None
        razon = ""
        if med_p and med_p >= 1000.0:
            for f in (100, 1000):
                if 0.40 <= (m * f) / med_p <= 2.5:
                    factor_hit = f
                    razon = f"Total ~{f}x debajo de la mediana del proveedor (${med_p:,.2f})"
                    break

        if factor_hit is None and m < umbral_monto_bajo:
            factor_hit = 1000 if m < 50.0 else 100
            razon = f"Total menor a ${umbral_monto_bajo:,.0f} ARS"

        if factor_hit is not None:
            anomalias.append(
                AnomaliaHistorica(
                    tipo="comprobante",
                    registro_id=c["hash"],
                    fecha=c.get("fecha") or c.get("fecha_iso") or "",
                    proveedor=prov_nom,
                    producto=c.get("archivo") or c.get("numero_norm") or "Comprobante",
                    valor_actual=m,
                    mediana_ref=med_p or 0.0,
                    factor_sugerido=factor_hit,
                    valor_sugerido=round(m * factor_hit, 2),
                    razon=razon,
                    comprobante_hash=c["hash"],
                )
            )

    return anomalias
