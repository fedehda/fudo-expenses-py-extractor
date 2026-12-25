"""Router de procesamiento: decide la estrategia por tipo de ticket,
resuelve la identidad del proveedor (por CUIT, catálogo, reglas o huella),
evalúa fechas y correlatividad, detecta duplicados y prepara las filas para Fudo.
"""
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from .catalogo import CatalogoFudo
from .config import Config
from .duplicados import InfoDuplicado, verificar_duplicado_en_lote_exacto, verificar_duplicado_probable
from .escala_precios import SugerenciaEscala, reconciliar_escala_comprobante
from .esquema import Articulo, ExtraccionComprobante, TipoDocumento
from .extractores import IANoDisponible, MotorIA, construir_prompt
from .fechas import (
    CandidatoFecha,
    PistaFechaArchivo,
    ResumenCorrelatividad,
    analizar_correlatividad,
    evaluar_fecha_comprobante,
    extraer_pistas_fecha_archivo,
)
from .huella import Candidato, rankear, senales_de
from .imagen import (
    abrir_imagen,
    detectar_rotacion_local,
    hash_archivo,
    normalizar_rotacion_grados,
    optimizar_para_ia,
)
from .memoria import Memoria
from .ocr_offline import extraer_con_ocr_offline
from .precios import (
    extraer_articulos_de_comentario,
    formatear_comentario_desde_articulos,
    normalizar_dict_articulo,
)
from .qr_arca import DatosQR, leer_qr_arca
from .reglas import (
    ReglaNegocio,
    contexto_desde_extraccion,
    evaluar_reglas_fase_carga,
    evaluar_reglas_fase_identidad,
)
from .validaciones import (
    analizar_saldo_anterior,
    cuit_valido,
    evaluar_y_prorratear_impuestos,
    formatear_cuit,
    formatear_fecha_fudo,
    formatear_fecha_iso,
    normalizar_medio_pago,
    normalizar_numero_comprobante,
    normalizar_texto,
    parsear_fecha,
    solo_digitos,
)


@dataclass
class ContextoLote:
    pistas_por_archivo: Dict[str, List[PistaFechaArchivo]] = field(default_factory=dict)
    fechas_lote: List[date] = field(default_factory=list)
    registros_lote: List[Dict[str, Any]] = field(default_factory=list)
    dias_excepcion: Dict[date, str] = field(default_factory=dict)
    reglas_activas: List[ReglaNegocio] = field(default_factory=list)
    params_operativos: Dict[str, Any] = field(default_factory=dict)

    def recargar_reglas(self, memoria: Memoria) -> None:
        self.reglas_activas = [ReglaNegocio.from_dict(r) for r in memoria.listar_reglas(solo_activas=True)]

    def recargar_excepciones(self, memoria: Memoria) -> None:
        raw = memoria.listar_dias_excepcion()
        out: Dict[date, str] = {}
        for f_iso, info in raw.items():
            dt = parsear_fecha(f_iso)
            if dt:
                out[dt] = info.get("tipo") or "franco"
        self.dias_excepcion = out

    def registrar_en_lote(
        self,
        *,
        hash_sha256: str,
        cuit: Optional[str],
        tipo: str,
        numero_norm: str,
        numero_comprobante: str,
        fecha_obj: Optional[date],
        monto: float,
        archivo: str,
        proveedor_id: Optional[int],
        proveedor_nombre: str,
    ) -> None:
        if fecha_obj:
            self.fechas_lote.append(fecha_obj)
        self.registros_lote.append({
            "hash": hash_sha256,
            "cuit": solo_digitos(cuit),
            "tipo": tipo,
            "numero_norm": numero_norm,
            "numero_comprobante": numero_comprobante,
            "fecha": formatear_fecha_fudo(fecha_obj) if fecha_obj else None,
            "fecha_iso": fecha_obj.isoformat() if fecha_obj else None,
            "monto": round(float(monto or 0.0), 2),
            "archivo": archivo,
            "proveedor_id": proveedor_id,
            "proveedor_nombre": proveedor_nombre,
        })

    def fechas_lote_de_proveedor(
        self,
        proveedor_id: Optional[int],
        proveedor_nombre: Optional[str],
    ) -> List[date]:
        p_norm = normalizar_texto(proveedor_nombre) if proveedor_nombre else ""
        res: List[date] = []
        for reg in self.registros_lote:
            dt = parsear_fecha(reg.get("fecha_iso"))
            if not dt:
                continue
            if proveedor_id is not None and reg.get("proveedor_id") == proveedor_id:
                res.append(dt)
            elif p_norm and normalizar_texto(reg.get("proveedor_nombre")) == p_norm:
                res.append(dt)
        return res


def crear_contexto_lote(
    memoria: Memoria,
    archivos: Optional[List[Path]] = None,
    cfg: type[Config] = Config,
) -> ContextoLote:
    """Construye el ContextoLote pre-escaneando pistas de fecha, excepciones y reglas."""
    ctx = ContextoLote()
    ctx.recargar_reglas(memoria)
    ctx.recargar_excepciones(memoria)
    ctx.params_operativos = memoria.cargar_parametros_operativos(cfg)
    for ruta in archivos or ():
        try:
            ctx.pistas_por_archivo[str(ruta.resolve())] = extraer_pistas_fecha_archivo(ruta)
        except Exception:
            pass
    return ctx


def resumen_correlatividad_lote(
    memoria: Memoria,
    contexto: ContextoLote,
    hoy: Optional[date] = None,
) -> Tuple[Optional[ResumenCorrelatividad], List[Tuple[str, List[date]]]]:
    """Calcula el resumen de correlatividad global y los huecos de proveedores diarios."""
    hoy_ref = hoy or date.today()
    max_dias = int(contexto.params_operativos.get("max_dias_antiguedad", 21))
    fechas_vistas = [parsear_fecha(r.get("fecha_iso")) for r in contexto.registros_lote]
    fechas_vistas = [f for f in fechas_vistas if f and f <= hoy_ref and (hoy_ref - f).days <= max_dias]
    if not fechas_vistas:
        return None, []

    desde = min(fechas_vistas)
    hasta = max(fechas_vistas)
    cubiertas_bd = {parsear_fecha(f) for f in memoria.fechas_cubiertas(desde.isoformat(), hasta.isoformat()).keys()}
    cubiertas_tot = {f for f in (cubiertas_bd | set(fechas_vistas)) if f is not None}
    res_global = analizar_correlatividad(cubiertas_tot, contexto.dias_excepcion, desde, hasta)

    huecos_recurrentes: List[Tuple[str, List[date]]] = []
    for prov in memoria.listar_proveedores_recurrentes():
        if (prov.get("frecuencia_esperada") or "").lower() != "diario":
            continue
        nombre_p = prov.get("proveedor_fudo") or prov.get("razon_social") or f"Proveedor #{prov['id']}"
        cub_p_bd = {
            parsear_fecha(f)
            for f in memoria.fechas_cubiertas(
                desde.isoformat(),
                hasta.isoformat(),
                proveedor_id=prov["id"],
                proveedor_nombre=nombre_p,
            ).keys()
        }
        cub_p_lote = set(contexto.fechas_lote_de_proveedor(prov["id"], nombre_p))
        cub_p = {f for f in (cub_p_bd | cub_p_lote) if f is not None}
        if cub_p:
            res_p = analizar_correlatividad(cub_p, contexto.dias_excepcion, desde, hasta)
            if res_p.huecos:
                huecos_recurrentes.append((nombre_p, res_p.huecos))

    return res_global, huecos_recurrentes


@dataclass
class ResultadoProcesamiento:
    archivo: Path
    hash_sha256: str
    estado: str  # "OK", "REVISAR", "DUPLICADO", "PENDIENTE", "ERROR", "DESCARTADO"
    estrategia: str  # "QR_ARCA + IA", "QR_ARCA (OFFLINE)", "IA", "OCR_OFFLINE", etc.
    fila_gastos: Optional[Dict[str, Any]] = None  # Las 11 columnas oficiales de Fudo
    fila_revisar: Optional[Dict[str, Any]] = None  # Entrada para la hoja 'Revisar' si requiere atención
    motivos: List[str] = field(default_factory=list)
    extraccion: Optional[ExtraccionComprobante] = None
    candidatos_huella: List[Candidato] = field(default_factory=list)
    proveedor_id_asociado: Optional[int] = None
    saldo_anterior: Optional[float] = None
    saldo_actual: Optional[float] = None
    monto_con_saldo: Optional[float] = None
    evidencia_saldo_anterior: Optional[str] = None
    es_cuenta_corriente: bool = False
    persistido: bool = False
    subtotal_neto: Optional[float] = None
    impuestos_total: float = 0.0
    impuestos_detalle: Dict[str, Any] = field(default_factory=dict)
    resumen_impuestos: str = ""
    fila_impuestos: Optional[Dict[str, Any]] = None
    fecha_original: Optional[str] = None
    fecha_origen: str = "impresa"
    candidatos_fecha: List[CandidatoFecha] = field(default_factory=list)
    notas_automatizacion: List[str] = field(default_factory=list)
    reglas_aplicadas: List[str] = field(default_factory=list)
    duplicado_probable: Optional[InfoDuplicado] = None
    proveedores_excluidos: List[str] = field(default_factory=list)
    sugerencias_escala: List[SugerenciaEscala] = field(default_factory=list)
    rotacion_grados: Optional[int] = None


class RouterTickets:
    def __init__(self, catalogo: CatalogoFudo, memoria: Memoria, motor_ia: MotorIA, cfg: type[Config] = Config):
        self.catalogo = catalogo
        self.memoria = memoria
        self.ia = motor_ia
        self.cfg = cfg

    def procesar(
        self,
        ruta: Path,
        lote_id: str,
        proveedor_fijado: Optional[str] = None,
        deferir_si_revisar: bool = False,
        contexto_lote: Optional[ContextoLote] = None,
    ) -> ResultadoProcesamiento:
        h = hash_archivo(ruta)
        ctx_lote = contexto_lote or crear_contexto_lote(self.memoria, cfg=self.cfg)
        params = ctx_lote.params_operativos or self.memoria.cargar_parametros_operativos(self.cfg)

        # 1. Detección de duplicado por contenido exacto (hash SHA-256 en BD y lote)
        archivo_previo = self.memoria.hash_procesado(h)
        if archivo_previo:
            return ResultadoProcesamiento(
                archivo=ruta,
                hash_sha256=h,
                estado="DUPLICADO",
                estrategia="HASH_DUPLICADO",
                motivos=[f"Este archivo ya fue procesado anteriormente (original: {archivo_previo})"]
            )
        dup_lote_h = verificar_duplicado_en_lote_exacto(h, None, None, "", ctx_lote.registros_lote)
        if dup_lote_h:
            return ResultadoProcesamiento(
                archivo=ruta,
                hash_sha256=h,
                estado="DUPLICADO",
                estrategia="HASH_DUPLICADO_LOTE",
                motivos=[dup_lote_h.motivo]
            )

        img_completa = abrir_imagen(ruta)
        datos_qr: Optional[DatosQR] = None

        # Pistas de fecha del archivo (nombre WhatsApp / EXIF / carpeta / mtime)
        pistas_archivo = ctx_lote.pistas_por_archivo.get(str(ruta.resolve()))
        if pistas_archivo is None:
            pistas_archivo = extraer_pistas_fecha_archivo(ruta)

        # 2. Intento de lectura de QR ARCA
        if img_completa:
            try:
                datos_qr = leer_qr_arca(img_completa)
            except Exception as e:
                print(f"    [!] Error al buscar QR en {ruta.name}: {e}")

        # Si el QR fue leído, verificar duplicado fiscal determinístico antes de llamar a la IA
        if datos_qr:
            num_norm_qr = normalizar_numero_comprobante(datos_qr.numero)
            dup_previo = self.memoria.duplicado_fiscal(datos_qr.cuit, datos_qr.tipo_fudo, num_norm_qr)
            if dup_previo:
                return ResultadoProcesamiento(
                    archivo=ruta,
                    hash_sha256=h,
                    estado="DUPLICADO",
                    estrategia="QR_DUPLICADO_FISCAL",
                    motivos=[f"Factura fiscalmente duplicada (ya registrada en {dup_previo}: CUIT {datos_qr.cuit} {datos_qr.tipo_fudo} {datos_qr.numero})"]
                )
            dup_lote_qr = verificar_duplicado_en_lote_exacto(
                h, datos_qr.cuit, datos_qr.tipo_fudo, num_norm_qr, ctx_lote.registros_lote
            )
            if dup_lote_qr:
                return ResultadoProcesamiento(
                    archivo=ruta,
                    hash_sha256=h,
                    estado="DUPLICADO",
                    estrategia="QR_DUPLICADO_LOTE",
                    motivos=[dup_lote_qr.motivo]
                )

        # 3. Extracción de datos (IA o contingencia OCR)
        extraccion: Optional[ExtraccionComprobante] = None
        estrategia_usada = ""

        bytes_ia, mime_ia = optimizar_para_ia(ruta, img_completa)

        if datos_qr:
            contexto_qr = (
                f"CUIT Emisor: {datos_qr.cuit}, Tipo: {datos_qr.tipo_fudo} ({datos_qr.tipo_descripcion}), "
                f"Número: {datos_qr.numero}, Total: ${datos_qr.importe_pesos:,.2f}, Fecha: {datos_qr.fecha}"
            )
            if self.ia.disponible:
                try:
                    prompt = construir_prompt(self.catalogo, contexto_qr=contexto_qr, proveedor_fijado=proveedor_fijado)
                    res_ia = self.ia.extraer(bytes_ia, mime_ia, prompt)
                    extraccion = res_ia.extraccion
                    estrategia_usada = f"QR_ARCA + {res_ia.motor}"
                except IANoDisponible:
                    extraccion = ExtraccionComprobante(
                        tipo_documento=TipoDocumento.factura_electronica,
                        evidencia_tipo="QR ARCA verificado offline",
                        tiene_nombre_emisor=True,
                        cuit_emisor=datos_qr.cuit,
                        fecha_emision=datos_qr.fecha,
                        tipo_comprobante=datos_qr.tipo_fudo,
                        numero_comprobante=datos_qr.numero,
                        monto_total=datos_qr.importe_pesos,
                        articulos=[],
                        categoria_fudo_sugerida=None,
                        medio_pago_impreso=None
                    )
                    estrategia_usada = "QR_ARCA (OFFLINE)"
            else:
                extraccion = ExtraccionComprobante(
                    tipo_documento=TipoDocumento.factura_electronica,
                    evidencia_tipo="QR ARCA verificado offline (sin IA)",
                    tiene_nombre_emisor=True,
                    cuit_emisor=datos_qr.cuit,
                    fecha_emision=datos_qr.fecha,
                    tipo_comprobante=datos_qr.tipo_fudo,
                    numero_comprobante=datos_qr.numero,
                    monto_total=datos_qr.importe_pesos,
                    articulos=[],
                    categoria_fudo_sugerida=None,
                    medio_pago_impreso=None
                )
                estrategia_usada = "QR_ARCA (OFFLINE)"

            extraccion.cuit_emisor = datos_qr.cuit
            extraccion.fecha_emision = datos_qr.fecha
            extraccion.tipo_comprobante = datos_qr.tipo_fudo
            extraccion.numero_comprobante = datos_qr.numero
            extraccion.monto_total = datos_qr.importe_pesos

        else:
            if self.ia.disponible:
                try:
                    prompt = construir_prompt(self.catalogo, proveedor_fijado=proveedor_fijado)
                    res_ia = self.ia.extraer(bytes_ia, mime_ia, prompt)
                    extraccion = res_ia.extraccion
                    estrategia_usada = res_ia.motor

                except IANoDisponible as e:
                    if (self.cfg.ocr_si_falla_ia or not self.ia.disponible) and img_completa:
                        try:
                            extraccion = extraer_con_ocr_offline(ruta, img_completa)
                            estrategia_usada = "OCR_OFFLINE"
                        except Exception:
                            extraccion = None

                    if not extraccion:
                        intentos = self.memoria.marcar_pendiente(h, ruta.name, str(e))
                        return ResultadoProcesamiento(
                            archivo=ruta,
                            hash_sha256=h,
                            estado="PENDIENTE",
                            estrategia="COLA_PENDIENTES",
                            motivos=[f"Servicio de IA saturado o sin conexión. Guardado en cola de pendientes (intento {intentos})."]
                        )
            else:
                if img_completa:
                    try:
                        extraccion = extraer_con_ocr_offline(ruta, img_completa)
                        estrategia_usada = "OCR_OFFLINE"
                    except Exception as err:
                        self.memoria.marcar_pendiente(h, ruta.name, str(err))
                        return ResultadoProcesamiento(
                            archivo=ruta,
                            hash_sha256=h,
                            estado="PENDIENTE",
                            estrategia="COLA_PENDIENTES",
                            motivos=["Sin conexión a IA ni OCR local disponible. Ticket encolado para reintento."]
                        )

        if not extraccion:
            return ResultadoProcesamiento(
                archivo=ruta,
                hash_sha256=h,
                estado="ERROR",
                estrategia="FALLIDA",
                motivos=["No se pudo extraer información del comprobante."]
            )

        # Depuración determinística de saldos anteriores / cuenta corriente antes de huella y totales
        info_saldo = analizar_saldo_anterior(extraccion, tiene_qr=bool(datos_qr))
        extraccion.articulos = info_saldo.articulos_limpios

        notas_auto: List[str] = []
        reglas_aplicadas: List[str] = []

        # 3.4 Cuadratura de escala interna (x100 / x1000) ANTES de prorrateo tributario
        monto_float = round(float(info_saldo.monto_compra_sugerido or 0.0), 2)
        res_escala_int = reconciliar_escala_comprobante(
            monto_total=monto_float,
            articulos=extraccion.articulos,
            tiene_qr=bool(datos_qr),
            umbral_monto_bajo=0.0,  # Pasada A: solo matemática interna
        )
        # Limpiar sugerencias de umbral bajo en pasada A (las heurísticas históricas van en pasada B)
        if res_escala_int.fue_autocorregido:
            monto_float = res_escala_int.monto_final
            extraccion.articulos = res_escala_int.articulos_finales
            if not datos_qr:
                extraccion.monto_total = monto_float
            notas_auto.extend(res_escala_int.notas_log)

        # Cuadratura tributaria y prorrateo de IVA / internos / percepciones dentro de cada artículo
        info_imp = evaluar_y_prorratear_impuestos(
            extraccion.articulos,
            monto_float,
            getattr(extraccion, "impuestos", None),
        )
        if info_imp.articulos_con_impuestos:
            extraccion.articulos = info_imp.articulos_con_impuestos

        # 3.5 Reglas de Negocio — Fase A (asignación o exclusión de proveedor)
        ctx_regla_a = contexto_desde_extraccion(
            extraccion,
            archivo=ruta.name,
            tiene_qr=bool(datos_qr),
            monto=monto_float,
        )
        res_reg_id = evaluar_reglas_fase_identidad(ctx_lote.reglas_activas, ctx_regla_a)
        excluidos_norm = {normalizar_texto(x) for x in res_reg_id.proveedores_excluidos if normalizar_texto(x)}
        reglas_aplicadas.extend(res_reg_id.reglas_aplicadas)
        notas_auto.extend(res_reg_id.notas)

        # 4. Reconciliación del Proveedor y Memoria por Huella
        cuit_raw = solo_digitos(extraccion.cuit_emisor)
        cuit_clean = cuit_raw if cuit_valido(cuit_raw) else None
        cuit_discrepancia_alerta: Optional[str] = None
        proveedor_final = ""
        categoria_final = ""
        caja_final = ""
        medio_pago_final = ""
        proveedor_id_asoc = None
        es_prov_recurrente = False
        candidatos_huella: List[Candidato] = []
        motivo_proveedor = ""

        def _cargar_habitos_mem(mem_row: Optional[Dict[str, Any]]):
            nonlocal categoria_final, caja_final, medio_pago_final, proveedor_id_asoc, es_prov_recurrente
            if not mem_row:
                return
            categoria_final = mem_row.get("categoria_habitual") or ""
            caja_final = mem_row.get("caja_habitual") or ""
            medio_pago_final = mem_row.get("medio_pago_habitual") or ""
            proveedor_id_asoc = mem_row.get("id")
            frec = (mem_row.get("frecuencia_esperada") or "ninguna").lower()
            es_prov_recurrente = frec != "ninguna"

        # A0) Proveedor fijado explícitamente por el usuario para el lote
        if proveedor_fijado and proveedor_fijado.strip():
            proveedor_final = proveedor_fijado.strip()
            motivo_proveedor = f"Lote asignado a '{proveedor_final}'"
            mem_fij = self.memoria.buscar_por_nombre(proveedor_final)
            if mem_fij:
                _cargar_habitos_mem(mem_fij)
            else:
                prov_cat, _ = self.catalogo.proveedor_catalogo(proveedor_final)
                if prov_cat:
                    proveedor_final = prov_cat

        # A1) Regla de identidad asignó proveedor
        if not proveedor_final and res_reg_id.proveedor_asignado:
            cand_reg = res_reg_id.proveedor_asignado
            if normalizar_texto(cand_reg) not in excluidos_norm:
                proveedor_final = cand_reg
                motivo_proveedor = f"Regla de negocio ({cand_reg})"
                mem_reg = self.memoria.buscar_por_nombre(proveedor_final)
                if mem_reg:
                    _cargar_habitos_mem(mem_reg)

        # A) Búsqueda por CUIT en memoria (exacto o aproximado ante error OCR)
        if not proveedor_final:
            datos_mem_cuit = self.memoria.buscar_por_cuit(cuit_clean) if cuit_clean else None
            if datos_mem_cuit:
                nom_cuit = datos_mem_cuit["proveedor_fudo"] or datos_mem_cuit["razon_social"]
                if normalizar_texto(nom_cuit) not in excluidos_norm:
                    proveedor_final = nom_cuit
                    _cargar_habitos_mem(datos_mem_cuit)
                    motivo_proveedor = f"CUIT {formatear_cuit(cuit_clean)} en memoria"
            elif cuit_raw and not cuit_clean:
                aprox = self.memoria.buscar_por_cuit_aproximado(cuit_raw, max_distancia=2)
                if aprox:
                    datos_aprox, dist_cuit = aprox
                    nom_cuit = datos_aprox["proveedor_fudo"] or datos_aprox["razon_social"]
                    if normalizar_texto(nom_cuit) not in excluidos_norm:
                        proveedor_final = nom_cuit
                        _cargar_habitos_mem(datos_aprox)
                        cuit_clean = solo_digitos(datos_aprox["cuit"])
                        extraccion.cuit_emisor = cuit_clean
                        motivo_proveedor = f"CUIT {formatear_cuit(cuit_clean)} en memoria"
                        notas_auto.append(
                            f"CUIT corregido desde memoria ({cuit_raw} -> {formatear_cuit(cuit_clean)}, "
                            f"dif. {dist_cuit} dígito(s))"
                        )

        # B) Coincidencia por nombre en catálogo o memoria
        if not proveedor_final:
            nombre_cand = extraccion.proveedor_fudo_match or extraccion.razon_social
            prov_cat, puntaje_cat = self.catalogo.proveedor_catalogo(nombre_cand)
            if prov_cat and puntaje_cat >= 0.88 and normalizar_texto(prov_cat) not in excluidos_norm:
                proveedor_final = prov_cat
                motivo_proveedor = f"Catálogo Fudo ({puntaje_cat:.0%})"
                mem_cat = self.memoria.buscar_por_nombre(prov_cat)
                _cargar_habitos_mem(mem_cat)

        # C) Comprobantes sin nombre / remitos / presupuestos: Memoria por Huella (respetando exclusiones)
        es_sin_nombre = (not extraccion.tiene_nombre_emisor) or (not proveedor_final and not extraccion.razon_social)
        if not proveedor_final or es_sin_nombre:
            senales = senales_de(extraccion, cuit_clean)
            todas_senales = self.memoria.todas_las_senales()
            candidatos_huella = rankear(
                senales,
                todas_senales,
                top=3,
                excluir_nombres=set(res_reg_id.proveedores_excluidos),
            )

            if candidatos_huella:
                mejor = candidatos_huella[0]
                if mejor.puntaje >= self.cfg.umbral_huella_alto:
                    proveedor_final = mejor.nombre
                    proveedor_id_asoc = mejor.proveedor_id
                    motivo_proveedor = f"Huella {mejor.puntaje:.0%} ({'; '.join(mejor.razones[:2])})"
                    _cargar_habitos_mem(self.memoria.obtener(mejor.proveedor_id))
                elif mejor.puntaje >= self.cfg.umbral_huella_gris:
                    proveedor_final = mejor.nombre
                    proveedor_id_asoc = mejor.proveedor_id
                    motivo_proveedor = f"Sugerido por huella ({mejor.puntaje:.0%})"
                    mem_gris = self.memoria.obtener(mejor.proveedor_id)
                    if mem_gris:
                        es_prov_recurrente = (mem_gris.get("frecuencia_esperada") or "ninguna").lower() != "ninguna"
                else:
                    proveedor_final = self.cfg.proveedor_desconocido
                    motivo_proveedor = "Proveedor sin nombre ni huella conocida"
            else:
                razon_cand = extraccion.razon_social
                if razon_cand and normalizar_texto(razon_cand) not in excluidos_norm:
                    proveedor_final = razon_cand
                    motivo_proveedor = "Nuevo proveedor sin señales previas"
                else:
                    proveedor_final = self.cfg.proveedor_desconocido
                    motivo_proveedor = "Proveedor excluido por regla o sin señales"

        # Autocompletar o verificar CUIT contra la memoria del proveedor resuelto
        if proveedor_final and proveedor_final != self.cfg.proveedor_desconocido:
            mem_prov = (
                self.memoria.obtener(proveedor_id_asoc)
                if proveedor_id_asoc
                else self.memoria.buscar_por_nombre(proveedor_final)
            )
            cuit_mem = solo_digitos(mem_prov.get("cuit")) if mem_prov else ""
            if cuit_valido(cuit_mem):
                if not cuit_clean:
                    cuit_clean = cuit_mem
                    extraccion.cuit_emisor = cuit_mem
                    if cuit_raw:
                        notas_auto.append(
                            f"CUIT autocompletado desde memoria para '{proveedor_final}' "
                            f"(OCR leyó '{cuit_raw}' -> {formatear_cuit(cuit_mem)})"
                        )
                    else:
                        notas_auto.append(
                            f"CUIT autocompletado desde memoria para '{proveedor_final}' "
                            f"({formatear_cuit(cuit_mem)})"
                        )
                elif cuit_clean != cuit_mem:
                    cuit_discrepancia_alerta = (
                        f"CUIT del ticket ({formatear_cuit(cuit_clean)}) difiere del guardado "
                        f"para {proveedor_final} ({formatear_cuit(cuit_mem)})"
                    )

        # Categoría fallback
        if not categoria_final:
            cat_sug, _ = self.catalogo.categoria_valida(extraccion.categoria_fudo_sugerida)
            categoria_final = cat_sug or "Compras y proveedores"

        # Medio de pago fallback
        medio_ticket = normalizar_medio_pago(extraccion.medio_pago_impreso, self.catalogo.medios_pago)
        if medio_ticket:
            medio_pago_final = medio_ticket
        elif (info_saldo.es_cuenta_corriente or info_saldo.saldo_anterior is not None) and "Cta. Cte." in self.catalogo.medios_pago:
            medio_pago_final = "Cta. Cte."
        elif not medio_pago_final:
            medio_pago_final = "Efectivo"

        # Comentario base
        prefijo_comentario = ""
        if estrategia_usada == "OCR_OFFLINE":
            prefijo_comentario = "[REVISAR - OCR LOCAL] "
        elif "OPENAI" in estrategia_usada:
            prefijo_comentario = "[FALLBACK OPENAI] "
        elif "Huella" in motivo_proveedor:
            prefijo_comentario = f"[{motivo_proveedor}] "
        comentario_final = formatear_comentario_desde_articulos(
            extraccion.articulos,
            razon_social=extraccion.razon_social,
            prefijo=prefijo_comentario,
        )

        # 4.5 Reglas Fase B (pasada 1: políticas de fecha / descarte / overrides previos)
        ctx_regla_b1 = contexto_desde_extraccion(
            extraccion,
            archivo=ruta.name,
            proveedor=proveedor_final,
            categoria=categoria_final,
            caja=caja_final,
            medio_pago=medio_pago_final,
            tiene_qr=bool(datos_qr),
            monto=monto_float,
            comentario=comentario_final,
        )
        res_reg_b1 = evaluar_reglas_fase_carga(ctx_lote.reglas_activas, ctx_regla_b1)
        if res_reg_b1.descartar:
            return ResultadoProcesamiento(
                archivo=ruta,
                hash_sha256=h,
                estado="DESCARTADO",
                estrategia=estrategia_usada or "REGLA_DESCARTE",
                motivos=[res_reg_b1.motivo_descarte],
                extraccion=extraccion,
                notas_automatizacion=notas_auto + res_reg_b1.notas,
                reglas_aplicadas=reglas_aplicadas + res_reg_b1.reglas_aplicadas,
            )

        if "convertir_mes_actual" in res_reg_b1.politicas_fecha:
            politica_fecha = "convertir_mes_actual"
        elif "forzar_exif" in res_reg_b1.politicas_fecha:
            politica_fecha = "forzar_exif"
        elif "usar_exif_si_falta" in res_reg_b1.politicas_fecha:
            politica_fecha = "usar_exif_si_falta"
        elif "ignorar_antiguedad" in res_reg_b1.politicas_fecha:
            politica_fecha = "ignorar_antiguedad"
        else:
            politica_fecha = next(iter(res_reg_b1.politicas_fecha), None)

        # 5. Validaciones determinísticas
        alertas: List[str] = []

        # A) CUIT
        if cuit_raw and not cuit_clean:
            alertas.append(f"CUIT inválido ({extraccion.cuit_emisor})")
        elif not cuit_clean and extraccion.tipo_documento in (
            TipoDocumento.factura_electronica,
            TipoDocumento.tique_fiscal,
        ):
            alertas.append("Comprobante fiscal sin CUIT de emisor legible")
        if cuit_discrepancia_alerta:
            alertas.append(cuit_discrepancia_alerta)

        # B) Fecha + Correlatividad histórica y del lote
        fecha_raw_obj = parsear_fecha(extraccion.fecha_emision)
        max_dias = int(params.get("max_dias_antiguedad", self.cfg.max_dias_antiguedad))
        max_dias_sin_fecha = int(
            params.get("max_dias_sin_fecha", getattr(self.cfg, "max_dias_sin_fecha", 7))
        )
        conversor_mes_actual_sin_fecha = bool(
            params.get(
                "conversor_mes_actual_sin_fecha",
                getattr(self.cfg, "conversor_mes_actual_sin_fecha", True),
            )
        )
        autocorregir_ddmm = bool(params.get("autocorregir_ddmm", self.cfg.autocorregir_ddmm))

        hoy_ref = date.today()
        desde_hist = (hoy_ref - timedelta(days=max_dias + 7)).isoformat()
        cub_global_str = self.memoria.fechas_cubiertas(desde_iso=desde_hist).keys()
        cub_global = {f for f in (parsear_fecha(s) for s in cub_global_str) if f is not None}

        cub_prov: Set[date] = set()
        if proveedor_final and proveedor_final != self.cfg.proveedor_desconocido:
            cub_prov_str = self.memoria.fechas_cubiertas(
                desde_iso=desde_hist,
                proveedor_id=proveedor_id_asoc,
                proveedor_nombre=proveedor_final,
            ).keys()
            cub_prov = {f for f in (parsear_fecha(s) for s in cub_prov_str) if f is not None}

        res_fecha = evaluar_fecha_comprobante(
            fecha_extraida=fecha_raw_obj,
            tiene_qr=bool(datos_qr),
            pistas_archivo=pistas_archivo,
            fechas_cubiertas_global=cub_global,
            fechas_cubiertas_proveedor=cub_prov,
            es_proveedor_recurrente=es_prov_recurrente,
            dias_excepcion=ctx_lote.dias_excepcion,
            fechas_lote=ctx_lote.fechas_lote,
            fechas_lote_proveedor=ctx_lote.fechas_lote_de_proveedor(proveedor_id_asoc, proveedor_final),
            politica_fecha=politica_fecha,
            max_dias=max_dias,
            max_dias_sin_fecha=max_dias_sin_fecha,
            conversor_mes_actual_sin_fecha=conversor_mes_actual_sin_fecha,
            autocorregir_ddmm=autocorregir_ddmm,
            hoy=hoy_ref,
        )
        fecha_obj = res_fecha.fecha_final
        fecha_str = formatear_fecha_fudo(fecha_obj) if fecha_obj else hoy_ref.strftime("%d-%m-%Y")
        fecha_orig_str = formatear_fecha_fudo(res_fecha.fecha_original) if res_fecha.fecha_original else None
        if res_fecha.alertas:
            alertas.extend(res_fecha.alertas)
        if res_fecha.notas_log:
            notas_auto.extend(res_fecha.notas_log)

        # Reglas Fase B (pasada 2 con fecha resuelta para soportar dia_semana / fecha)
        ctx_regla_b2 = contexto_desde_extraccion(
            extraccion,
            archivo=ruta.name,
            proveedor=proveedor_final,
            categoria=categoria_final,
            caja=caja_final,
            medio_pago=medio_pago_final,
            tiene_qr=bool(datos_qr),
            fecha_str=fecha_str,
            monto=monto_float,
            comentario=comentario_final,
        )
        res_reg_b = evaluar_reglas_fase_carga(ctx_lote.reglas_activas, ctx_regla_b2)
        if res_reg_b.descartar:
            return ResultadoProcesamiento(
                archivo=ruta,
                hash_sha256=h,
                estado="DESCARTADO",
                estrategia=estrategia_usada or "REGLA_DESCARTE",
                motivos=[res_reg_b.motivo_descarte],
                extraccion=extraccion,
                notas_automatizacion=notas_auto + res_reg_b.notas,
                reglas_aplicadas=reglas_aplicadas + res_reg_b.reglas_aplicadas,
            )
        for reg_nom in res_reg_b.reglas_aplicadas:
            if reg_nom not in reglas_aplicadas:
                reglas_aplicadas.append(reg_nom)
        for nota_b in res_reg_b.notas:
            if nota_b not in notas_auto:
                notas_auto.append(nota_b)

        if res_reg_b.categoria:
            categoria_final = res_reg_b.categoria
        if res_reg_b.caja:
            caja_final = res_reg_b.caja
        if res_reg_b.medio_pago:
            medio_pago_final = res_reg_b.medio_pago
        if res_reg_b.motivos_revisar:
            alertas.extend(res_reg_b.motivos_revisar)

        # C) Monto, saldos anteriores, anomalías de escala históricas y coherencia tributaria
        if info_saldo.alertas:
            alertas.extend(info_saldo.alertas)
        # Conciliación de saldo de Cuenta Corriente contra el saldo sincronizado de Fudo
        if (
            info_saldo.es_cuenta_corriente
            or info_saldo.saldo_anterior is not None
            or info_saldo.saldo_actual is not None
        ) and proveedor_final and proveedor_final != self.cfg.proveedor_desconocido:
            prov_fudo = self.memoria.buscar_proveedor_fudo_cache(nombre=proveedor_final, cuit=cuit_clean)
            if prov_fudo is not None:
                saldo_fudo = float(prov_fudo.get("saldo_deuda") or 0.0)
                saldo_ticket: Optional[float] = None
                if info_saldo.saldo_anterior is not None:
                    saldo_ticket = float(info_saldo.saldo_anterior)
                elif info_saldo.saldo_actual is not None:
                    saldo_ticket = max(0.0, round(float(info_saldo.saldo_actual) - monto_float, 2))
                if saldo_ticket is not None:
                    tol_saldo = max(100.0, round(saldo_fudo * 0.01, 2))
                    dif_saldo = round(saldo_ticket - saldo_fudo, 2)
                    if abs(dif_saldo) > tol_saldo:
                        alertas.append(
                            f"Saldo Cta. Cte. no coincide con Fudo para {proveedor_final}: "
                            f"ticket indica ${saldo_ticket:,.2f} y Fudo registra ${saldo_fudo:,.2f} "
                            f"(dif. ${dif_saldo:+,.2f})"
                        )
                    else:
                        notas_auto.append(
                            f"Saldo Cta. Cte. coincide con Fudo (${saldo_fudo:,.2f})"
                        )
        if monto_float <= 0:
            alertas.append("Monto total es cero o ilegible")
        elif info_imp.alerta:
            alertas.append(info_imp.alerta)

        medianas_prods = self.memoria.obtener_medianas_productos()
        mediana_prov = (
            self.memoria.obtener_mediana_proveedor(
                proveedor_id=proveedor_id_asoc,
                proveedor_nombre=proveedor_final,
            )
            if proveedor_final and proveedor_final != self.cfg.proveedor_desconocido
            else None
        )
        res_escala_hist = reconciliar_escala_comprobante(
            monto_total=monto_float,
            articulos=extraccion.articulos,
            tiene_qr=bool(datos_qr),
            medianas_productos=medianas_prods,
            mediana_proveedor=mediana_prov,
            umbral_monto_bajo=self.cfg.umbral_monto_sospechoso,
        )
        if res_escala_hist.alertas:
            alertas.extend(res_escala_hist.alertas)
        sugerencias_escala = res_escala_hist.sugerencias

        # D) Tipo de comprobante
        tipo_comp = res_reg_b.tipo_comprobante or extraccion.tipo_comprobante or "Factura B"
        if tipo_comp not in self.catalogo.tipos_comprobante:
            tipo_comp = "Factura B"

        num_comp = extraccion.numero_comprobante or ""
        num_norm = normalizar_numero_comprobante(num_comp)

        # E) Duplicado fiscal exacto (BD + lote) y duplicado probable
        dup_fiscal = self.memoria.duplicado_fiscal(cuit_clean, tipo_comp, num_norm)
        if dup_fiscal:
            alertas.append(f"Duplicado fiscal de {dup_fiscal} (CUIT {cuit_clean} {tipo_comp} {num_comp})")
        else:
            dup_lote_fis = verificar_duplicado_en_lote_exacto(
                h, cuit_clean, tipo_comp, num_norm, ctx_lote.registros_lote
            )
            if dup_lote_fis:
                alertas.append(dup_lote_fis.motivo)

        duplicado_probable: Optional[InfoDuplicado] = None
        if not res_reg_b.permitir_duplicado_probable:
            duplicado_probable = verificar_duplicado_probable(
                memoria=self.memoria,
                registros_lote=ctx_lote.registros_lote,
                hash_actual=h,
                proveedor_id=proveedor_id_asoc,
                proveedor_nombre=proveedor_final,
                fecha_iso=formatear_fecha_iso(fecha_obj),
                monto=monto_float,
                numero_norm=num_norm,
                tol_abs=float(params.get("duplicado_tol_monto_abs", self.cfg.duplicado_tol_monto_abs)),
                tol_pct=float(params.get("duplicado_tol_monto_pct", self.cfg.duplicado_tol_monto_pct)),
                ventana_dias=int(params.get("duplicado_ventana_dias", self.cfg.duplicado_ventana_dias)),
            )
            if duplicado_probable:
                alertas.append(duplicado_probable.motivo)

        # F) Proveedor sin identificar o con huella de baja confianza
        if not (proveedor_fijado and proveedor_fijado.strip()):
            if proveedor_final == self.cfg.proveedor_desconocido:
                alertas.append("Proveedor no identificado (requiere asignación manual)")
            elif candidatos_huella and candidatos_huella[0].puntaje < self.cfg.umbral_huella_alto:
                cand_str = ", ".join(f"{c.nombre} ({c.puntaje:.0%})" for c in candidatos_huella[:2])
                alertas.append(f"Huella en zona de duda: {cand_str}")

        # G) Baja legibilidad reportada por la IA
        if getattr(extraccion, "legibilidad", None) == "mala":
            alertas.append("Legibilidad mala del comprobante (verificar datos extraídos)")

        if datos_qr and datos_qr.advertencias:
            alertas.extend(datos_qr.advertencias)

        fecha_pago_val = None if "fecha_pago_vacia" in res_reg_b.politicas_fecha else fecha_str

        # 6. Construir las 11 columnas de Fudo
        fila_gastos = {
            "fecha": fecha_str,
            "monto": monto_float,
            "proveedor": proveedor_final,
            "categoria": categoria_final,
            "comentario": comentario_final,
            "tipo_comprobante": tipo_comp,
            "numero_comprobante": num_comp,
            "medio_pago": medio_pago_final,
            "caja": caja_final,
            "fecha_pago": fecha_pago_val,
            "fecha_vencimiento": None,
        }

        # 7. Determinar estado y fila de Revisión
        fila_revisar = None
        estado_final = "OK"

        if alertas:
            estado_final = "REVISAR"
            cand_texto = ""
            if candidatos_huella:
                cand_texto = " / ".join(f"{c.nombre} ({c.puntaje:.0%})" for c in candidatos_huella[:3])
            fila_revisar = {
                "archivo": ruta.name,
                "motivos": " | ".join(alertas),
                "tipo_detectado": extraccion.tipo_documento.value if hasattr(extraccion.tipo_documento, "value") else str(extraccion.tipo_documento),
                "cuit": formatear_cuit(cuit_clean) or "",
                "proveedor_asignado": proveedor_final,
                "candidatos_sugeridos": cand_texto,
                "monto": monto_float,
                "estrategia": estrategia_usada,
            }

        fila_impuestos = None
        if info_imp.impuestos_totales > 0 or info_imp.descuentos > 0:
            sub_neto_calc = (
                info_imp.subtotal_neto
                if info_imp.subtotal_neto is not None
                else round(monto_float - info_imp.impuestos_totales + info_imp.descuentos, 2)
            )
            fila_impuestos = {
                "fecha": fecha_str,
                "proveedor": proveedor_final,
                "tipo_comprobante": tipo_comp,
                "numero_comprobante": num_comp,
                "subtotal_neto": sub_neto_calc,
                "iva_total": info_imp.iva_total,
                "impuestos_internos": info_imp.impuestos_internos,
                "percepcion_iva": info_imp.percepcion_iva,
                "percepcion_iibb": info_imp.percepcion_iibb,
                "percepcion_municipal": info_imp.percepcion_municipal,
                "otros_impuestos": info_imp.otros_impuestos,
                "descuentos": info_imp.descuentos,
                "impuestos_total": info_imp.impuestos_totales,
                "monto_total": monto_float,
            }

        rot_ext = getattr(extraccion, "rotacion_grados", None) if extraccion is not None else None
        if rot_ext is not None:
            rotacion_grados: Optional[int] = normalizar_rotacion_grados(rot_ext)
        elif img_completa is not None and (
            estrategia_usada == "OCR_OFFLINE" or "QR_ARCA (OFFLINE)" in estrategia_usada
        ):
            rot_det = detectar_rotacion_local(img_completa)
            rotacion_grados = rot_det if rot_det else None
        else:
            rotacion_grados = None

        res = ResultadoProcesamiento(
            archivo=ruta,
            hash_sha256=h,
            estado=estado_final,
            estrategia=estrategia_usada,
            fila_gastos=fila_gastos,
            fila_revisar=fila_revisar,
            motivos=alertas,
            extraccion=extraccion,
            candidatos_huella=candidatos_huella,
            proveedor_id_asociado=proveedor_id_asoc,
            saldo_anterior=info_saldo.saldo_anterior,
            saldo_actual=info_saldo.saldo_actual,
            monto_con_saldo=info_saldo.monto_con_saldo,
            evidencia_saldo_anterior=info_saldo.evidencia,
            es_cuenta_corriente=info_saldo.es_cuenta_corriente,
            persistido=False,
            subtotal_neto=info_imp.subtotal_neto,
            impuestos_total=info_imp.impuestos_totales,
            impuestos_detalle=info_imp.detalle_dict,
            resumen_impuestos=info_imp.resumen_texto,
            fila_impuestos=fila_impuestos,
            fecha_original=fecha_orig_str,
            fecha_origen=res_fecha.origen,
            candidatos_fecha=res_fecha.candidatos,
            notas_automatizacion=notas_auto,
            reglas_aplicadas=reglas_aplicadas,
            duplicado_probable=duplicado_probable,
            proveedores_excluidos=res_reg_id.proveedores_excluidos,
            sugerencias_escala=sugerencias_escala,
            rotacion_grados=rotacion_grados,
        )

        # Si el pop-up interactivo está esperando revisar este ticket, diferir escritura en BD hasta que el usuario decida
        if not (deferir_si_revisar and estado_final == "REVISAR"):
            self._persistir(
                res,
                lote_id=lote_id,
                confirmado=False,
                guardar_en_memoria=True,
                contexto_lote=ctx_lote,
            )

        return res

    def _persistir(
        self,
        res: ResultadoProcesamiento,
        lote_id: str,
        confirmado: bool = False,
        guardar_en_memoria: bool = True,
        articulos_override: Optional[List[Any]] = None,
        contexto_lote: Optional[ContextoLote] = None,
    ) -> None:
        fila = res.fila_gastos or {}
        ext = res.extraccion
        cuit_clean = solo_digitos(ext.cuit_emisor) if ext and cuit_valido(ext.cuit_emisor) else None

        proveedor_final = (fila.get("proveedor") or self.cfg.proveedor_desconocido).strip()
        categoria_final = (fila.get("categoria") or "Compras y proveedores").strip()
        caja_final = (fila.get("caja") or "").strip()
        medio_pago_final = (fila.get("medio_pago") or "Efectivo").strip()
        fecha_str = fila.get("fecha") or date.today().strftime("%d-%m-%Y")
        monto_float = round(float(fila.get("monto") or 0.0), 2)
        tipo_comp = (fila.get("tipo_comprobante") or "Factura B").strip()
        num_comp = (fila.get("numero_comprobante") or "").strip()
        num_norm = normalizar_numero_comprobante(num_comp)
        prov_id_asoc = res.proveedor_id_asociado

        if guardar_en_memoria and (cuit_clean or (proveedor_final and proveedor_final != self.cfg.proveedor_desconocido)):
            if prov_id_asoc:
                prev = self.memoria.obtener(prov_id_asoc)
                if prev:
                    nom_prev = normalizar_texto(prev.get("proveedor_fudo") or prev.get("razon_social"))
                    if nom_prev != normalizar_texto(proveedor_final):
                        prov_id_asoc = None

            razon_para_guardar = (
                proveedor_final
                if (confirmado and not cuit_clean)
                else (ext.razon_social if ext else proveedor_final)
            )
            pid_guardado = self.memoria.guardar_proveedor(
                cuit=cuit_clean,
                razon_social=razon_para_guardar,
                proveedor_fudo=proveedor_final,
                categoria=categoria_final,
                caja=caja_final or None,
                medio_pago=medio_pago_final,
                confirmado=confirmado,
                pid=prov_id_asoc,
            )
            if pid_guardado and ext:
                senales = senales_de(ext, cuit_clean)
                self.memoria.agregar_senales(pid_guardado, senales)
                prov_id_asoc = pid_guardado
            elif pid_guardado:
                prov_id_asoc = pid_guardado

        res.proveedor_id_asociado = prov_id_asoc

        prov_nom_art = proveedor_final or (ext.razon_social if ext else None) or "Sin identificar"
        if articulos_override is not None:
            self.memoria.reemplazar_articulos_de_comprobante(
                res.hash_sha256,
                fecha=fecha_str,
                proveedor_id=prov_id_asoc,
                proveedor_nombre=prov_nom_art,
                articulos=articulos_override,
                tipo_comprobante=tipo_comp,
                numero_comprobante=num_comp,
                archivo=res.archivo.name,
            )
        elif ext and ext.articulos:
            self.memoria.guardar_articulos(
                comprobante_hash=res.hash_sha256,
                fecha=fecha_str,
                proveedor_id=prov_id_asoc,
                proveedor_nombre=prov_nom_art,
                articulos=ext.articulos,
                tipo_comprobante=tipo_comp,
                numero_comprobante=num_comp,
                archivo=res.archivo.name,
            )

        imp_det_json = json.dumps(res.impuestos_detalle, ensure_ascii=False) if res.impuestos_detalle else None
        reglas_json = json.dumps(res.reglas_aplicadas, ensure_ascii=False) if res.reglas_aplicadas else None
        self.memoria.registrar_comprobante(
            h=res.hash_sha256,
            cuit=cuit_clean,
            tipo=tipo_comp,
            numero_norm=num_norm,
            fecha=fecha_str,
            monto=monto_float,
            archivo=res.archivo.name,
            lote=lote_id,
            proveedor_id=prov_id_asoc,
            saldo_anterior=res.saldo_anterior,
            saldo_actual=res.saldo_actual,
            subtotal_neto=res.subtotal_neto,
            impuestos_total=res.impuestos_total if res.impuestos_total > 0 else None,
            impuestos_detalle=imp_det_json,
            fecha_original=res.fecha_original,
            fecha_origen=res.fecha_origen,
            reglas_aplicadas=reglas_json,
            categoria=categoria_final,
            medio_pago=medio_pago_final,
            caja=caja_final,
            comentario=fila.get("comentario"),
            proveedor_nombre=proveedor_final,
            rotacion_grados=res.rotacion_grados,
        )
        res.persistido = True

        if contexto_lote is not None:
            contexto_lote.registrar_en_lote(
                hash_sha256=res.hash_sha256,
                cuit=cuit_clean,
                tipo=tipo_comp,
                numero_norm=num_norm,
                numero_comprobante=num_comp,
                fecha_obj=parsear_fecha(fecha_str),
                monto=monto_float,
                archivo=res.archivo.name,
                proveedor_id=prov_id_asoc,
                proveedor_nombre=proveedor_final,
            )

    def persistir_borrador(
        self,
        res: ResultadoProcesamiento,
        lote_id: str,
        contexto_lote: Optional[ContextoLote] = None,
    ) -> ResultadoProcesamiento:
        """Persiste un resultado diferido sin marcarlo como confirmado (cuando el usuario omite el pop-up)."""
        if not res.persistido and res.fila_gastos is not None:
            self._persistir(
                res,
                lote_id=lote_id,
                confirmado=False,
                guardar_en_memoria=True,
                contexto_lote=contexto_lote,
            )
        return res

    def aplicar_correccion_y_persistir(
        self,
        res: ResultadoProcesamiento,
        correcciones: Dict[str, Any],
        lote_id: str,
        recordar_en_memoria: bool = True,
        contexto_lote: Optional[ContextoLote] = None,
    ) -> ResultadoProcesamiento:
        """Aplica correcciones del pop-up interactivo, aprende en memoria.db y marca el ticket como OK."""
        fila = dict(res.fila_gastos or {})
        comentario_anterior = fila.get("comentario") or ""

        proveedor = str(correcciones.get("proveedor") or fila.get("proveedor") or self.cfg.proveedor_desconocido).strip()
        if not proveedor:
            proveedor = self.cfg.proveedor_desconocido

        categoria = str(correcciones.get("categoria") or fila.get("categoria") or "Compras y proveedores").strip()
        medio_pago = str(correcciones.get("medio_pago") or fila.get("medio_pago") or "Efectivo").strip()
        caja = str(correcciones.get("caja") if correcciones.get("caja") is not None else (fila.get("caja") or "")).strip()
        tipo_comp = str(correcciones.get("tipo_comprobante") or fila.get("tipo_comprobante") or "Factura B").strip()
        num_comp = str(
            correcciones.get("numero_comprobante")
            if correcciones.get("numero_comprobante") is not None
            else (fila.get("numero_comprobante") or "")
        ).strip()

        fecha_raw = correcciones.get("fecha") or fila.get("fecha") or date.today().strftime("%d-%m-%Y")
        fecha_str = formatear_fecha_fudo(fecha_raw) or date.today().strftime("%d-%m-%Y")
        if fecha_str != fila.get("fecha"):
            res.fecha_origen = "confirmada_usuario"

        monto_raw = correcciones.get("monto") if correcciones.get("monto") is not None else fila.get("monto", 0.0)
        try:
            monto_float = round(float(monto_raw), 2)
        except (TypeError, ValueError):
            monto_float = round(float(fila.get("monto") or 0.0), 2)

        comentario_nuevo = str(
            correcciones.get("comentario") if correcciones.get("comentario") is not None else comentario_anterior
        ).strip()

        cuit_corr = solo_digitos(correcciones.get("cuit")) if correcciones.get("cuit") is not None else ""
        cuit_ext = solo_digitos(res.extraccion.cuit_emisor) if res.extraccion else ""
        cuit_final = cuit_corr if cuit_valido(cuit_corr) else (cuit_ext if cuit_valido(cuit_ext) else None)

        if res.extraccion:
            if cuit_final:
                res.extraccion.cuit_emisor = cuit_final
            if not res.extraccion.razon_social and proveedor != self.cfg.proveedor_desconocido:
                res.extraccion.razon_social = proveedor

        if "saldo_anterior" in correcciones:
            res.saldo_anterior = correcciones["saldo_anterior"]
        if "saldo_actual" in correcciones:
            res.saldo_actual = correcciones["saldo_actual"]
        if "rotacion_grados" in correcciones and correcciones["rotacion_grados"] is not None:
            res.rotacion_grados = normalizar_rotacion_grados(correcciones["rotacion_grados"])

        fecha_pago_val = None if fila.get("fecha_pago") is None and "fecha_pago" in fila else fecha_str
        res.fila_gastos = {
            "fecha": fecha_str,
            "monto": monto_float,
            "proveedor": proveedor,
            "categoria": categoria,
            "comentario": comentario_nuevo,
            "tipo_comprobante": tipo_comp,
            "numero_comprobante": num_comp,
            "medio_pago": medio_pago,
            "caja": caja,
            "fecha_pago": fecha_pago_val,
            "fecha_vencimiento": fila.get("fecha_vencimiento"),
        }
        if res.fila_impuestos is not None:
            res.fila_impuestos.update({
                "fecha": fecha_str,
                "proveedor": proveedor,
                "tipo_comprobante": tipo_comp,
                "numero_comprobante": num_comp,
                "monto_total": monto_float,
            })

        articulos_override: Optional[List[Any]] = None
        if "articulos" in correcciones and isinstance(correcciones["articulos"], list):
            arts_norm: List[Articulo] = []
            for raw_art in correcciones["articulos"]:
                d = normalizar_dict_articulo(raw_art)
                if not d["descripcion"]:
                    continue
                arts_norm.append(
                    Articulo(
                        descripcion=d["descripcion"],
                        cantidad=d["cantidad"],
                        cantidad_numerica=d["cantidad_numerica"],
                        unidad_medida=d["unidad_medida"],
                        precio_unitario=d["precio_unitario"],
                        importe=d["importe"],
                        impuestos=d["impuestos"] or 0.0,
                    )
                )
            articulos_override = arts_norm
            if res.extraccion is not None:
                res.extraccion.articulos = list(arts_norm)
        elif comentario_nuevo != comentario_anterior:
            articulos_override = (
                extraer_articulos_de_comentario(comentario_nuevo, monto_total=monto_float)
                if comentario_nuevo
                else []
            )

        res.estado = "OK"
        res.fila_revisar = None
        res.motivos = []

        self._persistir(
            res,
            lote_id=lote_id,
            confirmado=recordar_en_memoria,
            guardar_en_memoria=recordar_en_memoria,
            articulos_override=articulos_override,
            contexto_lote=contexto_lote,
        )
        return res
