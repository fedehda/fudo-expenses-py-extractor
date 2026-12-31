"""FudoExtractor GUI - Interfaz de Escritorio Nativa (Tkinter / ttk).
Integra:
1. Procesamiento de comprobantes con logs y barra de progreso en vivo.
2. Histórico de precios, comparador de mejor proveedor y análisis temporal.
3. Alertas de aumentos de precios / inflación.
4. Ficha de productos por proveedor.
5. Herramientas de aprendizaje contable (--aprender) y evaluación (--evaluar).
"""
import os
import subprocess
import sys
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText
from typing import Any, Dict, List, Optional, Tuple

from .actualizador import (
    InfoActualizacion,
    actualizar_desde_git,
    consultar_ultima_version,
    descargar_actualizacion,
    es_ejecutable_compilado,
    lanzar_actualizacion_windows,
)
from .catalogo import CatalogoFudo
from .combobox_buscable import ComboboxBuscable
from .config import APP_VERSION, BASE_DIR, Config, clave_valida
from .dialogo_precios import DialogoAuditarEscala, DialogoUnificarProductos
from .excel import GestorExcel, aprender_de_excel
from .extractores import MotorIA
from .fudo_api import ClienteFudoAPI
from .memoria import Memoria
from .precios import (
    ItemHistorico,
    ResumenProducto,
    exportar_historico_precios_excel,
    normalizar_producto,
)
from .imagen import generar_nombre_estandarizado
from .popup_revision import DecisionRevision, mostrar_dialogo_revision
from .router import RouterTickets, crear_contexto_lote, resumen_correlatividad_lote
from .sidebar import SidebarMenuFrame
from .tab_config_fudo import TabConfigFudo
from .tab_historial import DialogoFrancosRapidos, TabHistorialCalendario
from .tab_inventario import TabInventarioFudo
from .tab_planificacion import TabPlanificacionPedidos
from .tab_reglas import TabReglasExcepciones
from .validaciones import parsear_monto_ar


class FudoExtractorGUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"FudoExtractor v{APP_VERSION} — Centro de Control Contable, Stock & Precios")
        self.root.geometry("1220x760")
        self.root.minsize(1040, 640)

        # Configuración de rutas y memoria
        self.base_dir = BASE_DIR
        self.db_path = self.base_dir / "memoria.db"
        self.memoria = Memoria(self.db_path)
        self.catalogo = CatalogoFudo()
        self.motor_ia = MotorIA()
        self.fudo_api = ClienteFudoAPI()

        # Variables de estado
        self.procesando = False
        self.hilo_proceso = None
        self.ultimo_excel_generado = None
        self._info_actualizacion: Optional[InfoActualizacion] = None

        self._configurar_estilos()
        self._construir_ui()
        self._cargar_datos_precios()
        if Config.verificar_actualizaciones_inicio:
            self.root.after(900, self._iniciar_check_actualizacion_silencioso)

    def _configurar_estilos(self):
        self.style = ttk.Style()
        try:
            self.style.theme_use("clam")
        except Exception:
            pass

        # Paleta de colores sobria y moderna
        self.color_primario = "#1B4F72"
        self.color_secundario = "#2874A6"
        self.color_acento = "#27AE60"
        self.color_alerta = "#C0392B"
        self.color_fondo = "#F8F9F9"

        self.root.configure(bg=self.color_fondo)

        self.style.configure(".", background=self.color_fondo, font=("Segoe UI", 9))
        self.style.configure("TNotebook", background=self.color_fondo)
        self.style.configure("TNotebook.Tab", padding=[14, 6], font=("Segoe UI", 9, "bold"))
        self.style.map("TNotebook.Tab",
                       background=[("selected", "#FFFFFF"), ("!selected", "#EAEDED")],
                       foreground=[("selected", self.color_primario), ("!selected", "#566573")])

        self.style.configure("Primary.TButton", font=("Segoe UI", 10, "bold"),
                             foreground="#FFFFFF", background=self.color_primario, padding=[12, 6])
        self.style.map("Primary.TButton",
                       background=[("active", self.color_secundario), ("disabled", "#BDC3C7")])

        self.style.configure("Action.TButton", font=("Segoe UI", 9), padding=[8, 4])
        self.style.configure("Header.TLabel", font=("Segoe UI", 13, "bold"), foreground=self.color_primario)
        self.style.configure("SubHeader.TLabel", font=("Segoe UI", 10, "bold"), foreground="#2C3E50")

        self.style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"),
                             foreground="#1A252F", background="#EAECEE", relief="flat")
        self.style.configure("Treeview", font=("Segoe UI", 9), rowheight=24)

    def _construir_ui(self):
        # Contenedor principal: Menú lateral oscuro + Área derecha (header + vista + status)
        shell = tk.Frame(self.root, bg=self.color_fondo)
        shell.pack(fill="both", expand=True)

        secciones = [
            ("Operación", [
                ("procesar", "📥", "Procesar Comprobantes"),
                ("historial", "📅", "Historial y Calendario"),
            ]),
            ("Inventario & Stock", [
                ("inventario", "📦", "Stock e Inventario"),
                ("planificacion", "📈", "Pedidos y Presupuesto"),
            ]),
            ("Precios & Proveedores", [
                ("precios", "📊", "Histórico de Precios"),
                ("alertas", "🚨", "Alertas de Aumento"),
                ("proveedor", "🏢", "Ficha Proveedores"),
                ("entrenamiento", "🎯", "Entrenamiento"),
            ]),
            ("Sistema", [
                ("reglas", "⚙️", "Reglas y Excepciones"),
                ("config_fudo", "🔌", "Conexión Fudo API"),
                ("herramientas", "🧠", "Aprender / Evaluar"),
            ]),
        ]

        self._titulos_vistas = {
            key: f"{ico}  {txt}"
            for _sec, items in secciones
            for key, ico, txt in items
        }

        self.sidebar = SidebarMenuFrame(
            shell,
            secciones,
            on_select=self._cambiar_vista,
            app_title="FudoExtractor",
            version_str=APP_VERSION,
        )
        self.sidebar.pack(side="left", fill="y")

        area_der = tk.Frame(shell, bg=self.color_fondo)
        area_der.pack(side="right", fill="both", expand=True)

        # 1. Header contextual superior
        header_frame = tk.Frame(area_der, bg=self.color_primario, height=54)
        header_frame.pack(fill="x", side="top")
        header_frame.pack_propagate(False)

        self.lbl_seccion_activa = tk.Label(
            header_frame,
            text="📥  Procesar Comprobantes",
            font=("Segoe UI", 13, "bold"),
            fg="#FFFFFF",
            bg=self.color_primario,
        )
        self.lbl_seccion_activa.pack(side="left", padx=16, pady=10)

        self.btn_actualizar = tk.Button(
            header_frame,
            text="🔄 Buscar actualizaciones",
            font=("Segoe UI", 8, "bold"),
            fg="#FFFFFF",
            bg="#2874A6",
            activebackground="#1F618D",
            activeforeground="#FFFFFF",
            relief="flat",
            cursor="hand2",
            padx=10,
            pady=4,
            command=self._abrir_dialogo_actualizacion,
        )
        self.btn_actualizar.pack(side="right", padx=(6, 14), pady=12)

        self.btn_fudo_estado = tk.Button(
            header_frame,
            text="Fudo: ...",
            font=("Segoe UI", 8, "bold"),
            fg="#FFFFFF",
            bg="#566573",
            activebackground="#2C3E50",
            activeforeground="#FFFFFF",
            relief="flat",
            cursor="hand2",
            padx=10,
            pady=4,
            command=lambda: self.sidebar.seleccionar("config_fudo", notificar=True),
        )
        self.btn_fudo_estado.pack(side="right", padx=6, pady=12)

        ia_status = f"IA: {self.motor_ia.cfg.gemini_model}" if self.motor_ia.disponible else "IA: Sin Clave"
        lbl_ia = tk.Label(
            header_frame,
            text=ia_status,
            font=("Segoe UI", 8),
            fg="#D4E6F1",
            bg=self.color_primario,
        )
        lbl_ia.pack(side="right", padx=8, pady=14)

        # 2. Barra de estado inferior
        self.status_bar = tk.Frame(area_der, bg="#EAEDED", height=24)
        self.status_bar.pack(fill="x", side="bottom")

        self.lbl_status = tk.Label(self.status_bar, text="Listo.", font=("Segoe UI", 8),
                                   bg="#EAEDED", fg="#566573")
        self.lbl_status.pack(side="left", padx=8)

        self.lbl_db_info = tk.Label(self.status_bar, text=f"BD: {self.db_path.name}", font=("Segoe UI", 8),
                                    bg="#EAEDED", fg="#7F8C8D")
        self.lbl_db_info.pack(side="right", padx=8)

        # 3. Área de contenido (vistas intercambiables conservando su estado)
        self.content_frame = ttk.Frame(area_der)
        self.content_frame.pack(fill="both", expand=True, padx=10, pady=8)

        self.tab_procesar = ttk.Frame(self.content_frame)
        self.tab_historial = TabHistorialCalendario(
            self.content_frame,
            memoria=self.memoria,
            catalogo=self.catalogo,
            base_dir=self.base_dir,
            fudo_api=self.fudo_api,
            on_historial_cambiado=self._on_datos_actualizados,
        )
        self.tab_inventario = TabInventarioFudo(
            self.content_frame,
            memoria=self.memoria,
            fudo_api=self.fudo_api,
            base_dir=self.base_dir,
            on_badges_cambiados=self._actualizar_badges_sidebar,
            on_abrir_config_fudo=lambda: self.sidebar.seleccionar("config_fudo", notificar=True),
            on_proveedores_sincronizados=self._on_proveedores_fudo_sincronizados,
        )
        self.tab_planificacion = TabPlanificacionPedidos(
            self.content_frame,
            memoria=self.memoria,
            on_badges_cambiados=self._actualizar_badges_sidebar,
        )
        self.tab_reglas = TabReglasExcepciones(
            self.content_frame,
            memoria=self.memoria,
            catalogo=self.catalogo,
        )
        self.tab_config_fudo = TabConfigFudo(
            self.content_frame,
            base_dir=self.base_dir,
            fudo_api=self.fudo_api,
            on_config_cambiada=self._actualizar_pill_fudo,
            on_sincronizar_ahora=self._ir_y_sincronizar_fudo,
        )
        self.tab_entrenamiento = ttk.Frame(self.content_frame)
        self.tab_precios = ttk.Frame(self.content_frame)
        self.tab_alertas = ttk.Frame(self.content_frame)
        self.tab_proveedor = ttk.Frame(self.content_frame)
        self.tab_herramientas = ttk.Frame(self.content_frame)

        self._vistas: Dict[str, tk.Widget] = {
            "procesar": self.tab_procesar,
            "historial": self.tab_historial,
            "inventario": self.tab_inventario,
            "planificacion": self.tab_planificacion,
            "reglas": self.tab_reglas,
            "config_fudo": self.tab_config_fudo,
            "entrenamiento": self.tab_entrenamiento,
            "precios": self.tab_precios,
            "alertas": self.tab_alertas,
            "proveedor": self.tab_proveedor,
            "herramientas": self.tab_herramientas,
        }

        # Construir cada vista interna
        self._construir_tab_procesar()
        self._construir_tab_entrenamiento()
        self._construir_tab_precios()
        self._construir_tab_alertas()
        self._construir_tab_proveedor()
        self._construir_tab_herramientas()

        self._actualizar_pill_fudo()
        self._actualizar_badges_sidebar()
        self.sidebar.seleccionar("procesar", notificar=True)

    def _cambiar_vista(self, key: str):
        vista = self._vistas.get(key)
        if not vista:
            return
        for w in self._vistas.values():
            w.pack_forget()
        vista.pack(fill="both", expand=True)
        self.lbl_seccion_activa.configure(text=self._titulos_vistas.get(key, key))
        if key == "inventario":
            self.tab_inventario.refrescar_todo()
        elif key == "planificacion":
            self.tab_planificacion.refrescar()
        elif key == "config_fudo":
            self.tab_config_fudo.refrescar_estado()

    def _on_datos_actualizados(self):
        self._cargar_datos_precios()
        if hasattr(self, "tab_inventario"):
            self.tab_inventario.refrescar_todo()
        if hasattr(self, "tab_planificacion"):
            self.tab_planificacion.refrescar()
        self._actualizar_badges_sidebar()

    def _ir_y_sincronizar_fudo(self):
        self.sidebar.seleccionar("inventario", notificar=True)
        self.tab_inventario.sincronizar_desde_fudo_async()

    def _on_proveedores_fudo_sincronizados(self, nombres: List[str]):
        self.catalogo.fusionar_proveedores(nombres)
        if hasattr(self, "combo_lote_prov"):
            actual = self.var_fijar_prov.get()
            opciones = ["(Automático - detectar de cada ticket)"] + sorted(
                set(self.catalogo.proveedores) | set(self.memoria.listar_nombres_proveedores()),
                key=str.lower,
            )
            self.combo_lote_prov["values"] = opciones
            if actual in opciones:
                self.var_fijar_prov.set(actual)
        if hasattr(self, "_cargar_lista_entrenamiento"):
            try:
                self._cargar_lista_entrenamiento()
            except Exception:
                pass
        if hasattr(self, "tab_planificacion"):
            try:
                self.tab_planificacion.refrescar()
            except Exception:
                pass

    def _actualizar_pill_fudo(self):
        if not hasattr(self, "btn_fudo_estado"):
            return
        if self.fudo_api.mock_mode:
            self.btn_fudo_estado.configure(text="🧪 Fudo: Mock", bg="#9A7D0A")
        elif self.fudo_api.tiene_credenciales:
            self.btn_fudo_estado.configure(text="🟢 Fudo: API lista", bg="#1E8449")
        else:
            self.btn_fudo_estado.configure(text="⚠ Fudo: Sin claves", bg="#7F8C8D")

    def _actualizar_badges_sidebar(self):
        if not hasattr(self, "sidebar"):
            return
        try:
            stock_bajo = self.memoria.contar_alertas_stock_bajo()
            self.sidebar.set_badge("inventario", stock_bajo, color="#B9770E")
        except Exception:
            pass
        try:
            umbral = self._leer_umbral_alertas()
            n_alertas = len(self.memoria.consultar_alertas_aumento(umbral_pct=umbral, excluir_escala=True))
            self.sidebar.set_badge("alertas", n_alertas, color="#C0392B")
        except Exception:
            pass
        try:
            if hasattr(self, "tab_planificacion"):
                atrasados = self.tab_planificacion.proveedores_atrasados
                self.sidebar.set_badge("planificacion", atrasados, color="#B9770E")
        except Exception:
            pass

    # =========================================================================
    # PESTAÑA 1: PROCESAMIENTO DE COMPROBANTES
    # =========================================================================
    def _construir_tab_procesar(self):
        frame = self.tab_procesar

        # Opciones superiores
        opts_frame = ttk.LabelFrame(frame, text=" Configuración del Lote ", padding=10)
        opts_frame.pack(fill="x", padx=10, pady=8)

        # Carpeta Entrada
        lbl_in = ttk.Label(opts_frame, text="Carpeta de Tickets:")
        lbl_in.grid(row=0, column=0, sticky="w", pady=4)
        self.var_dir_in = tk.StringVar(value=str(self.base_dir / "input_tickets"))
        ent_in = ttk.Entry(opts_frame, textvariable=self.var_dir_in, width=54)
        ent_in.grid(row=0, column=1, padx=6, pady=4, sticky="ew")
        btn_browse_in = ttk.Button(opts_frame, text="Examinar...", style="Action.TButton",
                                   command=self._examinar_dir_in)
        btn_browse_in.grid(row=0, column=2, padx=4, pady=4)

        # Carpeta Salida
        lbl_out = ttk.Label(opts_frame, text="Carpeta Destino Excel:")
        lbl_out.grid(row=1, column=0, sticky="w", pady=4)
        self.var_dir_out = tk.StringVar(value=str(self.base_dir / "output_fudo"))
        ent_out = ttk.Entry(opts_frame, textvariable=self.var_dir_out, width=54)
        ent_out.grid(row=1, column=1, padx=6, pady=4, sticky="ew")
        btn_browse_out = ttk.Button(opts_frame, text="Examinar...", style="Action.TButton",
                                    command=self._examinar_dir_out)
        btn_browse_out.grid(row=1, column=2, padx=4, pady=4)

        # Fijar Proveedor del Lote
        lbl_prov = ttk.Label(opts_frame, text="Proveedor del Lote:")
        lbl_prov.grid(row=2, column=0, sticky="w", pady=4)
        self.var_fijar_prov = tk.StringVar(value="")
        lista_provs = ["(Automático - detectar de cada ticket)"] + sorted(self.catalogo.proveedores)
        self.combo_lote_prov = ComboboxBuscable(
            opts_frame,
            textvariable=self.var_fijar_prov,
            values=lista_provs,
            permitir_nuevo=True,
            width=51,
        )
        self.combo_lote_prov.current(0)
        self.combo_lote_prov.grid(row=2, column=1, padx=6, pady=4, sticky="ew")

        # Opciones de archivo
        arch_opts_frame = ttk.Frame(opts_frame)
        arch_opts_frame.grid(row=3, column=1, sticky="w", pady=4)

        self.var_archivar = tk.BooleanVar(value=True)
        chk_arch = ttk.Checkbutton(arch_opts_frame, text="Archivar comprobantes en 'procesados/'",
                                   variable=self.var_archivar)
        chk_arch.pack(side="left", padx=(0, 16))

        self.var_renombrar = tk.BooleanVar(value=True)
        chk_renom = ttk.Checkbutton(arch_opts_frame, text="Renombrar archivos a 'fecha_proveedor'",
                                    variable=self.var_renombrar)
        chk_renom.pack(side="left")

        self.var_preguntar_dudas = tk.BooleanVar(value=True)
        chk_popup = ttk.Checkbutton(
            opts_frame,
            text="Preguntar al instante cuando haya dudas (pop-up interactivo con memoria)",
            variable=self.var_preguntar_dudas,
        )
        chk_popup.grid(row=4, column=1, sticky="w", pady=(2, 4))

        btn_francos = ttk.Button(
            opts_frame,
            text="📅 Marcar francos recientes...",
            style="Action.TButton",
            command=self._abrir_francos_rapidos,
        )
        btn_francos.grid(row=4, column=2, padx=4, pady=(2, 4), sticky="ew")

        opts_frame.columnconfigure(1, weight=1)

        # Botonera de Acción
        actions_frame = tk.Frame(frame, bg=self.color_fondo)
        actions_frame.pack(fill="x", padx=10, pady=4)

        self.btn_iniciar = ttk.Button(actions_frame, text="▶  Iniciar Procesamiento de Comprobantes",
                                      style="Primary.TButton", command=self._iniciar_procesamiento)
        self.btn_iniciar.pack(side="left", padx=4)

        self.btn_abrir_out = ttk.Button(actions_frame, text="📁 Abrir Carpeta de Salida", style="Action.TButton",
                                        command=self._abrir_carpeta_salida)
        self.btn_abrir_out.pack(side="left", padx=6)

        self.btn_abrir_excel = ttk.Button(actions_frame, text="📄 Abrir Último Excel Generado", style="Action.TButton",
                                          command=self._abrir_ultimo_excel, state="disabled")
        self.btn_abrir_excel.pack(side="left", padx=4)

        # Barra de progreso
        self.progress = ttk.Progressbar(frame, mode="indeterminate")
        self.progress.pack(fill="x", padx=10, pady=6)

        # Consola de logs en vivo
        log_frame = ttk.LabelFrame(frame, text=" Registro de Extracción en Vivo ", padding=6)
        log_frame.pack(fill="both", expand=True, padx=10, pady=6)

        self.txt_log = ScrolledText(log_frame, wrap="word", height=14, font=("Consolas", 9),
                                    bg="#1E1E1E", fg="#F8F9F9", insertbackground="#FFFFFF")
        self.txt_log.pack(fill="both", expand=True)

        self.txt_log.tag_config("ok", foreground="#2ECC71")
        self.txt_log.tag_config("revisar", foreground="#F39C12")
        self.txt_log.tag_config("error", foreground="#E74C3C")
        self.txt_log.tag_config("info", foreground="#3498DB")
        self.txt_log.tag_config("dim", foreground="#95A5A6")
        self._log("FudoExtractor listo para procesar comprobantes.\n", "info")

    def _abrir_francos_rapidos(self):
        dlg = DialogoFrancosRapidos(
            self.root,
            self.memoria,
            on_guardado=lambda: self.tab_historial.refrescar() if hasattr(self, "tab_historial") else None,
        )
        self.root.wait_window(dlg)

    def _examinar_dir_in(self):
        d = filedialog.askdirectory(initialdir=self.var_dir_in.get(), title="Seleccionar Carpeta de Tickets")
        if d:
            self.var_dir_in.set(d)

    def _examinar_dir_out(self):
        d = filedialog.askdirectory(initialdir=self.var_dir_out.get(), title="Seleccionar Carpeta Destino")
        if d:
            self.var_dir_out.set(d)

    def _log(self, texto: str, tag: str = "dim"):
        self.txt_log.insert("end", texto, tag)
        self.txt_log.see("end")

    def _iniciar_procesamiento(self):
        if self.procesando:
            return
        dir_in = Path(self.var_dir_in.get())
        if not dir_in.exists():
            messagebox.showerror("Error", f"La carpeta de entrada no existe:\n{dir_in}")
            return

        self.procesando = True
        self.btn_iniciar.configure(state="disabled")
        self.progress.start(10)
        self.lbl_status.config(text="Procesando comprobantes...")

        self.hilo_proceso = threading.Thread(target=self._worker_procesar, daemon=True)
        self.hilo_proceso.start()

    def _pedir_revision_desde_hilo(
        self,
        res,
        arch: Path,
        idx: int,
        total: int,
        contexto_lote=None,
    ) -> DecisionRevision:
        evento = threading.Event()
        contenedor: Dict[str, Any] = {}

        def _recargar_reglas_lote():
            if contexto_lote is not None:
                contexto_lote.recargar_reglas(self.memoria)
            if hasattr(self, "tab_reglas"):
                self.tab_reglas.refrescar()

        def _abrir():
            try:
                self.progress.stop()
                self.lbl_status.config(text=f"Esperando confirmación ({idx}/{total}): {arch.name}")
                contenedor["decision"] = mostrar_dialogo_revision(
                    self.root,
                    res=res,
                    ruta_archivo=arch,
                    indice=idx,
                    total_lote=total,
                    catalogo=self.catalogo,
                    memoria=self.memoria,
                    on_regla_creada=_recargar_reglas_lote,
                )
            except Exception as exc:  # noqa: BLE001
                self._log(f"    [!] Error al abrir diálogo de revisión: {exc}\n", "error")
                contenedor["decision"] = DecisionRevision(accion="omitir")
            finally:
                self.progress.start(10)
                self.lbl_status.config(text="Procesando comprobantes...")
                evento.set()

        self.root.after(0, _abrir)
        evento.wait()
        return contenedor.get("decision", DecisionRevision(accion="omitir"))

    def _worker_procesar(self):
        dir_in = Path(self.var_dir_in.get())
        dir_out = Path(self.var_dir_out.get())
        dir_out.mkdir(parents=True, exist_ok=True)
        archivar = self.var_archivar.get()
        renombrar = self.var_renombrar.get()
        preguntar_dudas = self.var_preguntar_dudas.get()
        prov_seleccionado = self.var_fijar_prov.get().strip()
        proveedor_fijado = None
        if prov_seleccionado and not prov_seleccionado.startswith("(Automático"):
            proveedor_fijado = prov_seleccionado

        from .config import EXTENSIONES_VALIDAS
        archivos = sorted([p for p in dir_in.iterdir() if p.is_file() and p.suffix.lower() in EXTENSIONES_VALIDAS])

        self.root.after(0, self._log, f"\n[{datetime.now().strftime('%H:%M:%S')}] Iniciando lote en: {dir_in}\n", "info")
        if proveedor_fijado:
            self.root.after(0, self._log, f"[*] Proveedor fijado para este lote: '{proveedor_fijado}'\n", "ok")
        self.root.after(0, self._log, f"[*] Comprobantes detectados: {len(archivos)}\n", "info")

        if not archivos:
            self.root.after(0, self._log, "[i] No hay comprobantes válidos para procesar en la carpeta.\n", "dim")
            self.root.after(0, self._finalizar_proceso, None)
            return

        router = RouterTickets(catalogo=self.catalogo, memoria=self.memoria, motor_ia=self.motor_ia)
        contexto_lote = crear_contexto_lote(self.memoria, archivos=archivos, cfg=Config)
        lote_id = f"gui_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        self.memoria.iniciar_lote(
            lote_id,
            origen="gui",
            dir_in=str(dir_in),
            dir_out=str(dir_out),
            archivos_total=len(archivos),
        )

        filas_gastos = []
        filas_revisar = []
        filas_impuestos = []
        procesados_ok = 0

        for idx, arch in enumerate(archivos, start=1):
            msg_inicio = f"[{idx}/{len(archivos)}] Analizando {arch.name}..."
            self.root.after(0, self._log, msg_inicio, "dim")

            res = router.procesar(
                arch,
                lote_id=lote_id,
                proveedor_fijado=proveedor_fijado,
                deferir_si_revisar=preguntar_dudas,
                contexto_lote=contexto_lote,
            )

            corregido_manual = False
            if res.estado == "REVISAR" and preguntar_dudas:
                decision = self._pedir_revision_desde_hilo(
                    res, arch, idx, len(archivos), contexto_lote=contexto_lote
                )
                if decision.accion == "confirmar":
                    res = router.aplicar_correccion_y_persistir(
                        res,
                        decision.correcciones,
                        lote_id=lote_id,
                        recordar_en_memoria=decision.recordar_en_memoria,
                        contexto_lote=contexto_lote,
                    )
                    corregido_manual = True
                elif decision.accion == "omitir_todo":
                    preguntar_dudas = False
                    router.persistir_borrador(res, lote_id=lote_id, contexto_lote=contexto_lote)
                    self.root.after(0, self._log, " [Omitir resto activado] ", "info")
                elif decision.accion == "descartar":
                    res.estado = "DESCARTADO"
                else:
                    router.persistir_borrador(res, lote_id=lote_id, contexto_lote=contexto_lote)

            if res.estado == "DUPLICADO":
                tag = "dim"
                detalle = f" -> [DUPLICADO] {res.motivos[0] if res.motivos else ''}\n"
            elif res.estado == "DESCARTADO":
                tag = "dim"
                razon_desc = res.motivos[0] if res.motivos else "Omitido por el usuario/regla"
                detalle = f" -> [DESCARTADO] {razon_desc}\n"
            elif res.estado == "OK":
                tag = "ok"
                prov = res.fila_gastos.get("proveedor", "") if res.fila_gastos else ""
                monto = res.fila_gastos.get("monto", 0.0) if res.fila_gastos else 0.0
                if corregido_manual:
                    detalle = f" -> [CORREGIDO -> OK] {prov} | ${monto:,.2f} (guardado en memoria)\n"
                else:
                    detalle = f" -> [OK] {prov} | ${monto:,.2f}\n"
                filas_gastos.append(res.fila_gastos)
                if res.fila_impuestos:
                    filas_impuestos.append(res.fila_impuestos)
                procesados_ok += 1
            elif res.estado == "REVISAR":
                tag = "revisar"
                prov = res.fila_gastos.get("proveedor", "") if res.fila_gastos else ""
                monto = res.fila_gastos.get("monto", 0.0) if res.fila_gastos else 0.0
                alertas = "; ".join(res.motivos[:2]) if res.motivos else ""
                detalle = f" -> [REVISAR] {prov} | ${monto:,.2f} ({alertas})\n"
                if res.fila_gastos:
                    filas_gastos.append(res.fila_gastos)
                if res.fila_impuestos:
                    filas_impuestos.append(res.fila_impuestos)
                if res.fila_revisar:
                    filas_revisar.append(res.fila_revisar)
                procesados_ok += 1
            else:
                tag = "error"
                detalle = f" -> [{res.estado}] {'; '.join(res.motivos)}\n"

            self.root.after(0, self._log, detalle, tag)
            if res.notas_automatizacion:
                for nota in res.notas_automatizacion:
                    self.root.after(0, self._log, f"      ↳ Auto: {nota}\n", "info")

            # Archivar si corresponde
            if archivar and res.estado in ("OK", "REVISAR", "DUPLICADO"):
                dir_proc = self.base_dir / "procesados"
                dir_proc.mkdir(exist_ok=True)
                try:
                    import shutil
                    if renombrar and (res.fila_gastos or proveedor_fijado):
                        fecha_val = res.fila_gastos.get("fecha") if res.fila_gastos else datetime.now().strftime("%Y-%m-%d")
                        prov_val = (res.fila_gastos.get("proveedor") if res.fila_gastos else None) or proveedor_fijado
                        num_comp = res.fila_gastos.get("numero_comprobante") if res.fila_gastos else None
                        nuevo_nombre = generar_nombre_estandarizado(fecha_val, prov_val, arch.suffix, num_comp)
                        dest_arch = dir_proc / nuevo_nombre
                    else:
                        dest_arch = dir_proc / arch.name

                    if dest_arch.exists():
                        dest_arch = dir_proc / f"{dest_arch.stem}_{datetime.now().strftime('%H%M%S')}{dest_arch.suffix}"
                    shutil.move(str(arch), str(dest_arch))
                    if res.hash_sha256:
                        self.memoria.actualizar_archivo_comprobante(res.hash_sha256, dest_arch.name)
                except Exception as e:
                    self.root.after(0, self._log, f"    [!] Error al archivar {arch.name}: {e}\n", "dim")

            self.memoria.actualizar_progreso_lote(lote_id, archivos_procesados=idx)

        # Generar Excel final
        ruta_excel_salida = None
        if filas_gastos or filas_revisar:
            nom_excel = f"Gastos_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
            ruta_excel_salida = dir_out / nom_excel
            gestor = GestorExcel(template_path=self.base_dir / "Plantilla-Gastos.xlsx", catalogo=self.catalogo)
            wb = gestor.crear_workbook(ruta_excel_salida)
            gestor.escribir_lote(wb, filas_gastos, filas_revisar, filas_impuestos=filas_impuestos)
            wb.save(ruta_excel_salida)
            wb.close()

            msg_fin = f"\n[OK] Excel generado con éxito:\n     {ruta_excel_salida}\n"
            self.root.after(0, self._log, msg_fin, "ok")

        self.memoria.finalizar_lote(
            lote_id,
            ruta_excel=str(ruta_excel_salida) if ruta_excel_salida else None,
        )

        res_corr, huecos_rec = resumen_correlatividad_lote(self.memoria, contexto_lote)
        if res_corr:
            msg_corr = (
                f"[*] Correlatividad ({res_corr.desde.strftime('%d-%m')} al {res_corr.hasta.strftime('%d-%m')}): "
                f"{len(res_corr.dias_cubiertos)} cubiertos | "
                f"{len(res_corr.dias_excepcion)} francos | "
                f"{len(res_corr.huecos)} huecos ({res_corr.cobertura_pct:.0f}%)\n"
            )
            self.root.after(0, self._log, msg_corr, "info")
            if res_corr.huecos:
                huecos_txt = ", ".join(h.strftime("%d-%m-%Y") for h in res_corr.huecos)
                self.root.after(0, self._log, f"    Huecos globales sin cubrir: {huecos_txt}\n", "revisar")
        for p_nom, h_dias in huecos_rec:
            h_txt = ", ".join(d.strftime("%d-%m-%Y") for d in h_dias)
            self.root.after(0, self._log, f"    [!] Proveedor diario '{p_nom}' sin ticket en: {h_txt}\n", "revisar")

        self.root.after(0, self._finalizar_proceso, ruta_excel_salida)

    def _finalizar_proceso(self, ruta_excel: Optional[Path]):
        self.procesando = False
        self.progress.stop()
        self.btn_iniciar.configure(state="normal")
        self.lbl_status.config(text="Proceso finalizado.")

        # Refrescar desplegables de proveedores aprendidos durante el lote
        provs_lote = ["(Automático - detectar de cada ticket)"] + sorted(
            set(self.catalogo.proveedores) | set(self.memoria.listar_nombres_proveedores()),
            key=str.lower,
        )
        if hasattr(self, "combo_lote_prov"):
            self.combo_lote_prov["values"] = provs_lote
        if hasattr(self, "_cargar_proveedores_entrenamiento"):
            self._cargar_proveedores_entrenamiento()
        if hasattr(self, "tab_historial"):
            self.tab_historial.refrescar()
        if hasattr(self, "tab_reglas"):
            self.tab_reglas.refrescar()
        if hasattr(self, "combo_ficha_prov"):
            self.combo_ficha_prov["values"] = self.memoria.listar_proveedores_con_articulos()

        if ruta_excel and ruta_excel.exists():
            self.ultimo_excel_generado = ruta_excel
            self.btn_abrir_excel.configure(state="normal")
            # Refrescar catálogo de precios y alertas
            self._cargar_datos_precios()
            if hasattr(self, "_cargar_alertas"):
                self._cargar_alertas()
            messagebox.showinfo("Proceso Finalizado",
                                f"Lote completado con éxito.\nExcel generado en:\n{ruta_excel.name}")

    def _verificar_lote_incompleto(self):
        lote = self.memoria.obtener_ultimo_lote_incompleto()
        if not lote:
            return
        lote_id = str(lote["lote_id"])
        guardados = int(lote.get("comprobantes_guardados") or 0)
        if guardados <= 0:
            self.memoria.descartar_lote_incompleto(lote_id)
            return

        proc = int(lote.get("archivos_procesados") or 0)
        total = int(lote.get("archivos_total") or 0)
        resp = messagebox.askyesnocancel(
            "Trabajo sin guardar del último lote",
            f"Se detectó un lote anterior que no llegó a completarse:\n\n"
            f"  • Lote: {lote_id}\n"
            f"  • Progreso: {proc} de {total} archivo(s)\n"
            f"  • Comprobantes guardados en memoria.db: {guardados}\n\n"
            f"¿Querés generar ahora el Excel con los comprobantes recuperados?\n\n"
            f"  • Sí: Exportar Excel recuperado\n"
            f"  • No: Descartar aviso (los tickets siguen en Historial)\n"
            f"  • Cancelar: Recordar la próxima vez",
            parent=self.root,
        )
        if resp is None:
            return
        if resp is False:
            self.memoria.descartar_lote_incompleto(lote_id)
            return

        comps = self.memoria.listar_comprobantes_lote(lote_id)
        if not comps:
            self.memoria.descartar_lote_incompleto(lote_id)
            return

        filas_gastos = TabHistorialCalendario._comprobantes_a_filas_excel(list(reversed(comps)))
        dir_out_raw = str(lote.get("dir_out") or "").strip()
        dir_out = Path(dir_out_raw) if dir_out_raw else (self.base_dir / "output_fudo")
        dir_out.mkdir(parents=True, exist_ok=True)
        destino = dir_out / f"Gastos_Recuperado_{lote_id}_{datetime.now().strftime('%H%M%S')}.xlsx"

        gestor = GestorExcel(template_path=self.base_dir / "Plantilla-Gastos.xlsx", catalogo=self.catalogo)
        wb = gestor.crear_workbook(destino)
        gestor.escribir_lote(wb, filas_gastos, [])
        wb.save(destino)
        wb.close()

        self.memoria.finalizar_lote(lote_id, ruta_excel=str(destino), estado="EXCEL_RECUPERADO")
        self.ultimo_excel_generado = destino
        if hasattr(self, "btn_abrir_excel"):
            self.btn_abrir_excel.configure(state="normal")
        if hasattr(self, "tab_historial"):
            self.tab_historial.refrescar()

        if messagebox.askyesno(
            "Lote recuperado",
            f"Se exportaron {len(filas_gastos)} comprobante(s) recuperado(s) a:\n{destino.name}\n\n"
            f"¿Deseás abrir el archivo ahora?",
            parent=self.root,
        ):
            os.startfile(destino)

    def _abrir_carpeta_salida(self):
        d = Path(self.var_dir_out.get())
        if d.exists():
            os.startfile(d)
        else:
            messagebox.showwarning("Aviso", "La carpeta de salida aún no existe.")

    def _abrir_ultimo_excel(self):
        if self.ultimo_excel_generado and self.ultimo_excel_generado.exists():
            os.startfile(self.ultimo_excel_generado)

    # =========================================================================
    # PESTAÑA: ENTRENAMIENTO DE PROVEEDORES
    # =========================================================================
    def _construir_tab_entrenamiento(self):
        frame = self.tab_entrenamiento

        # 1. Selector y datos contables del Proveedor a Entrenar
        top_frame = ttk.LabelFrame(frame, text=" 🎯 Proveedor Objetivo para Entrenamiento ", padding=10)
        top_frame.pack(fill="x", padx=10, pady=6)

        # Fila 0: Selector de proveedor
        lbl_p = ttk.Label(top_frame, text="Proveedor:", font=("Segoe UI", 9, "bold"))
        lbl_p.grid(row=0, column=0, sticky="w", pady=4)

        lista_provs = sorted(list(set(self.catalogo.proveedores)))
        self.var_entrenar_prov = tk.StringVar()
        self.combo_entrenar_prov = ComboboxBuscable(
            top_frame,
            textvariable=self.var_entrenar_prov,
            values=lista_provs,
            permitir_nuevo=True,
            width=32,
        )
        self.combo_entrenar_prov.grid(row=0, column=1, padx=6, pady=4, sticky="w")
        self.combo_entrenar_prov.bind("<<ComboboxSelected>>", lambda _: self._on_proveedor_entrenamiento_cambiado())

        btn_nuevo_p = ttk.Button(top_frame, text="➕ Cargar / Refrescar", style="Action.TButton",
                                 command=self._cargar_proveedores_entrenamiento)
        btn_nuevo_p.grid(row=0, column=2, padx=4, pady=4, sticky="w")

        lbl_frec = ttk.Label(top_frame, text="Frecuencia:")
        lbl_frec.grid(row=0, column=3, sticky="w", pady=4)
        self.var_entrenar_frec = tk.StringVar(value="ninguna")
        self.combo_entrenar_frec = ttk.Combobox(
            top_frame,
            textvariable=self.var_entrenar_frec,
            values=["ninguna", "diario", "semanal", "quincenal", "mensual"],
            state="readonly",
            width=14,
        )
        self.combo_entrenar_frec.grid(row=0, column=4, padx=6, pady=4, sticky="w")

        # Fila 1: Datos contables automáticos vinculados (CUIT, Categoría, Caja, Medio Pago)
        lbl_cuit = ttk.Label(top_frame, text="CUIT:")
        lbl_cuit.grid(row=1, column=0, sticky="w", pady=4)
        self.var_entrenar_cuit = tk.StringVar()
        self.ent_entrenar_cuit = ttk.Entry(top_frame, textvariable=self.var_entrenar_cuit, width=18)
        self.ent_entrenar_cuit.grid(row=1, column=1, padx=6, pady=4, sticky="w")

        lbl_cat = ttk.Label(top_frame, text="Categoría Fudo:")
        lbl_cat.grid(row=1, column=2, sticky="w", pady=4)
        self.var_entrenar_cat = tk.StringVar()
        self.combo_entrenar_cat = ttk.Combobox(top_frame, textvariable=self.var_entrenar_cat,
                                               values=self.catalogo.categorias, width=24)
        self.combo_entrenar_cat.grid(row=1, column=3, padx=6, pady=4, sticky="w")

        lbl_caja = ttk.Label(top_frame, text="Caja:")
        lbl_caja.grid(row=1, column=4, sticky="w", pady=4)
        self.var_entrenar_caja = tk.StringVar()
        self.combo_entrenar_caja = ttk.Combobox(top_frame, textvariable=self.var_entrenar_caja,
                                                values=self.catalogo.cajas, width=14)
        self.combo_entrenar_caja.grid(row=1, column=5, padx=6, pady=4, sticky="w")

        lbl_mp = ttk.Label(top_frame, text="Medio Pago:")
        lbl_mp.grid(row=1, column=6, sticky="w", pady=4)
        self.var_entrenar_mp = tk.StringVar()
        self.combo_entrenar_mp = ttk.Combobox(top_frame, textvariable=self.var_entrenar_mp,
                                              values=self.catalogo.medios_pago, width=16)
        self.combo_entrenar_mp.grid(row=1, column=7, padx=6, pady=4, sticky="w")

        btn_guardar_datos = ttk.Button(top_frame, text="💾 Guardar Parámetros", style="Primary.TButton",
                                       command=self._guardar_parametros_proveedor_entrenado)
        btn_guardar_datos.grid(row=1, column=8, padx=6, pady=4, sticky="e")

        # 2. Panel Central Dividido: Huellas en Memoria vs Ingesta de Entrenamiento
        paned = ttk.PanedWindow(frame, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=10, pady=6)

        # Panel Izquierdo: Señales y Huella Identificatoria Actual
        frame_izq = ttk.LabelFrame(paned, text=" 🧬 Señales y Huella Aprendida (Memoria Activa) ", padding=8)
        paned.add(frame_izq, weight=3)

        cols_s = ("tipo", "valor", "veces", "ultima")
        self.tree_senales = ttk.Treeview(frame_izq, columns=cols_s, show="headings", selectmode="browse")
        self.tree_senales.heading("tipo", text="Tipo Señal")
        self.tree_senales.heading("valor", text="Patrón / Valor")
        self.tree_senales.heading("veces", text="Frecuencia")
        self.tree_senales.heading("ultima", text="Última Detección")

        self.tree_senales.column("tipo", width=90, anchor="center")
        self.tree_senales.column("valor", width=200, anchor="w")
        self.tree_senales.column("veces", width=70, anchor="center")
        self.tree_senales.column("ultima", width=110, anchor="center")

        scroll_s = ttk.Scrollbar(frame_izq, orient="vertical", command=self.tree_senales.yview)
        self.tree_senales.configure(yscrollcommand=scroll_s.set)
        self.tree_senales.pack(side="left", fill="both", expand=True)
        scroll_s.pack(side="right", fill="y")

        # Botonera inferior señales
        f_btn_sen = ttk.Frame(frame_izq)
        f_btn_sen.pack(fill="x", side="bottom", pady=4)

        btn_del_sen = ttk.Button(f_btn_sen, text="🗑 Eliminar Señal Ruidosa", style="Action.TButton",
                                 command=self._eliminar_senal_seleccionada)
        btn_del_sen.pack(side="left", padx=4)

        btn_add_sen = ttk.Button(f_btn_sen, text="➕ Agregar Señal Manual...", style="Action.TButton",
                                 command=self._agregar_senal_manual_dialog)
        btn_add_sen.pack(side="left", padx=4)

        # Panel Derecho: Entrenar Lote de Comprobantes para este Proveedor
        frame_der = ttk.LabelFrame(paned, text=" ⚡ Ingesta Rápida y Entrenamiento por Lote ", padding=10)
        paned.add(frame_der, weight=4)

        lbl_inst = ttk.Label(frame_der, text="Selecciona una carpeta o archivos del mismo proveedor:\n"
                                             "La IA extraerá todas las señales en común (teléfonos, CBU, encabezados, artículos),\n"
                                             "reforzará la certeza bayesiana y renombrará las imágenes a 'fecha_proveedor'.",
                             justify="left")
        lbl_inst.pack(anchor="w", pady=(0, 6))

        # Carpeta o archivos
        f_origen = ttk.Frame(frame_der)
        f_origen.pack(fill="x", pady=4)

        lbl_org = ttk.Label(f_origen, text="Carpeta de Muestras:")
        lbl_org.pack(anchor="w")

        self.var_dir_entrenamiento = tk.StringVar(value=str(self.base_dir / "input_tickets"))
        ent_org = ttk.Entry(f_origen, textvariable=self.var_dir_entrenamiento, width=38)
        ent_org.pack(side="left", fill="x", expand=True, padx=(0, 6), pady=2)

        btn_browse_ent = ttk.Button(f_origen, text="Examinar...", style="Action.TButton",
                                    command=self._examinar_dir_entrenamiento)
        btn_browse_ent.pack(side="left", pady=2)

        # Opciones de procesamiento durante el entrenamiento
        f_opt_ent = ttk.Frame(frame_der)
        f_opt_ent.pack(fill="x", pady=4)

        self.var_ent_renombrar = tk.BooleanVar(value=True)
        chk_ent_ren = ttk.Checkbutton(f_opt_ent, text="Renombrar a 'fecha_proveedor' al archivar",
                                      variable=self.var_ent_renombrar)
        chk_ent_ren.pack(side="left", padx=(0, 10))

        self.var_ent_precios = tk.BooleanVar(value=True)
        chk_ent_prec = ttk.Checkbutton(f_opt_ent, text="Indexar artículos e histórico de precios",
                                       variable=self.var_ent_precios)
        chk_ent_prec.pack(side="left")

        # Botón de Ejecutar Entrenamiento
        self.btn_entrenar_lote = ttk.Button(frame_der, text="🚀  Iniciar Entrenamiento Intensivo del Proveedor",
                                            style="Primary.TButton", command=self._iniciar_entrenamiento_intensivo)
        self.btn_entrenar_lote.pack(anchor="w", pady=8)

        # Consola de progreso del entrenamiento
        self.txt_log_entrenamiento = ScrolledText(frame_der, wrap="word", height=10, font=("Consolas", 8),
                                                  bg="#1E1E1E", fg="#F8F9F9", insertbackground="#FFFFFF")
        self.txt_log_entrenamiento.pack(fill="both", expand=True, pady=4)
        self.txt_log_entrenamiento.tag_config("ok", foreground="#2ECC71")
        self.txt_log_entrenamiento.tag_config("info", foreground="#3498DB")
        self.txt_log_entrenamiento.tag_config("dim", foreground="#95A5A6")
        self.txt_log_entrenamiento.tag_config("warn", foreground="#F39C12")
        self.txt_log_entrenamiento.tag_config("err", foreground="#E74C3C")

        # Cargar lista de proveedores
        self._cargar_proveedores_entrenamiento()

    def _cargar_proveedores_entrenamiento(self):
        provs_db = self.memoria.listar_proveedores_memoria()
        nombres = set(self.catalogo.proveedores)
        for p in provs_db:
            if p.get("proveedor_fudo"):
                nombres.add(p["proveedor_fudo"])
            if p.get("razon_social"):
                nombres.add(p["razon_social"])

        lista = sorted(list(nombres))
        self.combo_entrenar_prov["values"] = lista
        if lista and not self.var_entrenar_prov.get():
            self.combo_entrenar_prov.set(lista[0])
            self._on_proveedor_entrenamiento_cambiado()

    def _on_proveedor_entrenamiento_cambiado(self):
        prov_nom = self.var_entrenar_prov.get().strip()
        if not prov_nom:
            return

        # Buscar datos en memoria SQLite
        prov_data = self.memoria.buscar_por_nombre(prov_nom)
        if prov_data:
            self.var_entrenar_cuit.set(prov_data.get("cuit") or "")
            self.var_entrenar_cat.set(prov_data.get("categoria_habitual") or "")
            self.var_entrenar_caja.set(prov_data.get("caja_habitual") or "Principal")
            self.var_entrenar_mp.set(prov_data.get("medio_pago_habitual") or "")
            self.var_entrenar_frec.set(prov_data.get("frecuencia_esperada") or "ninguna")
            pid = prov_data["id"]
        else:
            self.var_entrenar_cuit.set("")
            self.var_entrenar_cat.set("Compras y proveedores")
            self.var_entrenar_caja.set("Principal")
            self.var_entrenar_mp.set("Transferencia")
            self.var_entrenar_frec.set("ninguna")
            pid = None

        self._cargar_senales_proveedor(pid)

    def _cargar_senales_proveedor(self, pid: Optional[int]):
        for it in self.tree_senales.get_children():
            self.tree_senales.delete(it)

        if not pid:
            return

        senales = self.memoria.consultar_senales_proveedor(pid)
        for s in senales:
            self.tree_senales.insert("", "end", values=(s["tipo"], s["valor"], s["veces"], s["ultima"] or "-"))

    def _guardar_parametros_proveedor_entrenado(self):
        prov = self.var_entrenar_prov.get().strip()
        if not prov:
            messagebox.showwarning("Atención", "Debes ingresar o seleccionar un nombre de proveedor.")
            return

        cuit_val = self.var_entrenar_cuit.get().strip() or None
        cat_val = self.var_entrenar_cat.get().strip() or None
        caja_val = self.var_entrenar_caja.get().strip() or None
        mp_val = self.var_entrenar_mp.get().strip() or None
        frec_val = self.var_entrenar_frec.get().strip() or "ninguna"

        pid = self.memoria.guardar_proveedor(
            cuit=cuit_val,
            razon_social=prov,
            proveedor_fudo=prov,
            categoria=cat_val,
            caja=caja_val,
            medio_pago=mp_val,
            confirmado=True,
            frecuencia_esperada=frec_val,
        )
        messagebox.showinfo("Guardado", f"Parámetros contables de '{prov}' actualizados en memoria (ID #{pid}).")
        self._cargar_proveedores_entrenamiento()
        self._cargar_senales_proveedor(pid)
        if hasattr(self, "tab_historial"):
            self.tab_historial.refrescar()

    def _eliminar_senal_seleccionada(self):
        sel = self.tree_senales.selection()
        if not sel:
            messagebox.showinfo("Aviso", "Selecciona una señal de la lista para eliminar.")
            return
        vals = self.tree_senales.item(sel[0], "values")
        tipo, valor = vals[0], vals[1]

        prov_nom = self.var_entrenar_prov.get().strip()
        prov_data = self.memoria.buscar_por_nombre(prov_nom)
        if not prov_data:
            return

        if messagebox.askyesno("Confirmar", f"¿Eliminar la señal '{tipo}: {valor}' de '{prov_nom}'?"):
            self.memoria.eliminar_senal(prov_data["id"], tipo, valor)
            self._cargar_senales_proveedor(prov_data["id"])

    def _agregar_senal_manual_dialog(self):
        prov_nom = self.var_entrenar_prov.get().strip()
        prov_data = self.memoria.buscar_por_nombre(prov_nom)
        if not prov_data:
            messagebox.showwarning("Aviso", "Primero guarda los parámetros del proveedor antes de agregar señales.")
            return

        diag = tk.Toplevel(self.root)
        diag.title("Agregar Señal de Huella")
        diag.geometry("380x210")
        diag.resizable(False, False)
        diag.transient(self.root)
        diag.grab_set()

        lbl_t = ttk.Label(diag, text="Tipo de Señal:")
        lbl_t.pack(anchor="w", padx=16, pady=(12, 2))
        combo_t = ttk.Combobox(diag, values=["telefono", "alias_cbu", "direccion", "encabezado", "cuit", "email", "items"],
                               state="readonly")
        combo_t.set("telefono")
        combo_t.pack(fill="x", padx=16, pady=2)

        lbl_v = ttk.Label(diag, text="Valor / Patrón (ej: 1145678901 o alias.mp):")
        lbl_v.pack(anchor="w", padx=16, pady=(8, 2))
        ent_v = ttk.Entry(diag)
        ent_v.pack(fill="x", padx=16, pady=2)

        def _guardar():
            t = combo_t.get().strip()
            v = ent_v.get().strip()
            if not v:
                return
            self.memoria.guardar_senal_manual(prov_data["id"], t, v)
            self._cargar_senales_proveedor(prov_data["id"])
            diag.destroy()

        btn_g = ttk.Button(diag, text="Guardar Señal", style="Primary.TButton", command=_guardar)
        btn_g.pack(pady=14)

    def _examinar_dir_entrenamiento(self):
        d = filedialog.askdirectory(initialdir=self.var_dir_entrenamiento.get(),
                                    title="Carpeta de Muestras del Proveedor")
        if d:
            self.var_dir_entrenamiento.set(d)

    def _log_ent(self, texto: str, tag: str = "dim"):
        self.txt_log_entrenamiento.insert("end", texto, tag)
        self.txt_log_entrenamiento.see("end")

    def _iniciar_entrenamiento_intensivo(self):
        if self.procesando:
            messagebox.showwarning("Ocupado", "Ya hay un proceso de extracción o entrenamiento en curso.")
            return

        prov = self.var_entrenar_prov.get().strip()
        if not prov:
            messagebox.showwarning("Atención", "Selecciona o ingresa el proveedor objetivo a entrenar.")
            return

        dir_m = Path(self.var_dir_entrenamiento.get())
        if not dir_m.exists():
            messagebox.showerror("Error", f"La carpeta de muestras no existe:\n{dir_m}")
            return

        self.procesando = True
        self.btn_entrenar_lote.configure(state="disabled")
        self.lbl_status.config(text=f"Entrenando modelo para '{prov}'...")

        hilo = threading.Thread(target=self._worker_entrenamiento_intensivo, args=(prov, dir_m), daemon=True)
        hilo.start()

    def _worker_entrenamiento_intensivo(self, proveedor: str, dir_muestras: Path):
        from .config import EXTENSIONES_VALIDAS
        archivos = sorted([p for p in dir_muestras.iterdir() if p.is_file() and p.suffix.lower() in EXTENSIONES_VALIDAS])

        self.root.after(0, self._log_ent, f"\n[{datetime.now().strftime('%H:%M:%S')}] Iniciando sesión de entrenamiento para '{proveedor}'\n", "info")
        self.root.after(0, self._log_ent, f"[*] Comprobantes de entrenamiento detectados: {len(archivos)}\n", "info")

        if not archivos:
            self.root.after(0, self._log_ent, "[!] No hay archivos compatibles en la carpeta.\n", "warn")
            self.root.after(0, self._finalizar_entrenamiento)
            return

        # Asegurar proveedor confirmado en memoria
        cuit_val = self.var_entrenar_cuit.get().strip() or None
        cat_val = self.var_entrenar_cat.get().strip() or None
        caja_val = self.var_entrenar_caja.get().strip() or None
        mp_val = self.var_entrenar_mp.get().strip() or None
        pid = self.memoria.guardar_proveedor(
            cuit=cuit_val,
            razon_social=proveedor,
            proveedor_fudo=proveedor,
            categoria=cat_val,
            caja=caja_val,
            medio_pago=mp_val,
            confirmado=True
        )

        router = RouterTickets(catalogo=self.catalogo, memoria=self.memoria, motor_ia=self.motor_ia)
        lote_id = f"train_{datetime.now().strftime('%Y%m%d_%H%M%S')}"

        renombrar = self.var_ent_renombrar.get()
        senales_nuevas = 0

        for idx, arch in enumerate(archivos, start=1):
            msg = f"[{idx}/{len(archivos)}] Analizando '{arch.name}'..."
            self.root.after(0, self._log_ent, msg, "dim")

            res = router.procesar(arch, lote_id=lote_id, proveedor_fijado=proveedor)

            if res.estado in ("OK", "REVISAR"):
                senales_nuevas += 1
                detalle = f" -> [ENTRENADO] {arch.name} procesado y huella consolidada.\n"
                tag = "ok"

                # Archivar con renombrado si está activo
                if renombrar:
                    dir_proc = self.base_dir / "procesados"
                    dir_proc.mkdir(exist_ok=True)
                    try:
                        import shutil
                        fecha_val = res.fila_gastos.get("fecha") if res.fila_gastos else datetime.now().strftime("%Y-%m-%d")
                        num_comp = res.fila_gastos.get("numero_comprobante") if res.fila_gastos else None
                        nuevo_nombre = generar_nombre_estandarizado(fecha_val, proveedor, arch.suffix, num_comp)
                        dest_arch = dir_proc / nuevo_nombre
                        if dest_arch.exists():
                            dest_arch = dir_proc / f"{dest_arch.stem}_{datetime.now().strftime('%H%M%S')}{dest_arch.suffix}"
                        shutil.move(str(arch), str(dest_arch))
                        if res.hash_sha256:
                            self.memoria.actualizar_archivo_comprobante(res.hash_sha256, dest_arch.name)
                        detalle += f"    -> Archivo archivado como: {dest_arch.name}\n"
                    except Exception as e:
                        detalle += f"    [!] Error al mover archivo: {e}\n"
            else:
                detalle = f" -> [{res.estado}] {'; '.join(res.motivos)}\n"
                tag = "warn"

            self.root.after(0, self._log_ent, detalle, tag)

        self.root.after(0, self._log_ent, f"\n[COMPLETADO] Sesión de entrenamiento finalizada. Señales consolidadas.\n", "ok")
        self.root.after(0, self._finalizar_entrenamiento)

    def _finalizar_entrenamiento(self):
        self.procesando = False
        self.btn_entrenar_lote.configure(state="normal")
        self.lbl_status.config(text="Entrenamiento de proveedor completado.")
        # Recargar señales en el árbol
        prov_nom = self.var_entrenar_prov.get().strip()
        prov_data = self.memoria.buscar_por_nombre(prov_nom)
        if prov_data:
            self._cargar_senales_proveedor(prov_data["id"])
        # Refrescar histórico de precios
        self._cargar_datos_precios()

    # =========================================================================
    # PESTAÑA 2: HISTÓRICO DE PRECIOS & COMPARADOR
    # =========================================================================
    def _construir_tab_precios(self):
        frame = self.tab_precios

        # Barra superior de filtros
        top_frame = ttk.LabelFrame(frame, text=" Filtros de Búsqueda y Herramientas ", padding=8)
        top_frame.pack(fill="x", padx=10, pady=6)

        lbl_b = ttk.Label(top_frame, text="Buscar Producto:")
        lbl_b.grid(row=0, column=0, padx=4, sticky="w")
        self.var_buscar_prod = tk.StringVar()
        self.var_buscar_prod.trace_add("write", lambda *_: self._filtrar_precios())
        ent_b = ttk.Entry(top_frame, textvariable=self.var_buscar_prod, width=22)
        ent_b.grid(row=0, column=1, padx=4, sticky="w")

        lbl_pv = ttk.Label(top_frame, text="Proveedor:")
        lbl_pv.grid(row=0, column=2, padx=6, sticky="w")
        self.combo_prov_filtro = ComboboxBuscable(
            top_frame,
            values=["Todos"],
            permitir_nuevo=False,
            valor_vacio_default="Todos",
            width=18,
        )
        self.combo_prov_filtro.set("Todos")
        self.combo_prov_filtro.bind("<<ComboboxSelected>>", lambda _: self._filtrar_precios())
        self.combo_prov_filtro.grid(row=0, column=3, padx=4, sticky="w")

        lbl_per = ttk.Label(top_frame, text="Período:")
        lbl_per.grid(row=0, column=4, padx=6, sticky="w")
        self.combo_periodo_precios = ttk.Combobox(
            top_frame,
            values=["Todo el historial", "Últimos 7 días", "Últimos 30 días", "Últimos 90 días", "Este mes"],
            state="readonly",
            width=16,
        )
        self.combo_periodo_precios.set("Todo el historial")
        self.combo_periodo_precios.bind("<<ComboboxSelected>>", lambda _: self._filtrar_precios())
        self.combo_periodo_precios.grid(row=0, column=5, padx=4, sticky="w")

        btn_refrescar = ttk.Button(top_frame, text="🔄 Refrescar", style="Action.TButton",
                                    command=self._cargar_datos_precios)
        btn_refrescar.grid(row=0, column=6, padx=4)

        btn_exp_excel = ttk.Button(top_frame, text="📥 Exportar", style="Action.TButton",
                                   command=self._exportar_precios_excel)
        btn_exp_excel.grid(row=0, column=7, padx=4)

        btn_aud_escala = ttk.Button(top_frame, text="🔧 Auditar ×100", style="Action.TButton",
                                    command=self._abrir_auditoria_escala)
        btn_aud_escala.grid(row=1, column=1, padx=4, pady=(6, 0), sticky="w")

        btn_unif_prod = ttk.Button(top_frame, text="🔗 Unificar Productos", style="Action.TButton",
                                   command=self._abrir_unificar_productos)
        btn_unif_prod.grid(row=1, column=3, padx=4, pady=(6, 0), sticky="w")

        top_frame.columnconfigure(8, weight=1)

        # Split visual: Tabla Arriba, Detalle Abajo
        paned = ttk.PanedWindow(frame, orient="vertical")
        paned.pack(fill="both", expand=True, padx=10, pady=6)

        # 1. Tabla de Resumen
        frame_resumen = ttk.Frame(paned)
        paned.add(frame_resumen, weight=3)

        cols = ("producto", "mejor_prov", "mejor_precio", "promedio", "ultimo_prov", "ultimo_precio",
                "variacion", "gasto_total", "ultima_fecha", "compras", "anomalias")
        self.tree_resumen = ttk.Treeview(frame_resumen, columns=cols, show="headings", selectmode="browse")

        self.tree_resumen.heading("producto", text="Producto")
        self.tree_resumen.heading("mejor_prov", text="Mejor Proveedor")
        self.tree_resumen.heading("mejor_precio", text="Mejor Precio")
        self.tree_resumen.heading("promedio", text="Promedio")
        self.tree_resumen.heading("ultimo_prov", text="Último Proveedor")
        self.tree_resumen.heading("ultimo_precio", text="Último Precio")
        self.tree_resumen.heading("variacion", text="Variación %")
        self.tree_resumen.heading("gasto_total", text="Gasto Total")
        self.tree_resumen.heading("ultima_fecha", text="Última Compra")
        self.tree_resumen.heading("compras", text="Compras")
        self.tree_resumen.heading("anomalias", text="Escala")

        self.tree_resumen.column("producto", width=185, anchor="w")
        self.tree_resumen.column("mejor_prov", width=130, anchor="w")
        self.tree_resumen.column("mejor_precio", width=90, anchor="e")
        self.tree_resumen.column("promedio", width=90, anchor="e")
        self.tree_resumen.column("ultimo_prov", width=130, anchor="w")
        self.tree_resumen.column("ultimo_precio", width=90, anchor="e")
        self.tree_resumen.column("variacion", width=78, anchor="center")
        self.tree_resumen.column("gasto_total", width=95, anchor="e")
        self.tree_resumen.column("ultima_fecha", width=88, anchor="center")
        self.tree_resumen.column("compras", width=60, anchor="center")
        self.tree_resumen.column("anomalias", width=65, anchor="center")

        scroll_res_y = ttk.Scrollbar(frame_resumen, orient="vertical", command=self.tree_resumen.yview)
        self.tree_resumen.configure(yscrollcommand=scroll_res_y.set)

        self.tree_resumen.pack(side="left", fill="both", expand=True)
        scroll_res_y.pack(side="right", fill="y")

        self.tree_resumen.bind("<<TreeviewSelect>>", self._on_producto_seleccionado)

        # Tags de color para variaciones y anomalías
        self.tree_resumen.tag_configure("subio", foreground="#C0392B", background="#FDEDEC")
        self.tree_resumen.tag_configure("bajo", foreground="#27AE60", background="#EAFAF1")
        self.tree_resumen.tag_configure("anomalia", foreground="#7D6608", background="#FCF3CF")
        self.tree_resumen.tag_configure("igual", foreground="#2C3E50")

        # 2. Panel Inferior de Detalle Cronológico
        frame_detalle = ttk.LabelFrame(paned, text=" Historial Cronológico de Compras del Producto Seleccionado ", padding=6)
        paned.add(frame_detalle, weight=2)

        cols_det = ("id", "fecha", "proveedor", "original", "cantidad", "unidad", "impuestos", "precio_unit", "total", "comprobante")
        self.tree_detalle = ttk.Treeview(frame_detalle, columns=cols_det, show="headings", selectmode="browse")

        self.tree_detalle.heading("id", text="ID")
        self.tree_detalle.heading("fecha", text="Fecha")
        self.tree_detalle.heading("proveedor", text="Proveedor")
        self.tree_detalle.heading("original", text="Descripción Facturada")
        self.tree_detalle.heading("cantidad", text="Cant.")
        self.tree_detalle.heading("unidad", text="Unidad")
        self.tree_detalle.heading("impuestos", text="Impuestos")
        self.tree_detalle.heading("precio_unit", text="P. Unit. (c/Imp.)")
        self.tree_detalle.heading("total", text="Total (c/Imp.)")
        self.tree_detalle.heading("comprobante", text="Comprobante")

        self.tree_detalle.column("id", width=45, anchor="center")
        self.tree_detalle.column("fecha", width=85, anchor="center")
        self.tree_detalle.column("proveedor", width=150, anchor="w")
        self.tree_detalle.column("original", width=200, anchor="w")
        self.tree_detalle.column("cantidad", width=55, anchor="center")
        self.tree_detalle.column("unidad", width=55, anchor="center")
        self.tree_detalle.column("impuestos", width=85, anchor="e")
        self.tree_detalle.column("precio_unit", width=100, anchor="e")
        self.tree_detalle.column("total", width=95, anchor="e")
        self.tree_detalle.column("comprobante", width=115, anchor="w")

        scroll_det_y = ttk.Scrollbar(frame_detalle, orient="vertical", command=self.tree_detalle.yview)
        self.tree_detalle.configure(yscrollcommand=scroll_det_y.set)

        self.tree_detalle.pack(side="left", fill="both", expand=True)
        scroll_det_y.pack(side="right", fill="y")

        # Botonera de acciones directas para articulos cargados
        f_btn_det = ttk.Frame(frame_detalle)
        f_btn_det.pack(fill="x", side="bottom", pady=4)

        btn_edit_art = ttk.Button(f_btn_det, text="✏️ Editar Artículo...", style="Action.TButton",
                                  command=self._editar_articulo_seleccionado_dialog)
        btn_edit_art.pack(side="left", padx=4)

        ttk.Button(f_btn_det, text="×100", width=6, style="Action.TButton",
                   command=lambda: self._escalar_articulo_seleccionado(100.0)).pack(side="left", padx=2)
        ttk.Button(f_btn_det, text="×1000", width=7, style="Action.TButton",
                   command=lambda: self._escalar_articulo_seleccionado(1000.0)).pack(side="left", padx=2)

        btn_del_art = ttk.Button(f_btn_det, text="🗑 Eliminar Compra...", style="Action.TButton",
                                 command=self._eliminar_articulo_seleccionado)
        btn_del_art.pack(side="left", padx=4)

    @staticmethod
    def _rango_periodo_desde_etiqueta(sel: str) -> Tuple[Optional[str], Optional[str]]:
        hoy = date.today()
        if sel == "Últimos 7 días":
            return (hoy - timedelta(days=7)).isoformat(), hoy.isoformat()
        if sel == "Últimos 30 días":
            return (hoy - timedelta(days=30)).isoformat(), hoy.isoformat()
        if sel == "Últimos 90 días":
            return (hoy - timedelta(days=90)).isoformat(), hoy.isoformat()
        if sel == "Este mes":
            return hoy.replace(day=1).isoformat(), hoy.isoformat()
        return None, None

    def _rango_periodo_precios(self) -> Tuple[Optional[str], Optional[str]]:
        sel = self.combo_periodo_precios.get() if hasattr(self, "combo_periodo_precios") else "Todo el historial"
        return self._rango_periodo_desde_etiqueta(sel)

    def _abrir_auditoria_escala(self):
        dlg = DialogoAuditarEscala(self.root, self.memoria, on_actualizado=self._cargar_datos_precios)
        self.root.wait_window(dlg)

    def _abrir_unificar_productos(self):
        sel = self.tree_resumen.selection()
        pre = sel[0] if sel else None
        dlg = DialogoUnificarProductos(
            self.root,
            self.memoria,
            producto_preseleccionado=pre,
            on_actualizado=self._cargar_datos_precios,
        )
        self.root.wait_window(dlg)

    def _escalar_articulo_seleccionado(self, factor: float):
        sel = self.tree_detalle.selection()
        if not sel:
            messagebox.showinfo("Aviso", "Seleccioná una compra en la tabla de detalle inferior.")
            return
        art_id = int(self.tree_detalle.item(sel[0], "values")[0])
        if self.memoria.escalar_articulo_historico(art_id, factor):
            prod_sel = self.tree_resumen.selection()
            self._filtrar_precios()
            if hasattr(self, "tree_alertas"):
                self._cargar_alertas()
            if prod_sel and prod_sel[0] in self.tree_resumen.get_children():
                self.tree_resumen.selection_set(prod_sel[0])
                self._on_producto_seleccionado(None)

    def _cargar_datos_precios(self):
        # Actualizar lista de proveedores en combos de precios y alertas
        provs = ["Todos"] + self.memoria.listar_proveedores_con_articulos()
        self.combo_prov_filtro["values"] = provs
        if hasattr(self, "combo_alerta_prov"):
            self.combo_alerta_prov["values"] = provs

        self._filtrar_precios()
        if hasattr(self, "tree_alertas"):
            self._cargar_alertas()

    def _filtrar_precios(self):
        txt_buscar = self.var_buscar_prod.get().strip()
        prov_sel = self.combo_prov_filtro.get()
        desde_iso, hasta_iso = self._rango_periodo_precios()

        for item in self.tree_resumen.get_children():
            self.tree_resumen.delete(item)

        resumenes = self.memoria.consultar_resumen_productos(
            filtro_texto=txt_buscar,
            filtro_proveedor=prov_sel,
            desde_iso=desde_iso,
            hasta_iso=hasta_iso,
        )

        gasto_acumulado = 0.0
        total_anomalias = 0
        for r in resumenes:
            gasto_acumulado += r.gasto_total
            total_anomalias += r.cantidad_anomalias

            tag = "igual"
            if r.cantidad_anomalias > 0:
                tag = "anomalia"
            elif r.variacion_pct >= 10.0:
                tag = "subio"
            elif r.variacion_pct <= -5.0:
                tag = "bajo"

            var_txt = f"{r.variacion_pct:+.1f}%" if r.precio_anterior else "-"
            mp_txt = f"${r.mejor_precio:,.2f}" if r.mejor_precio else "-"
            prom_txt = f"${r.precio_promedio:,.2f}" if r.precio_promedio else "-"
            up_txt = f"${r.ultimo_precio:,.2f}" if r.ultimo_precio else "-"
            gt_txt = f"${r.gasto_total:,.2f}" if r.gasto_total else "-"
            anom_txt = f"⚠ {r.cantidad_anomalias}" if r.cantidad_anomalias > 0 else "OK"

            self.tree_resumen.insert(
                "", "end",
                iid=r.producto_normalizado,
                values=(
                    r.nombre_mostrar,
                    r.mejor_proveedor,
                    mp_txt,
                    prom_txt,
                    r.ultimo_proveedor,
                    up_txt,
                    var_txt,
                    gt_txt,
                    r.ultima_fecha,
                    r.total_compras,
                    anom_txt,
                ),
                tags=(tag,)
            )

        # Limpiar detalle inferior
        for it in self.tree_detalle.get_children():
            self.tree_detalle.delete(it)

        aviso_anom = f" | ⚠ {total_anomalias} precios atípicos (÷100)" if total_anomalias else ""
        self.lbl_status.config(
            text=f"Catálogo de Precios: {len(resumenes)} productos | Gasto período: ${gasto_acumulado:,.2f}{aviso_anom}"
        )

    def _on_producto_seleccionado(self, event):
        sel = self.tree_resumen.selection()
        if not sel:
            return
        prod_norm = sel[0]

        for it in self.tree_detalle.get_children():
            self.tree_detalle.delete(it)

        items = self.memoria.consultar_historico_producto(prod_norm)
        for it in items:
            imp_txt = f"${it.impuestos:,.2f}" if (it.impuestos and it.impuestos > 0) else "-"
            pu_txt = f"${it.precio_unitario:,.2f}" if it.precio_unitario else "-"
            tot_txt = f"${it.importe_total:,.2f}" if it.importe_total else "-"
            comp_txt = f"{it.tipo_comprobante or ''} {it.numero_comprobante or ''}".strip()
            cant_txt = str(it.cantidad_numerica) if it.cantidad_numerica else (it.cantidad_texto or "-")

            self.tree_detalle.insert(
                "", "end",
                values=(
                    it.id,
                    it.fecha,
                    it.proveedor_nombre,
                    it.producto_original,
                    cant_txt,
                    it.unidad_medida or "-",
                    imp_txt,
                    pu_txt,
                    tot_txt,
                    comp_txt
                )
            )

    def _editar_articulo_seleccionado_dialog(self):
        sel = self.tree_detalle.selection()
        if not sel:
            messagebox.showinfo("Aviso", "Selecciona una compra en la tabla de detalle inferior para editar.")
            return
        vals = self.tree_detalle.item(sel[0], "values")
        art_id = int(vals[0])
        fecha_val = vals[1]
        prov_val = vals[2]
        prod_val = vals[3]
        cant_val = vals[4] if vals[4] != "-" else ""
        unid_val = vals[5] if vals[5] != "-" else ""
        imp_val = vals[6].replace("$", "").replace(",", "").strip() if vals[6] != "-" else ""
        punit_val = vals[7].replace("$", "").replace(",", "").strip() if vals[7] != "-" else ""
        tot_val = vals[8].replace("$", "").replace(",", "").strip() if vals[8] != "-" else ""

        diag = tk.Toplevel(self.root)
        diag.title(f"Editar Compra / Artículo #{art_id}")
        diag.geometry("460x380")
        diag.resizable(False, False)
        diag.transient(self.root)
        diag.grab_set()

        f_grid = ttk.Frame(diag, padding=14)
        f_grid.pack(fill="both", expand=True)

        ttk.Label(f_grid, text="Descripción / Producto:", font=("Segoe UI", 9, "bold")).grid(row=0, column=0, sticky="w", pady=4)
        arts_sug = self.memoria.listar_nombres_articulos()
        ent_desc = ComboboxBuscable(f_grid, values=arts_sug, permitir_nuevo=True, width=30)
        ent_desc.insert(0, prod_val)
        ent_desc.grid(row=0, column=1, padx=6, pady=4, sticky="ew")

        ttk.Label(f_grid, text="Proveedor:").grid(row=1, column=0, sticky="w", pady=4)
        provs_sug = sorted(
            set(self.catalogo.proveedores) | set(self.memoria.listar_nombres_proveedores()),
            key=str.lower,
        )
        ent_prov = ComboboxBuscable(f_grid, values=provs_sug, permitir_nuevo=True, width=30)
        ent_prov.insert(0, prov_val)
        ent_prov.grid(row=1, column=1, padx=6, pady=4, sticky="ew")

        ttk.Label(f_grid, text="Fecha (DD-MM-AAAA):").grid(row=2, column=0, sticky="w", pady=4)
        ent_fec = ttk.Entry(f_grid, width=32)
        ent_fec.insert(0, fecha_val)
        ent_fec.grid(row=2, column=1, padx=6, pady=4, sticky="ew")

        ttk.Label(f_grid, text="Cantidad:").grid(row=3, column=0, sticky="w", pady=4)
        ent_cant = ttk.Entry(f_grid, width=32)
        ent_cant.insert(0, cant_val)
        ent_cant.grid(row=3, column=1, padx=6, pady=4, sticky="ew")

        ttk.Label(f_grid, text="Unidad Medida (kg, lts, un):").grid(row=4, column=0, sticky="w", pady=4)
        ent_unid = ttk.Entry(f_grid, width=32)
        ent_unid.insert(0, unid_val)
        ent_unid.grid(row=4, column=1, padx=6, pady=4, sticky="ew")

        ttk.Label(f_grid, text="Impuestos ($):").grid(row=5, column=0, sticky="w", pady=4)
        ent_imp = ttk.Entry(f_grid, width=32)
        ent_imp.insert(0, imp_val)
        ent_imp.grid(row=5, column=1, padx=6, pady=4, sticky="ew")

        ttk.Label(f_grid, text="Precio Unitario ($):").grid(row=6, column=0, sticky="w", pady=4)
        ent_pu = ttk.Entry(f_grid, width=32)
        ent_pu.insert(0, punit_val)
        ent_pu.grid(row=6, column=1, padx=6, pady=4, sticky="ew")

        ttk.Label(f_grid, text="Importe Total ($):").grid(row=7, column=0, sticky="w", pady=4)
        ent_tot = ttk.Entry(f_grid, width=32)
        ent_tot.insert(0, tot_val)
        ent_tot.grid(row=7, column=1, padx=6, pady=4, sticky="ew")

        def _guardar_edicion():
            n_desc = ent_desc.get().strip()
            if not n_desc:
                messagebox.showwarning("Atención", "La descripción del producto no puede estar vacía.", parent=diag)
                return
            n_prov = ent_prov.get().strip() or None
            n_fec = ent_fec.get().strip() or None
            n_unid = ent_unid.get().strip() or None

            c_num = parsear_monto_ar(ent_cant.get().strip())
            imp_num = parsear_monto_ar(ent_imp.get().strip())
            pu_num = parsear_monto_ar(ent_pu.get().strip())
            tot_num = parsear_monto_ar(ent_tot.get().strip())

            ok = self.memoria.actualizar_articulo_historico(
                art_id,
                producto_original=n_desc,
                cantidad_texto=ent_cant.get().strip() or None,
                cantidad_numerica=c_num,
                unidad_medida=n_unid,
                precio_unitario=pu_num,
                importe_total=tot_num,
                impuestos=imp_num,
                proveedor_nombre=n_prov,
                fecha=n_fec
            )
            if ok:
                diag.destroy()
                self._cargar_datos_precios()
                if hasattr(self, "combo_ficha_prov"):
                    provs = self.memoria.listar_proveedores_con_articulos()
                    self.combo_ficha_prov["values"] = provs
                    self._cargar_ficha_proveedor()
            else:
                messagebox.showerror("Error", "No se pudo actualizar el artículo.", parent=diag)

        btn_save = ttk.Button(diag, text="💾 Guardar Cambios", style="Primary.TButton", command=_guardar_edicion)
        btn_save.pack(pady=8)

    def _eliminar_articulo_seleccionado(self):
        sel = self.tree_detalle.selection()
        if not sel:
            messagebox.showinfo("Aviso", "Selecciona una compra en la tabla de detalle inferior para eliminar.")
            return
        vals = self.tree_detalle.item(sel[0], "values")
        art_id = int(vals[0])
        prod_val = vals[3]
        fec_val = vals[1]

        if messagebox.askyesno("Confirmar Eliminación", f"¿Deseas eliminar la compra de '{prod_val}' ({fec_val})?"):
            self.memoria.eliminar_articulo_historico(art_id)
            self._cargar_datos_precios()

    def _exportar_precios_excel(self):
        destino = self.base_dir / "output_fudo" / f"Historico_Precios_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
        items = self.memoria.consultar_todos_los_articulos(limite=50000)
        resumenes = self.memoria.consultar_resumen_productos()

        if not items:
            messagebox.showinfo("Aviso", "No hay compras registradas en el histórico de precios para exportar.")
            return

        exportar_historico_precios_excel(items, resumenes, destino)
        res = messagebox.askyesno("Exportación Exitosa",
                                  f"Reporte generado con éxito en:\n{destino.name}\n\n¿Deseas abrir el archivo ahora?")
        if res:
            os.startfile(destino)

    # =========================================================================
    # PESTAÑA 3: ALERTAS DE AUMENTO
    # =========================================================================
    def _leer_umbral_alertas(self) -> float:
        if not hasattr(self, "var_umbral"):
            return 10.0
        try:
            raw = float(self.var_umbral.get())
            return max(0.0, raw)
        except (tk.TclError, ValueError, TypeError):
            return 10.0

    def _construir_tab_alertas(self):
        frame = self.tab_alertas

        top_f = ttk.LabelFrame(frame, text=" Filtros de Alertas de Aumento ", padding=8)
        top_f.pack(fill="x", padx=10, pady=(8, 4))

        ttk.Label(top_f, text="Buscar Producto:").grid(row=0, column=0, padx=4, sticky="w")
        self.var_alerta_buscar = tk.StringVar()
        self.var_alerta_buscar.trace_add("write", lambda *_: self._cargar_alertas())
        ttk.Entry(top_f, textvariable=self.var_alerta_buscar, width=22).grid(row=0, column=1, padx=4, sticky="w")

        ttk.Label(top_f, text="Proveedor:").grid(row=0, column=2, padx=(10, 4), sticky="w")
        self.combo_alerta_prov = ComboboxBuscable(
            top_f,
            values=["Todos"] + self.memoria.listar_proveedores_con_articulos(),
            permitir_nuevo=False,
            valor_vacio_default="Todos",
            width=22,
        )
        self.combo_alerta_prov.set("Todos")
        self.combo_alerta_prov.bind("<<ComboboxSelected>>", lambda _e: self._cargar_alertas())
        self.combo_alerta_prov.grid(row=0, column=3, padx=4, sticky="w")

        ttk.Label(top_f, text="Período:").grid(row=0, column=4, padx=(10, 4), sticky="w")
        self.combo_alerta_periodo = ttk.Combobox(
            top_f,
            values=["Todo el historial", "Últimos 7 días", "Últimos 30 días", "Últimos 90 días", "Este mes"],
            state="readonly",
            width=16,
        )
        self.combo_alerta_periodo.set("Todo el historial")
        self.combo_alerta_periodo.bind("<<ComboboxSelected>>", lambda _e: self._cargar_alertas())
        self.combo_alerta_periodo.grid(row=0, column=5, padx=4, sticky="w")

        ttk.Label(top_f, text="Umbral (%):", font=("Segoe UI", 9, "bold")).grid(
            row=0, column=6, padx=(10, 4), sticky="w"
        )
        self.var_umbral = tk.DoubleVar(value=10.0)
        spin_umbral = ttk.Spinbox(
            top_f,
            from_=1.0,
            to=200.0,
            increment=5.0,
            textvariable=self.var_umbral,
            width=6,
            command=self._cargar_alertas,
        )
        spin_umbral.bind("<Return>", lambda _e: self._cargar_alertas())
        spin_umbral.bind("<FocusOut>", lambda _e: self._cargar_alertas())
        spin_umbral.grid(row=0, column=7, padx=4, sticky="w")

        self.var_alerta_omitir_escala = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            top_f,
            text="Omitir posibles errores de escala (×100 / ×1000)",
            variable=self.var_alerta_omitir_escala,
            command=self._cargar_alertas,
        ).grid(row=1, column=0, columnspan=4, padx=4, pady=(6, 0), sticky="w")

        btns_al = ttk.Frame(top_f)
        btns_al.grid(row=1, column=4, columnspan=4, padx=4, pady=(6, 0), sticky="e")
        ttk.Button(btns_al, text="Filtrar", style="Action.TButton", command=self._cargar_alertas).pack(
            side="left", padx=2
        )
        ttk.Button(btns_al, text="Limpiar", style="Action.TButton", command=self._limpiar_filtros_alertas).pack(
            side="left", padx=2
        )
        ttk.Button(btns_al, text="🔄 Refrescar", style="Action.TButton", command=self._cargar_datos_precios).pack(
            side="left", padx=2
        )
        ttk.Button(btns_al, text="🔧 Auditar ×100", style="Action.TButton", command=self._abrir_auditoria_escala).pack(
            side="left", padx=2
        )

        self.lbl_alertas_resumen = tk.Label(
            frame,
            text="",
            bg="#F8F9F9",
            fg="#1B4F72",
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        )
        self.lbl_alertas_resumen.pack(fill="x", padx=12, pady=(2, 2))

        # Tabla de Alertas
        cont_al = ttk.Frame(frame)
        cont_al.pack(fill="both", expand=True, padx=10, pady=(2, 6))

        cols = ("producto", "proveedor", "precio_ant", "precio_nuevo", "dif_pesos", "aumento_pct", "fecha")
        self.tree_alertas = ttk.Treeview(cont_al, columns=cols, show="headings", selectmode="browse")

        self.tree_alertas.heading("producto", text="Producto")
        self.tree_alertas.heading("proveedor", text="Proveedor que Aumentó")
        self.tree_alertas.heading("precio_ant", text="Precio Anterior")
        self.tree_alertas.heading("precio_nuevo", text="Precio Nuevo")
        self.tree_alertas.heading("dif_pesos", text="Aumento ($)")
        self.tree_alertas.heading("aumento_pct", text="Aumento (%)")
        self.tree_alertas.heading("fecha", text="Fecha de Compra")

        self.tree_alertas.column("producto", width=220, anchor="w")
        self.tree_alertas.column("proveedor", width=180, anchor="w")
        self.tree_alertas.column("precio_ant", width=100, anchor="e")
        self.tree_alertas.column("precio_nuevo", width=100, anchor="e")
        self.tree_alertas.column("dif_pesos", width=100, anchor="e")
        self.tree_alertas.column("aumento_pct", width=100, anchor="center")
        self.tree_alertas.column("fecha", width=100, anchor="center")

        scroll_y = ttk.Scrollbar(cont_al, orient="vertical", command=self.tree_alertas.yview)
        self.tree_alertas.configure(yscrollcommand=scroll_y.set)

        self.tree_alertas.pack(side="left", fill="both", expand=True)
        scroll_y.pack(side="right", fill="y")

        self.tree_alertas.tag_configure("alerta", foreground="#922B21", background="#FADBD8", font=("Segoe UI", 9, "bold"))
        self.tree_alertas.tag_configure("escala", foreground="#7D6608", background="#FCF3CF", font=("Segoe UI", 9, "italic"))
        self.tree_alertas.bind("<Double-1>", self._ir_a_producto_desde_alerta)

        self._cargar_alertas()

    def _limpiar_filtros_alertas(self):
        if hasattr(self, "var_alerta_buscar"):
            self.var_alerta_buscar.set("")
        if hasattr(self, "combo_alerta_prov"):
            self.combo_alerta_prov.set("Todos")
        if hasattr(self, "combo_alerta_periodo"):
            self.combo_alerta_periodo.set("Todo el historial")
        if hasattr(self, "var_umbral"):
            self.var_umbral.set(10.0)
        if hasattr(self, "var_alerta_omitir_escala"):
            self.var_alerta_omitir_escala.set(True)
        self._cargar_alertas()

    def _ir_a_producto_desde_alerta(self, _event=None):
        sel = self.tree_alertas.selection()
        if not sel:
            return
        vals = self.tree_alertas.item(sel[0], "values")
        if not vals:
            return
        prod_nombre = str(vals[0] or "").strip()
        if not prod_nombre:
            return
        self.sidebar.seleccionar("precios", notificar=True)
        if hasattr(self, "var_buscar_prod"):
            self.var_buscar_prod.set(prod_nombre)
            self._filtrar_precios()
            hijos = self.tree_resumen.get_children()
            if hijos:
                self.tree_resumen.selection_set(hijos[0])
                self._on_producto_seleccionado(None)

    def _cargar_alertas(self):
        if not hasattr(self, "tree_alertas"):
            return
        for it in self.tree_alertas.get_children():
            self.tree_alertas.delete(it)

        umbral = self._leer_umbral_alertas()
        filtro_texto = self.var_alerta_buscar.get().strip() if hasattr(self, "var_alerta_buscar") else ""
        filtro_prov = self.combo_alerta_prov.get().strip() if hasattr(self, "combo_alerta_prov") else "Todos"
        sel_per = self.combo_alerta_periodo.get() if hasattr(self, "combo_alerta_periodo") else "Todo el historial"
        desde_iso, hasta_iso = self._rango_periodo_desde_etiqueta(sel_per)
        omitir_esc = bool(self.var_alerta_omitir_escala.get()) if hasattr(self, "var_alerta_omitir_escala") else True

        alertas, omitidas_escala = self.memoria.clasificar_alertas_aumento(
            umbral_pct=umbral,
            filtro_texto=filtro_texto or None,
            filtro_proveedor=filtro_prov or None,
            desde_iso=desde_iso,
            hasta_iso=hasta_iso,
            excluir_escala=omitir_esc,
        )

        # Contar productos con anomalías ya aisladas por _filtrar_outliers_escala en el mismo filtro
        resumenes_filtro = self.memoria.consultar_resumen_productos(
            filtro_texto=filtro_texto or None,
            filtro_proveedor=filtro_prov or None,
            desde_iso=desde_iso,
            hasta_iso=hasta_iso,
        )
        anomalias_aisladas = sum(1 for r in resumenes_filtro if r.cantidad_anomalias > 0)

        for r in alertas:
            p_ant = r.precio_anterior or 0.0
            dif = r.ultimo_precio - p_ant
            tag = "escala" if (not omitir_esc and r.variacion_pct >= 4900.0) else "alerta"

            self.tree_alertas.insert(
                "", "end",
                values=(
                    r.nombre_mostrar,
                    r.ultimo_proveedor,
                    f"${p_ant:,.2f}",
                    f"${r.ultimo_precio:,.2f}",
                    f"+${dif:,.2f}",
                    f"+{r.variacion_pct:.1f}%",
                    r.ultima_fecha
                ),
                tags=(tag,)
            )

        if hasattr(self, "lbl_alertas_resumen"):
            partes = [f"Mostrando {len(alertas)} alertas (≥ {umbral:g}%)"]
            if omitidas_escala:
                partes.append(f"⚠ {len(omitidas_escala)} omitidas por posible escala (×100 / ×1000)")
            if anomalias_aisladas:
                partes.append(f"⚠ {anomalias_aisladas} productos con precios atípicos aislados para Auditar ×100")
            partes.append("Doble clic para editar en Histórico de Precios")
            self.lbl_alertas_resumen.configure(text=" | ".join(partes))

        self._actualizar_badges_sidebar()

    # =========================================================================
    # PESTAÑA 4: FICHA POR PROVEEDOR
    # =========================================================================
    def _construir_tab_proveedor(self):
        frame = self.tab_proveedor

        top_f = ttk.Frame(frame, padding=8)
        top_f.pack(fill="x", padx=10, pady=4)

        lbl = ttk.Label(top_f, text="Seleccionar Proveedor:", font=("Segoe UI", 9, "bold"))
        lbl.pack(side="left", padx=4)

        self.combo_ficha_prov = ComboboxBuscable(top_f, permitir_nuevo=False, width=28)
        self.combo_ficha_prov.pack(side="left", padx=6)
        self.combo_ficha_prov.bind("<<ComboboxSelected>>", lambda _: self._cargar_ficha_proveedor())

        # Tabla de productos del proveedor
        cols = ("producto", "ultimo_precio", "ultima_fecha", "total_compras", "comprobante")
        self.tree_prov_items = ttk.Treeview(frame, columns=cols, show="headings", selectmode="browse")

        self.tree_prov_items.heading("producto", text="Producto Provisto")
        self.tree_prov_items.heading("ultimo_precio", text="Último Precio")
        self.tree_prov_items.heading("ultima_fecha", text="Última Entrega")
        self.tree_prov_items.heading("total_compras", text="Compras Registradas")
        self.tree_prov_items.heading("comprobante", text="Último Comprobante")

        self.tree_prov_items.column("producto", width=280, anchor="w")
        self.tree_prov_items.column("ultimo_precio", width=120, anchor="e")
        self.tree_prov_items.column("ultima_fecha", width=110, anchor="center")
        self.tree_prov_items.column("total_compras", width=120, anchor="center")
        self.tree_prov_items.column("comprobante", width=160, anchor="w")

        scroll_y = ttk.Scrollbar(frame, orient="vertical", command=self.tree_prov_items.yview)
        self.tree_prov_items.configure(yscrollcommand=scroll_y.set)

        self.tree_prov_items.pack(side="left", fill="both", expand=True, padx=(10, 0), pady=6)
        scroll_y.pack(side="right", fill="y", padx=(0, 10), pady=6)

        # Cargar valores iniciales
        provs = self.memoria.listar_proveedores_con_articulos()
        self.combo_ficha_prov["values"] = provs
        if provs:
            self.combo_ficha_prov.set(provs[0])
            self._cargar_ficha_proveedor()

    def _cargar_ficha_proveedor(self):
        prov = self.combo_ficha_prov.get()
        if not prov:
            return

        for it in self.tree_prov_items.get_children():
            self.tree_prov_items.delete(it)

        resumenes = self.memoria.consultar_resumen_productos(filtro_proveedor=prov)
        for r in resumenes:
            self.tree_prov_items.insert(
                "", "end",
                values=(
                    r.nombre_mostrar,
                    f"${r.ultimo_precio:,.2f}",
                    r.ultima_fecha,
                    r.total_compras,
                    r.ultimo_proveedor
                )
            )

    # =========================================================================
    # PESTAÑA 5: HERRAMIENTAS (APRENDER Y EVALUAR)
    # =========================================================================
    def _construir_tab_herramientas(self):
        frame = self.tab_herramientas

        # 1. Grupo Aprendizaje
        grp_aprender = ttk.LabelFrame(frame, text=" Aprendizaje Continuo (--aprender) ", padding=12)
        grp_aprender.pack(fill="x", padx=12, pady=10)

        lbl_desc = ttk.Label(grp_aprender, text="Selecciona un archivo Excel donde hayas corregido proveedores, categorías o medios de pago:\nEl sistema aprenderá las huellas para futuros comprobantes sin membrete.",
                             justify="left")
        lbl_desc.pack(anchor="w", pady=(0, 8))

        f_arch = ttk.Frame(grp_aprender)
        f_arch.pack(fill="x", pady=4)

        self.var_excel_aprender = tk.StringVar(value=str(self.base_dir / "output_fudo"))
        ent_ap = ttk.Entry(f_arch, textvariable=self.var_excel_aprender, width=60)
        ent_ap.pack(side="left", fill="x", expand=True, padx=(0, 6))

        btn_browse_ap = ttk.Button(f_arch, text="Examinar Excel...", style="Action.TButton",
                                    command=self._examinar_excel_aprender)
        btn_browse_ap.pack(side="left")

        btn_run_ap = ttk.Button(grp_aprender, text="🧠  Aprender de las Correcciones del Excel",
                                style="Primary.TButton", command=self._ejecutar_aprendizaje)
        btn_run_ap.pack(anchor="w", pady=8)

        # 2. Grupo Evaluación
        grp_eval = ttk.LabelFrame(frame, text=" Banco de Pruebas y Benchmarking (--evaluar) ", padding=12)
        grp_eval.pack(fill="x", padx=12, pady=10)

        lbl_eval = ttk.Label(grp_eval, text="Ejecuta el evaluador de precisión sobre el banco de pruebas real sin alterar la memoria de producción.\nGenera o actualiza el gabarito de auditoría comparativa.")
        lbl_eval.pack(anchor="w", pady=(0, 8))

        btn_run_eval = ttk.Button(grp_eval, text="🔬  Ejecutar Evaluación de Precisión",
                                  style="Action.TButton", command=self._ejecutar_evaluacion_gui)
        btn_run_eval.pack(anchor="w", pady=4)

    def _examinar_excel_aprender(self):
        f = filedialog.askopenfilename(initialdir=self.base_dir / "output_fudo",
                                       title="Seleccionar Excel Corregido",
                                       filetypes=[("Archivos Excel", "*.xlsx")])
        if f:
            self.var_excel_aprender.set(f)

    def _ejecutar_aprendizaje(self):
        ruta = Path(self.var_excel_aprender.get())
        if not ruta.is_file():
            messagebox.showerror("Error", f"Archivo Excel no encontrado:\n{ruta}")
            return

        try:
            res = aprender_de_excel(ruta, self.memoria, self.catalogo)
            conf = res.get("proveedores_confirmados", 0)
            rev = res.get("revisiones_procesadas", 0)
            art = res.get("articulos_actualizados", 0)
            messagebox.showinfo("Aprendizaje Completado",
                                f"Se procesó el archivo:\n{ruta.name}\n\n"
                                f"• Proveedores confirmados en memoria: {conf}\n"
                                f"• Revisiones y huellas asociadas: {rev}\n"
                                f"• Artículos y precios actualizados: {art}")

            # Refrescar absolutamente todas las vistas analíticas
            self._cargar_datos_precios()
            if hasattr(self, "tree_alertas"):
                self._cargar_alertas()
            if hasattr(self, "combo_ficha_prov"):
                provs = self.memoria.listar_proveedores_con_articulos()
                self.combo_ficha_prov["values"] = provs
                if provs and (not self.combo_ficha_prov.get() or self.combo_ficha_prov.get() not in provs):
                    self.combo_ficha_prov.set(provs[0])
                self._cargar_ficha_proveedor()
        except Exception as e:
            messagebox.showerror("Error en Aprendizaje", f"Ocurrió un error al leer el Excel:\n{e}")

    def _ejecutar_evaluacion_gui(self):
        # Abrir consola con el proceso de evaluación
        messagebox.showinfo("Evaluación",
                            "Se ejecutará el evaluador en una ventana de consola para que observes el progreso ticket por ticket.")
        cmd = f'"{sys.executable}" procesador.py --evaluar'
        subprocess.Popen(cmd, cwd=str(self.base_dir), shell=True)

    # =========================================================================
    # AUTO-ACTUALIZACIÓN DESDE GITHUB RELEASES
    # =========================================================================
    def _iniciar_check_actualizacion_silencioso(self):
        def _run():
            info = consultar_ultima_version()
            self._info_actualizacion = info
            if info.hay_nueva:
                self.root.after(0, self._mostrar_aviso_nueva_version, info)

        threading.Thread(target=_run, daemon=True).start()

    def _mostrar_aviso_nueva_version(self, info: InfoActualizacion):
        if hasattr(self, "btn_actualizar"):
            self.btn_actualizar.config(
                text=f"⬇ Nueva versión v{info.version_remota}",
                bg="#27AE60",
                activebackground="#1E8449",
            )

    def _abrir_dialogo_actualizacion(self):
        import tempfile
        import webbrowser

        diag = tk.Toplevel(self.root)
        diag.title("Actualizaciones desde GitHub")
        diag.geometry("560x420")
        diag.resizable(False, False)
        diag.configure(bg="#F8F9F9")
        diag.transient(self.root)
        diag.grab_set()

        frm = ttk.Frame(diag, padding=14)
        frm.pack(fill="both", expand=True)

        ttk.Label(
            frm,
            text=f"Versión instalada: v{APP_VERSION}   |   Repositorio: {Config.github_repo}",
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor="w", pady=(0, 6))

        lbl_estado = ttk.Label(frm, text="Consultando GitHub Releases...", font=("Segoe UI", 10))
        lbl_estado.pack(anchor="w", pady=(0, 6))

        txt_notas = ScrolledText(frm, height=11, font=("Segoe UI", 9), wrap="word")
        txt_notas.pack(fill="both", expand=True, pady=4)
        txt_notas.configure(state="disabled")

        tk.Label(
            frm,
            text="🔒 Seguro: actualizar conserva intactos tu .env, memoria.db, Plantilla-Gastos.xlsx y carpetas de tickets.",
            bg="#EBF5FB",
            fg="#1B4F72",
            font=("Segoe UI", 8, "bold"),
            wraplength=520,
            justify="left",
            padx=8,
            pady=6,
        ).pack(fill="x", pady=(6, 4))

        prog_var = tk.DoubleVar(value=0.0)
        prog = ttk.Progressbar(frm, variable=prog_var, maximum=100.0)
        prog.pack(fill="x", pady=(2, 6))

        btns = ttk.Frame(frm)
        btns.pack(fill="x", pady=(4, 0))

        state_info: Dict[str, Optional[InfoActualizacion]] = {"info": None}

        btn_github = ttk.Button(
            btns,
            text="🌐 Abrir en GitHub",
            command=lambda: webbrowser.open(
                (state_info["info"].url_release if state_info["info"] and state_info["info"].url_release
                 else f"https://github.com/{Config.github_repo}/releases")
            ),
        )
        btn_github.pack(side="left", padx=2)

        btn_aplicar = ttk.Button(btns, text="⬇ Descargar y Actualizar Ahora", style="Primary.TButton", state="disabled")
        btn_aplicar.pack(side="right", padx=2)
        ttk.Button(btns, text="Cerrar", command=diag.destroy).pack(side="right", padx=6)

        def _set_notas(texto: str):
            txt_notas.configure(state="normal")
            txt_notas.delete("1.0", "end")
            txt_notas.insert("1.0", texto)
            txt_notas.configure(state="disabled")

        def _mostrar_resultado(info: InfoActualizacion):
            if not diag.winfo_exists():
                return
            state_info["info"] = info
            self._info_actualizacion = info
            if info.hay_nueva:
                self._mostrar_aviso_nueva_version(info)

            if info.error:
                lbl_estado.config(text=info.error)
                _set_notas(
                    "Cuando publiques una nueva versión con tag (ej. v2.3.1) en GitHub,\n"
                    "GitHub Actions generará el paquete Windows automáticamente."
                )
                if not es_ejecutable_compilado() and (self.base_dir / ".git").exists():
                    btn_aplicar.config(text="⬇ Actualizar vía git pull", state="normal", command=_hacer_git_pull)
                return

            if info.hay_nueva:
                tam_mb = f" ({info.tamano_bytes / (1024 * 1024):.1f} MB)" if info.tamano_bytes else ""
                lbl_estado.config(text=f"¡Nueva versión disponible: v{info.version_remota}!{tam_mb}")
                _set_notas(info.notas or info.titulo or "Sin notas de versión.")
                if es_ejecutable_compilado() and info.url_descarga:
                    btn_aplicar.config(state="normal", command=lambda: _descargar_e_instalar(info))
                elif not es_ejecutable_compilado() and (self.base_dir / ".git").exists():
                    btn_aplicar.config(text="⬇ Actualizar vía git pull", state="normal", command=_hacer_git_pull)
                elif info.url_descarga:
                    btn_aplicar.config(
                        text="⬇ Descargar ZIP en Descargas",
                        state="normal",
                        command=lambda: _descargar_zip_solo(info),
                    )
            else:
                lbl_estado.config(text=f"Ya tenés la última versión (v{APP_VERSION}).")
                _set_notas(info.notas or "Sin novedades pendientes.")
                if not es_ejecutable_compilado() and (self.base_dir / ".git").exists():
                    btn_aplicar.config(text="🔄 Sincronizar git pull", state="normal", command=_hacer_git_pull)

        def _hacer_git_pull():
            btn_aplicar.config(state="disabled")
            lbl_estado.config(text="Ejecutando git pull --ff-only...")
            ok, msg = actualizar_desde_git(self.base_dir)
            if ok:
                messagebox.showinfo("Actualizado", f"{msg}\n\nReiniciá la aplicación para aplicar los cambios.", parent=diag)
                diag.destroy()
            else:
                messagebox.showerror("Error al actualizar", msg, parent=diag)
                btn_aplicar.config(state="normal")

        def _descargar_zip_solo(info: InfoActualizacion):
            dest = Path.home() / "Downloads" / (info.nombre_asset or "FudoExtractor-Windows.zip")
            btn_aplicar.config(state="disabled")
            lbl_estado.config(text=f"Descargando {dest.name}...")

            def _run():
                try:
                    descargar_actualizacion(
                        info.url_descarga,
                        dest,
                        on_progreso=lambda d, t: self.root.after(0, lambda: prog_var.set((d * 100.0 / t) if t else 50.0)),
                    )
                    self.root.after(0, lambda: messagebox.showinfo("Descarga completa", f"Guardado en:\n{dest}", parent=diag))
                except Exception as exc:
                    self.root.after(0, lambda: messagebox.showerror("Error", str(exc), parent=diag))
                finally:
                    self.root.after(0, lambda: btn_aplicar.config(state="normal") if diag.winfo_exists() else None)

            threading.Thread(target=_run, daemon=True).start()

        def _descargar_e_instalar(info: InfoActualizacion):
            btn_aplicar.config(state="disabled")
            lbl_estado.config(text=f"Descargando v{info.version_remota} desde GitHub...")
            tmp_zip = Path(tempfile.gettempdir()) / f"FudoExtractor_{info.version_remota}.zip"

            def _run():
                try:
                    descargar_actualizacion(
                        info.url_descarga,
                        tmp_zip,
                        on_progreso=lambda d, t: self.root.after(0, lambda: prog_var.set((d * 100.0 / t) if t else 50.0)),
                    )
                    self.root.after(0, lambda: lbl_estado.config(text="Preparando actualización y reiniciando..."))
                    lanzar_actualizacion_windows(tmp_zip, self.base_dir, reiniciar=True)
                    self.root.after(300, self.root.destroy)
                except Exception as exc:
                    self.root.after(0, lambda: messagebox.showerror("Error al actualizar", str(exc), parent=diag))
                    self.root.after(0, lambda: btn_aplicar.config(state="normal") if diag.winfo_exists() else None)

            threading.Thread(target=_run, daemon=True).start()

        threading.Thread(target=lambda: self.root.after(0, _mostrar_resultado, consultar_ultima_version()), daemon=True).start()


def iniciar_app():
    root = tk.Tk()
    app = FudoExtractorGUI(root)
    root.mainloop()


if __name__ == "__main__":
    iniciar_app()
