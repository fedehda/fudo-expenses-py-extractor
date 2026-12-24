#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""FudoExtractor v2 - Extractor Inteligente y Portable de Comprobantes para Fudo
================================================================================
- Router por tipo de documento (Facturas con QR ARCA, tiques fiscales, remitos).
- Extracción determinística de QR de ARCA (CUIT, fecha, tipo, número, total, CAE).
- Extracción con IA (Gemini 3.8 Flash con fallback a Gemini 3.5 Flash-Lite / OpenAI).
- Memoria persistente SQLite por CUIT y reconocimiento por huella para comprobantes sin nombre.
- Validaciones determinísticas de CUIT, fechas, totales e integridad fiscal.
- Generación de 'Plantilla-Gastos.xlsx' oficial de 11 columnas + hoja 'Revisar'.
- Flujo de aprendizaje continuo con '--aprender'.
- Banco de pruebas y métricas con '--evaluar'.
"""

import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

# Consola de Windows segura
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from fudo.actualizador import actualizar_desde_git, consultar_ultima_version
from fudo.catalogo import CatalogoFudo
from fudo.config import APP_VERSION, BASE_DIR, Config, EXTENSIONES_VALIDAS, clave_valida
from fudo.evaluador import ejecutar_evaluacion
from fudo.excel import GestorExcel, aprender_de_excel
from fudo.extractores import MotorIA
from fudo.memoria import Memoria
from fudo.ocr_offline import easyocr_disponible
from fudo.router import RouterTickets, crear_contexto_lote, resumen_correlatividad_lote


def main():
    parser = argparse.ArgumentParser(
        description="FudoExtractor - Extracción inteligente de comprobantes para Fudo.",
        formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument(
        "--input", "-i",
        default="input_tickets",
        help="Carpeta con comprobantes a procesar (por defecto: input_tickets/)"
    )
    parser.add_argument(
        "--output", "-o",
        default="output_fudo",
        help="Carpeta donde se guardará el Excel generado (por defecto: output_fudo/)"
    )
    parser.add_argument(
        "--no-archive",
        action="store_true",
        help="No mover los comprobantes procesados a procesados/"
    )
    parser.add_argument(
        "--template", "-t",
        default=None,
        help="Ruta alternativa a Plantilla-Gastos.xlsx"
    )
    parser.add_argument(
        "--model", "-m",
        default=None,
        help="Modelo de IA principal (por defecto: GEMINI_MODEL de .env o gemini-3.8-flash)"
    )
    parser.add_argument(
        "--aprender", "-a",
        metavar="ARCHIVO_EXCEL",
        default=None,
        help="Aprender de un archivo Excel corregido por el usuario (actualiza la memoria de proveedores)"
    )
    parser.add_argument(
        "--evaluar",
        action="store_true",
        help="Ejecutar benchmarking con el banco de pruebas (pruebas/tickets_reales/)"
    )
    parser.add_argument(
        "--limite", "-l",
        type=int,
        default=None,
        help="Límite máximo de comprobantes a procesar o evaluar"
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=None,
        help="Límite de tiempo global en segundos para el proceso"
    )
    parser.add_argument(
        "--gui", "-g",
        action="store_true",
        help="Iniciar la interfaz gráfica de usuario (GUI) de control y precios"
    )
    parser.add_argument(
        "--cli",
        action="store_true",
        help="Forzar procesamiento por línea de comandos sin abrir la interfaz gráfica"
    )
    parser.add_argument(
        "--precios",
        nargs="?",
        const="output_fudo/Historico_Precios.xlsx",
        default=None,
        metavar="ARCHIVO_SALIDA",
        help="Exportar histórico analítico de precios y comparador de proveedores a Excel"
    )
    parser.add_argument(
        "--proveedor", "-p",
        type=str,
        default=None,
        help="Fijar proveedor para procesamiento por lote (asigna todas las facturas del lote y aprende sus patrones en común)"
    )
    parser.add_argument(
        "--renombrar", "-r",
        action="store_true",
        help="Renombrar automáticamente las imágenes procesadas en formato fecha_proveedor.ext"
    )
    parser.add_argument(
        "--version", "-v",
        action="store_true",
        help="Mostrar la versión instalada de FudoExtractor"
    )
    parser.add_argument(
        "--actualizar",
        action="store_true",
        help="Consultar actualizaciones disponibles en GitHub Releases"
    )
    args = parser.parse_args()

    if args.version:
        print(f"FudoExtractor v{APP_VERSION}")
        return

    if args.actualizar:
        info = consultar_ultima_version()
        print(f"[*] Versión actual: v{info.version_actual} ({Config.github_repo})")
        if info.error:
            print(f"[i] {info.error}")
        elif info.hay_nueva:
            print(f"[!] Nueva versión disponible: v{info.version_remota}")
            if info.url_descarga:
                print(f"    Descarga: {info.url_descarga}")
            print(f"    Release:  {info.url_release}")
        else:
            print("[OK] Ya tenés la última versión instalada.")
        if (BASE_DIR / ".git").exists() and not getattr(sys, "frozen", False):
            ok, msg = actualizar_desde_git(BASE_DIR)
            print(f"[*] git pull: {msg}" if ok else f"[!] git pull: {msg}")
        return

    # Si se abre FudoExtractor.exe con doble clic (sin argumentos), iniciar la GUI por defecto
    if getattr(sys, "frozen", False) and len(sys.argv) == 1 and not args.cli:
        args.gui = True

    # Modo 0: Interfaz Gráfica (GUI)
    if args.gui:
        try:
            from fudo.gui import iniciar_app
            iniciar_app()
        except Exception as exc:
            import traceback
            err_txt = traceback.format_exc()
            try:
                (BASE_DIR / "ultimo_error_gui.log").write_text(err_txt, encoding="utf-8")
            except Exception:
                pass
            print(f"[!] Error al iniciar la interfaz gráfica:\n{err_txt}")
            try:
                import tkinter as tk
                from tkinter import messagebox
                r = tk.Tk()
                r.withdraw()
                messagebox.showerror("Error al iniciar FudoExtractor", f"Ocurrió un error al abrir la app:\n\n{exc}\n\nDetalle guardado en ultimo_error_gui.log")
                r.destroy()
            except Exception:
                pass
            sys.exit(1)
        return

    # Modo 0.1: Exportación analítica de precios
    if args.precios:
        from fudo.memoria import Memoria
        from fudo.precios import exportar_historico_precios_excel
        mem = Memoria(BASE_DIR / "memoria.db")
        ruta_p = Path(args.precios).resolve()
        if not ruta_p.is_absolute():
            ruta_p = BASE_DIR / args.precios
        items = mem.consultar_todos_los_articulos(limite=50000)
        resumenes = mem.consultar_resumen_productos()
        if not items:
            print("[i] No hay compras registradas en el histórico de precios todavía.")
            return
        exportar_historico_precios_excel(items, resumenes, ruta_p)
        print(f"[OK] Reporte analítico de precios generado en:\n     {ruta_p}")
        return

    # Modo 1: Evaluación / Benchmarking
    if args.evaluar:
        ejecutar_evaluacion(modelo=args.model, limite=args.limite, timeout_max_segundos=args.timeout)
        return

    # Modo 2: Aprendizaje desde Excel corregido
    if args.aprender:
        print("\n" + "=" * 65)
        print("          FUDO EXTRACTOR - MÓDULO DE APRENDIZAJE")
        print("=" * 65)
        ruta_xlsx = Path(args.aprender).resolve()
        if not ruta_xlsx.exists():
            ruta_xlsx = (BASE_DIR / args.aprender).resolve()
        if not ruta_xlsx.exists():
            print(f"[!] Error: no se encontró el archivo Excel: {args.aprender}")
            sys.exit(1)

        memoria = Memoria(BASE_DIR / "memoria.db")
        catalogo = CatalogoFudo(template_path=Path(args.template).resolve() if args.template else None)
        print(f"[*] Leyendo correcciones desde: {ruta_xlsx.name}")
        res = aprender_de_excel(ruta_xlsx, memoria, catalogo)
        print(f"[OK] Proveedores confirmados/actualizados: {res['proveedores_confirmados']}")
        print(f"[OK] Comprobantes de revisión procesados:   {res['revisiones_procesadas']}")
        print("La memoria ahora recordará estas asociaciones en futuras extracciones.")
        print("=" * 65)
        return

    # Modo 3: Extracción normal de comprobantes
    print("=" * 65)
    print("       FUDO EXTRACTOR v2 - PROCESADOR INTELIGENTE")
    print("       (QR ARCA + IA Multimodal + Memoria por Huella)")
    print("=" * 65)
    print(f"[*] Directorio base: {BASE_DIR}")

    dir_input = (BASE_DIR / args.input).resolve()
    dir_output = (BASE_DIR / args.output).resolve()
    dir_procesados = (BASE_DIR / "procesados").resolve()

    dir_input.mkdir(parents=True, exist_ok=True)
    dir_output.mkdir(parents=True, exist_ok=True)
    dir_procesados.mkdir(parents=True, exist_ok=True)

    archivos = sorted([p for p in dir_input.rglob("*") if p.is_file() and p.suffix.lower() in EXTENSIONES_VALIDAS])
    if args.limite and args.limite > 0:
        archivos = archivos[:args.limite]

    if not archivos:
        print(f"\n[i] No se encontraron comprobantes en la carpeta:\n    {dir_input}")
        print("    Copia tus fotos o PDFs en esa carpeta y vuelve a ejecutar el programa.")
        print("=" * 65)
        sys.exit(0)

    print(f"[*] Comprobantes encontrados para procesar: {len(archivos)}")

    # Inicializar componentes
    catalogo = CatalogoFudo(template_path=Path(args.template).resolve() if args.template else None)
    if catalogo.template_file:
        print(f"[*] Plantilla de Fudo: {catalogo.template_file.name} (Cat: {len(catalogo.categorias)} | Prov: {len(catalogo.proveedores)})")

    memoria = Memoria(BASE_DIR / "memoria.db")
    print(f"[*] Memoria SQLite activa: {memoria.db_path.name}")

    lote_inc = memoria.obtener_ultimo_lote_incompleto()
    if lote_inc and int(lote_inc.get("comprobantes_guardados") or 0) > 0:
        print(
            f"[!] Aviso: el lote anterior '{lote_inc['lote_id']}' no terminó "
            f"({lote_inc['comprobantes_guardados']} comprobante(s) guardados en memoria.db)."
        )
        print("    Podés recuperarlos abriendo la GUI o desde 'Historial y Calendario'.")

    motor_ia = MotorIA(modelo=args.model)
    print(f"[*] Motores: {motor_ia.descripcion()}")
    if easyocr_disponible():
        print("    - OCR local: EasyOCR disponible para contingencia offline")
    print("-" * 65)

    router = RouterTickets(catalogo=catalogo, memoria=memoria, motor_ia=motor_ia)
    contexto_lote = crear_contexto_lote(memoria, archivos=archivos, cfg=Config)

    filas_gastos = []
    filas_revisar = []
    filas_impuestos = []
    archivos_ok = []
    archivos_pendientes = []
    total_monto = 0.0
    lote_id = f"lote_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    memoria.iniciar_lote(
        lote_id,
        origen="cli",
        dir_in=str(dir_input),
        dir_out=str(dir_output),
        archivos_total=len(archivos),
    )

    # Mapeo de resultados para posible renombrado: {Path: (fecha, proveedor, nro_comp)}
    info_archivos = {}

    for idx, arch in enumerate(archivos, start=1):
        print(f"[{idx}/{len(archivos)}] Analizando: {arch.name}...")
        try:
            res = router.procesar(
                arch,
                lote_id=lote_id,
                proveedor_fijado=args.proveedor,
                contexto_lote=contexto_lote,
            )

            if res.estado == "DUPLICADO":
                print(f"    [!] Omitido (duplicado): {res.motivos[0]}")
                continue

            if res.estado == "DESCARTADO":
                print(f"    [-] Descartado por regla: {res.motivos[0] if res.motivos else ''}")
                continue

            if res.estado == "PENDIENTE":
                print(f"    [⏳] Encolado como pendiente: {res.motivos[0]}")
                archivos_pendientes.append(arch)
                continue

            if res.estado == "ERROR":
                print(f"    [!] Error en comprobante: {'; '.join(res.motivos)}")
                continue

            # Comprobante resuelto (OK o REVISAR)
            if res.fila_gastos:
                filas_gastos.append(res.fila_gastos)
                archivos_ok.append(arch)
                monto = float(res.fila_gastos.get("monto", 0.0))
                total_monto += monto

                info_archivos[arch] = (
                    res.fila_gastos.get("fecha"),
                    res.fila_gastos.get("proveedor"),
                    res.fila_gastos.get("numero_comprobante")
                )

                if not res.persistido:
                    router.persistir_borrador(res, lote_id=lote_id, contexto_lote=contexto_lote)

                if res.fila_impuestos:
                    filas_impuestos.append(res.fila_impuestos)

                tag_estado = "[OK]" if res.estado == "OK" else "[REVISAR]"
                prov_str = res.fila_gastos.get("proveedor", "")
                cat_str = res.fila_gastos.get("categoria", "")
                print(f"    {tag_estado} ({res.estrategia}) | {prov_str} | {cat_str} | ${monto:,.2f}")
                if res.notas_automatizacion:
                    for nota in res.notas_automatizacion:
                        print(f"      Auto: {nota}")
                if res.motivos:
                    print(f"      Alertas: {'; '.join(res.motivos)}")

            if res.fila_revisar:
                filas_revisar.append(res.fila_revisar)

            time.sleep(Config.pausa_entre_tickets)

        except Exception as e:
            print(f"    [!] Error inesperado al procesar {arch.name}: {e}")
        finally:
            memoria.actualizar_progreso_lote(lote_id, archivos_procesados=idx)

    if not filas_gastos:
        memoria.finalizar_lote(lote_id, ruta_excel=None)
        if archivos_pendientes:
            print(f"\n[i] Todos los comprobantes ({len(archivos_pendientes)}) quedaron en cola de pendientes.")
            print("    Se intentarán nuevamente cuando haya conexión a internet.")
        else:
            print("\n[!] No se pudieron extraer datos de los comprobantes ingresados.")
        sys.exit(0)

    # Generar el archivo Excel
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    nombre_excel = f"Gastos_Fudo_{timestamp}.xlsx"
    salida_excel = dir_output / nombre_excel

    gestor = GestorExcel(template_path=catalogo.template_file, catalogo=catalogo)
    wb = gestor.crear_workbook(salida_excel)
    gestor.escribir_lote(wb, filas_gastos, filas_revisar, filas_impuestos=filas_impuestos)
    wb.save(salida_excel)
    wb.close()
    memoria.finalizar_lote(lote_id, ruta_excel=str(salida_excel))

    print("\n" + "=" * 65)
    print("                    RESUMEN DEL PROCESO")
    print("=" * 65)
    print(f"[*] Comprobantes procesados:          {len(archivos_ok)} de {len(archivos)}")
    if filas_revisar:
        print(f"[*] Comprobantes en hoja 'Revisar':    {len(filas_revisar)} (requieren tu confirmación)")
    if archivos_pendientes:
        print(f"[*] Comprobantes pendientes:           {len(archivos_pendientes)} (permanecen en input_tickets/)")
    print(f"[*] Monto total acumulado:            ${total_monto:,.2f}")
    print(f"[*] Archivo Fudo generado:           {salida_excel.name}")
    print(f"    Ruta:                            {salida_excel}")

    res_corr, huecos_rec = resumen_correlatividad_lote(memoria, contexto_lote)
    if res_corr:
        print(
            f"[*] Correlatividad ({res_corr.desde.strftime('%d-%m')} al {res_corr.hasta.strftime('%d-%m')}): "
            f"{len(res_corr.dias_cubiertos)} cubiertos | "
            f"{len(res_corr.dias_excepcion)} francos/excepciones | "
            f"{len(res_corr.huecos)} huecos ({res_corr.cobertura_pct:.0f}%)"
        )
        if res_corr.huecos:
            print("    Huecos sin cubrir:               " + ", ".join(h.strftime("%d-%m-%Y") for h in res_corr.huecos))
    if huecos_rec:
        for p_nom, h_dias in huecos_rec:
            print(f"    [!] Proveedor diario '{p_nom}' sin ticket en: " + ", ".join(d.strftime("%d-%m-%Y") for d in h_dias))

    # Archivar / Renombrar los comprobantes procesados con éxito
    if not args.no_archive:
        import shutil
        from fudo.imagen import generar_nombre_estandarizado
        for arch in archivos_ok:
            if args.renombrar and arch in info_archivos:
                f_f, p_f, n_f = info_archivos[arch]
                nuevo_nom = generar_nombre_estandarizado(f_f, p_f, arch.suffix, n_f)
                destino = dir_procesados / nuevo_nom
            else:
                destino = dir_procesados / arch.name

            if destino.exists() and destino != arch:
                destino = dir_procesados / f"{destino.stem}_{timestamp}{destino.suffix}"
            try:
                shutil.move(str(arch), str(destino))
            except Exception as e:
                print(f"[!] No se pudo mover {arch.name} a procesados/: {e}")
        print(f"[*] Comprobantes archivados en:       {dir_procesados.name}/" + (" (renombrados fecha_proveedor)" if args.renombrar else ""))


    if filas_revisar:
        print("\n[TIP] Abre el Excel generado y consulta la hoja 'Revisar'.")
        print("      Una vez corregidos los proveedores o categorías en la hoja 'Gastos',")
        print(f"      ejecuta: FudoExtractor.exe --aprender {salida_excel.name}")
        print("      para que el sistema aprenda tus preferencias.")

    print("\n[OK] Proceso finalizado. El archivo generado está listo para importar en Fudo.")
    print("=" * 65)


if __name__ == "__main__":
    main()
