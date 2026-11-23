"""Router de procesamiento: decide la estrategia por tipo de ticket,
resuelve la identidad del proveedor (por CUIT, catálogo o huella),
ejecuta validaciones determinísticas y prepara las filas para Fudo.
"""
from dataclasses import dataclass, field
from datetime import date, datetime
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .catalogo import CatalogoFudo
from .config import Config
from .esquema import ExtraccionComprobante, TipoDocumento
from .extractores import IANoDisponible, MotorIA, construir_prompt
from .huella import Candidato, rankear, senales_de
from .imagen import abrir_imagen, hash_archivo, optimizar_para_ia
from .memoria import Memoria
from .ocr_offline import easyocr_disponible, extraer_con_ocr_offline
from .precios import extraer_articulos_de_comentario
from .qr_arca import DatosQR, leer_qr_arca
from .validaciones import (
    analizar_saldo_anterior,
    cuit_valido,
    evaluar_y_prorratear_impuestos,
    formatear_cuit,
    formatear_fecha_fudo,
    normalizar_medio_pago,
    normalizar_numero_comprobante,
    normalizar_texto,
    parsear_fecha,
    solo_digitos,
    validar_fecha,
)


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
    ) -> ResultadoProcesamiento:
        h = hash_archivo(ruta)

        # 1. Detección de duplicado por contenido exacto (hash SHA-256)
        archivo_previo = self.memoria.hash_procesado(h)
        if archivo_previo:
            return ResultadoProcesamiento(
                archivo=ruta,
                hash_sha256=h,
                estado="DUPLICADO",
                estrategia="HASH_DUPLICADO",
                motivos=[f"Este archivo ya fue procesado anteriormente (original: {archivo_previo})"]
            )

        img_completa = abrir_imagen(ruta)
        datos_qr: Optional[DatosQR] = None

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
                    # IA no disponible pero tenemos el QR: podemos procesar la cabecera exacta offline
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

            # Forzar los campos fiscales determinísticos del QR
            extraccion.cuit_emisor = datos_qr.cuit
            extraccion.fecha_emision = datos_qr.fecha
            extraccion.tipo_comprobante = datos_qr.tipo_fudo
            extraccion.numero_comprobante = datos_qr.numero
            extraccion.monto_total = datos_qr.importe_pesos

        else:
            # Sin QR: extracción general con IA
            if self.ia.disponible:
                try:
                    prompt = construir_prompt(self.catalogo, proveedor_fijado=proveedor_fijado)
                    res_ia = self.ia.extraer(bytes_ia, mime_ia, prompt)
                    extraccion = res_ia.extraccion
                    estrategia_usada = res_ia.motor

                except IANoDisponible as e:
                    # IA no respondió: probar OCR local si está disponible o mandar a pendientes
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
                # Sin IA configurada: probar OCR local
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

        # Cuadratura tributaria y prorrateo de IVA / internos / percepciones dentro de cada artículo
        monto_float = round(float(info_saldo.monto_compra_sugerido or 0.0), 2)
        info_imp = evaluar_y_prorratear_impuestos(
            extraccion.articulos,
            monto_float,
            getattr(extraccion, "impuestos", None),
        )
        if info_imp.articulos_con_impuestos:
            extraccion.articulos = info_imp.articulos_con_impuestos

        # 4. Reconciliación del Proveedor y Memoria por Huella
        cuit_clean = extraccion.cuit_emisor if cuit_valido(extraccion.cuit_emisor) else None
        proveedor_final = ""
        categoria_final = ""
        caja_final = ""
        medio_pago_final = ""
        proveedor_id_asoc = None
        candidatos_huella: List[Candidato] = []
        motivo_proveedor = ""

        # A0) Proveedor fijado explícitamente por el usuario para el lote
        if proveedor_fijado and proveedor_fijado.strip():
            proveedor_final = proveedor_fijado.strip()
            motivo_proveedor = f"Lote asignado a '{proveedor_final}'"
            mem_fij = self.memoria.buscar_por_nombre(proveedor_final)
            if mem_fij:
                categoria_final = mem_fij["categoria_habitual"] or ""
                caja_final = mem_fij["caja_habitual"] or ""
                medio_pago_final = mem_fij["medio_pago_habitual"] or ""
                proveedor_id_asoc = mem_fij["id"]
            else:
                prov_cat, _ = self.catalogo.proveedor_catalogo(proveedor_final)
                if prov_cat:
                    proveedor_final = prov_cat

        # A) Búsqueda por CUIT en memoria
        if not proveedor_final:
            datos_mem_cuit = self.memoria.buscar_por_cuit(cuit_clean) if cuit_clean else None
            if datos_mem_cuit:
                proveedor_final = datos_mem_cuit["proveedor_fudo"] or datos_mem_cuit["razon_social"]
                categoria_final = datos_mem_cuit["categoria_habitual"] or ""
                caja_final = datos_mem_cuit["caja_habitual"] or ""
                medio_pago_final = datos_mem_cuit["medio_pago_habitual"] or ""
                proveedor_id_asoc = datos_mem_cuit["id"]
                motivo_proveedor = f"CUIT {formatear_cuit(cuit_clean)} en memoria"

        # B) Coincidencia por nombre en catálogo o memoria
        if not proveedor_final:
            nombre_cand = extraccion.proveedor_fudo_match or extraccion.razon_social
            prov_cat, puntaje_cat = self.catalogo.proveedor_catalogo(nombre_cand)
            if prov_cat and puntaje_cat >= 0.88:
                proveedor_final = prov_cat
                motivo_proveedor = f"Catálogo Fudo ({puntaje_cat:.0%})"
                # Buscar si tenemos datos habituales de este proveedor del catálogo
                mem_cat = self.memoria.buscar_por_nombre(prov_cat)
                if mem_cat:
                    categoria_final = mem_cat["categoria_habitual"] or ""
                    caja_final = mem_cat["caja_habitual"] or ""
                    medio_pago_final = mem_cat["medio_pago_habitual"] or ""
                    proveedor_id_asoc = mem_cat["id"]

        # C) Comprobantes sin nombre / remitos / presupuestos: Memoria por Huella
        es_sin_nombre = (not extraccion.tiene_nombre_emisor) or (not proveedor_final and not extraccion.razon_social)
        if not proveedor_final or es_sin_nombre:
            senales = senales_de(extraccion, cuit_clean)
            todas_senales = self.memoria.todas_las_senales()
            candidatos_huella = rankear(senales, todas_senales, top=3)

            if candidatos_huella:
                mejor = candidatos_huella[0]
                if mejor.puntaje >= self.cfg.umbral_huella_alto:
                    # Coincidencia fuerte por huella (teléfono, alias, etc.)
                    proveedor_final = mejor.nombre
                    proveedor_id_asoc = mejor.proveedor_id
                    motivo_proveedor = f"Huella {mejor.puntaje:.0%} ({'; '.join(mejor.razones[:2])})"
                    mem_huella = self.memoria.obtener(mejor.proveedor_id)
                    if mem_huella:
                        categoria_final = mem_huella["categoria_habitual"] or ""
                        caja_final = mem_huella["caja_habitual"] or ""
                        medio_pago_final = mem_huella["medio_pago_habitual"] or ""
                elif mejor.puntaje >= self.cfg.umbral_huella_gris:
                    # Zona gris: se sugiere el mejor pero se envía a revisión
                    proveedor_final = mejor.nombre
                    proveedor_id_asoc = mejor.proveedor_id
                    motivo_proveedor = f"Sugerido por huella ({mejor.puntaje:.0%})"
                else:
                    proveedor_final = self.cfg.proveedor_desconocido
                    motivo_proveedor = "Proveedor sin nombre ni huella conocida"
            else:
                proveedor_final = extraccion.razon_social or self.cfg.proveedor_desconocido
                motivo_proveedor = "Nuevo proveedor sin señales previas"

        # Categoría fallback
        if not categoria_final:
            cat_sug, _ = self.catalogo.categoria_valida(extraccion.categoria_fudo_sugerida)
            categoria_final = cat_sug or "Compras y proveedores"

        # Medio de pago fallback (si es cuenta corriente y no hay medio explícito, sugerir Cta. Cte.)
        medio_ticket = normalizar_medio_pago(extraccion.medio_pago_impreso, self.catalogo.medios_pago)
        if medio_ticket:
            medio_pago_final = medio_ticket
        elif (info_saldo.es_cuenta_corriente or info_saldo.saldo_anterior is not None) and "Cta. Cte." in self.catalogo.medios_pago:
            medio_pago_final = "Cta. Cte."
        elif not medio_pago_final:
            medio_pago_final = "Efectivo"

        # Comentario (Artículos detallados)
        partes_articulos = []
        for art in extraccion.articulos:
            txt = art.descripcion.strip()
            if art.cantidad:
                txt = f"{art.cantidad} {txt}"
            if art.importe:
                txt = f"{txt} (${art.importe:,.2f})"
            partes_articulos.append(txt)

        detalle_str = ", ".join(partes_articulos)
        if not detalle_str:
            detalle_str = extraccion.razon_social or "Comprobante de compra"

        prefijo_comentario = ""
        if estrategia_usada == "OCR_OFFLINE":
            prefijo_comentario = "[REVISAR - OCR LOCAL] "
        elif "OPENAI" in estrategia_usada:
            prefijo_comentario = "[FALLBACK OPENAI] "
        elif "Huella" in motivo_proveedor:
            prefijo_comentario = f"[{motivo_proveedor}] "

        comentario_final = f"{prefijo_comentario}{detalle_str}"

        # 5. Validaciones determinísticas
        alertas: List[str] = []

        # A) CUIT
        if cuit_clean:
            if not cuit_valido(cuit_clean):
                alertas.append(f"CUIT inválido ({cuit_clean})")
        elif extraccion.tipo_documento in (TipoDocumento.factura_electronica, TipoDocumento.tique_fiscal):
            alertas.append("Comprobante fiscal sin CUIT de emisor legible")

        # B) Fecha
        fecha_obj = parsear_fecha(extraccion.fecha_emision)
        alerta_fecha = validar_fecha(fecha_obj, self.cfg.max_dias_antiguedad)
        if alerta_fecha:
            alertas.append(alerta_fecha)
        fecha_str = formatear_fecha_fudo(fecha_obj) if fecha_obj else date.today().strftime("%d-%m-%Y")

        # C) Monto, saldos anteriores y coherencia tributaria de ítems
        if info_saldo.alertas:
            alertas.extend(info_saldo.alertas)
        if monto_float <= 0:
            alertas.append("Monto total es cero o ilegible")
        elif info_imp.alerta:
            alertas.append(info_imp.alerta)

        # D) Tipo de comprobante
        tipo_comp = extraccion.tipo_comprobante or "Factura B"
        if tipo_comp not in self.catalogo.tipos_comprobante:
            tipo_comp = "Factura B"

        num_comp = extraccion.numero_comprobante or ""
        num_norm = normalizar_numero_comprobante(num_comp)

        # E) Duplicado fiscal (mismo CUIT + tipo + número)
        dup_fiscal = self.memoria.duplicado_fiscal(cuit_clean, tipo_comp, num_norm)
        if dup_fiscal:
            alertas.append(f"Duplicado fiscal de {dup_fiscal} (CUIT {cuit_clean} {tipo_comp} {num_comp})")

        # F) Proveedor sin identificar o con huella de baja confianza (si no fue fijado manualmente)
        if not (proveedor_fijado and proveedor_fijado.strip()):
            if proveedor_final == self.cfg.proveedor_desconocido:
                alertas.append("Proveedor no identificado (requiere asignación manual)")
            elif candidatos_huella and candidatos_huella[0].puntaje < self.cfg.umbral_huella_alto:
                cand_str = ", ".join(f"{c.nombre} ({c.puntaje:.0%})" for c in candidatos_huella[:2])
                alertas.append(f"Huella en zona de duda: {cand_str}")

        # G) Baja legibilidad reportada por la IA
        if getattr(extraccion, "legibilidad", None) == "mala":
            alertas.append("Legibilidad mala del comprobante (verificar datos extraídos)")

        # Si había advertencias en el QR (ej: es Nota de Crédito)
        if datos_qr and datos_qr.advertencias:
            alertas.extend(datos_qr.advertencias)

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
            "fecha_pago": fecha_str,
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
        )

        # Si el pop-up interactivo está esperando revisar este ticket, diferir escritura en BD hasta que el usuario decida
        if not (deferir_si_revisar and estado_final == "REVISAR"):
            self._persistir(res, lote_id=lote_id, confirmado=False, guardar_en_memoria=True)

        return res

    def _persistir(
        self,
        res: ResultadoProcesamiento,
        lote_id: str,
        confirmado: bool = False,
        guardar_en_memoria: bool = True,
        articulos_override: Optional[List[Any]] = None,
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

        # Guardar automáticamente en memoria si corresponde y el proveedor es válido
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

        # Guardar artículos en el histórico de precios
        arts_a_guardar = articulos_override if articulos_override is not None else (ext.articulos if ext else [])
        if arts_a_guardar:
            self.memoria.guardar_articulos(
                comprobante_hash=res.hash_sha256,
                fecha=fecha_str,
                proveedor_id=prov_id_asoc,
                proveedor_nombre=proveedor_final or (ext.razon_social if ext else None) or "Sin identificar",
                articulos=arts_a_guardar,
                tipo_comprobante=tipo_comp,
                numero_comprobante=num_comp,
                archivo=res.archivo.name,
            )

        # Registrar comprobante en la base para recordar duplicados futuros y auditar saldos/impuestos
        imp_det_json = json.dumps(res.impuestos_detalle, ensure_ascii=False) if res.impuestos_detalle else None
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
        )
        res.persistido = True

    def persistir_borrador(self, res: ResultadoProcesamiento, lote_id: str) -> ResultadoProcesamiento:
        """Persiste un resultado diferido sin marcarlo como confirmado (cuando el usuario omite el pop-up)."""
        if not res.persistido and res.fila_gastos is not None:
            self._persistir(res, lote_id=lote_id, confirmado=False, guardar_en_memoria=True)
        return res

    def aplicar_correccion_y_persistir(
        self,
        res: ResultadoProcesamiento,
        correcciones: Dict[str, Any],
        lote_id: str,
        recordar_en_memoria: bool = True,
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

        monto_raw = correcciones.get("monto") if correcciones.get("monto") is not None else fila.get("monto", 0.0)
        try:
            monto_float = round(float(monto_raw), 2)
        except (TypeError, ValueError):
            monto_float = round(float(fila.get("monto") or 0.0), 2)

        comentario_nuevo = str(
            correcciones.get("comentario") if correcciones.get("comentario") is not None else comentario_anterior
        ).strip()

        # CUIT corregido o heredado si es válido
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
            "fecha_pago": fecha_str,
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
        if comentario_nuevo != comentario_anterior:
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
        )
        return res
