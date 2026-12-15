"""Pruebas unitarias para el motor de fechas, metadatos EXIF/WhatsApp y correlatividad."""
from datetime import date
import tempfile
from pathlib import Path

from PIL import Image

from fudo.fechas import (
    PistaFechaArchivo,
    analizar_correlatividad,
    evaluar_fecha_comprobante,
    extraer_pistas_fecha_archivo,
    intentar_inversion_ddmm,
)


def test_inversion_ddmm_y_autocorreccion_fuera_de_ventana():
    hoy = date(2026, 12, 14)

    # Caso: comprobante del 10 de diciembre de 2026 leído por la IA invertido como 12 de octubre (63 días atrás > 21)
    fecha_mal_leida = date(2026, 10, 12)
    assert intentar_inversion_ddmm(fecha_mal_leida) == date(2026, 12, 10)

    res = evaluar_fecha_comprobante(
        fecha_extraida=fecha_mal_leida,
        tiene_qr=False,
        max_dias=21,
        autocorregir_ddmm=True,
        hoy=hoy,
    )
    assert res.fecha_final == date(2026, 12, 10)
    assert res.fecha_original == date(2026, 10, 12)
    assert res.origen == "autocorregida_ddmm"
    assert res.fue_autocorregida is True
    assert res.alertas == []
    assert any("autocorregida" in n.lower() for n in res.notas_log)


def test_qr_arca_no_autocorrige_ddmm():
    hoy = date(2026, 12, 14)
    fecha_qr = date(2026, 10, 12)  # hace 63 días

    res = evaluar_fecha_comprobante(
        fecha_extraida=fecha_qr,
        tiene_qr=True,
        max_dias=21,
        autocorregir_ddmm=True,
        hoy=hoy,
    )
    assert res.fecha_final == date(2026, 10, 12)
    assert res.origen == "qr_arca"
    assert res.fue_autocorregida is False
    assert len(res.alertas) == 1
    assert "63 días" in res.alertas[0]


def test_no_autocorregir_ni_sugerir_sobre_franco_rotativo():
    hoy = date(2026, 12, 14)
    # 10-12 es franco marcado -> si la IA leyó 12-10, NO debe autocorregir a un franco
    excepciones = {date(2026, 12, 10): "franco"}
    res = evaluar_fecha_comprobante(
        fecha_extraida=date(2026, 10, 12),
        tiene_qr=False,
        dias_excepcion=excepciones,
        max_dias=21,
        autocorregir_ddmm=True,
        hoy=hoy,
    )
    assert res.fue_autocorregida is False
    assert res.alertas  # Debe alertar en vez de pisar silenciosamente


def test_anio_mal_impreso_sugiere_anio_actual():
    hoy = date(2026, 12, 14)
    res = evaluar_fecha_comprobante(
        fecha_extraida=date(2025, 12, 11),
        tiene_qr=False,
        max_dias=21,
        hoy=hoy,
    )
    assert res.alertas
    assert res.candidatos
    assert res.candidatos[0].fecha == date(2026, 12, 11)
    assert res.candidatos[0].fuente == "anio_corregido"


def test_correlatividad_respeta_francos_rotativos():
    desde = date(2026, 12, 8)
    hasta = date(2026, 12, 14)
    cubiertas = {date(2026, 12, 8), date(2026, 12, 9), date(2026, 12, 11), date(2026, 12, 13), date(2026, 12, 14)}
    # El 10 fue franco (lo cargó otro en Fudo), el 12 quedó hueco real
    excepciones = {date(2026, 12, 10): "franco"}

    corr = analizar_correlatividad(cubiertas, excepciones, desde, hasta)
    assert date(2026, 12, 10) not in corr.huecos
    assert corr.huecos == [date(2026, 12, 12)]
    assert len(corr.dias_cubiertos) == 5


def test_sin_fecha_sugiere_hueco_de_proveedor_diario_y_respeta_franco():
    hoy = date(2026, 12, 14)
    cub_prov = {date(2026, 12, 10), date(2026, 12, 11), date(2026, 12, 13), date(2026, 12, 14)}
    # El 12 está libre y el 14 ya está cubierto; el 09 también libre pero más viejo; el 12 es el hueco principal
    excepciones = {date(2026, 12, 9): "franco"}

    res = evaluar_fecha_comprobante(
        fecha_extraida=None,
        tiene_qr=False,
        pistas_archivo=[],
        fechas_cubiertas_proveedor=cub_prov,
        es_proveedor_recurrente=True,
        dias_excepcion=excepciones,
        max_dias=21,
        hoy=hoy,
    )
    assert res.origen == "sin_fecha_sugerida"
    assert res.alertas  # Nunca pasa en silencio como OK sin fecha
    assert res.candidatos
    assert res.candidatos[0].fecha == date(2026, 12, 12)
    assert res.candidatos[0].fuente == "hueco_proveedor"
    # El franco del 09-12 nunca debe aparecer como candidato
    assert all(c.fecha != date(2026, 12, 9) for c in res.candidatos)


def test_extraer_pistas_whatsapp_y_exif_y_regla_usar_exif_si_falta():
    hoy = date(2026, 12, 14)
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)

        # 1. Nombre WhatsApp
        wa1 = tmp / "IMG-20261212-WA0004.jpg"
        Image.new("RGB", (50, 50), color="white").save(wa1, format="JPEG")
        pistas_wa1 = extraer_pistas_fecha_archivo(wa1, hoy=hoy)
        assert any(p.fecha == date(2026, 12, 12) and p.fuente == "nombre_whatsapp" for p in pistas_wa1)

        wa2 = tmp / "WhatsApp Image 2026-12-11 at 10.20.30.jpeg"
        Image.new("RGB", (50, 50), color="white").save(wa2, format="JPEG")
        pistas_wa2 = extraer_pistas_fecha_archivo(wa2, hoy=hoy)
        assert any(p.fecha == date(2026, 12, 11) and p.fuente == "nombre_whatsapp" for p in pistas_wa2)

        # 2. Foto sin fecha en el nombre pero con EXIF DateTimeOriginal
        foto_exif = tmp / "ticket_panaderia.jpg"
        img = Image.new("RGB", (60, 60), color="white")
        exif = img.getexif()
        exif[36867] = "2026:12:13 09:15:00"
        img.save(foto_exif, format="JPEG", exif=exif.tobytes())

        pistas_ex = extraer_pistas_fecha_archivo(foto_exif, hoy=hoy)
        assert any(p.fecha == date(2026, 12, 13) and p.fuente == "exif" for p in pistas_ex)

        # 3. Política de regla usar_exif_si_falta aplica la fecha automáticamente sin alerta
        res = evaluar_fecha_comprobante(
            fecha_extraida=None,
            tiene_qr=False,
            pistas_archivo=pistas_ex,
            politica_fecha="usar_exif_si_falta",
            max_dias=21,
            hoy=hoy,
        )
        assert res.fecha_final == date(2026, 12, 13)
        assert res.origen == "exif_regla"
        assert res.alertas == []
