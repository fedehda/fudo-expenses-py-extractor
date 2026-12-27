"""Pestaña 'Historial y Calendario' + diálogo rápido para marcar francos rotativos."""
import calendar
from datetime import date, datetime, timedelta
import os
from pathlib import Path
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable, Dict, List, Optional

from .catalogo import CatalogoFudo
from .combobox_buscable import ComboboxBuscable
from .editor_articulos import EditorArticulosTicket
from .excel import GestorExcel
from .fechas import analizar_correlatividad
from .fudo_api import ClienteFudoAPI, conciliar_comprobantes_con_fudo
from .memoria import Memoria
from .precios import (
    extraer_articulos_de_comentario,
    formatear_comentario_desde_articulos,
    separar_prefijo_comentario,
)
from .validaciones import formatear_fecha_fudo, parsear_fecha, parsear_monto_ar
from .visor_comprobante import VisorComprobanteFrame

_MESES_ES = (
    "", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
    "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
)
_DIAS_CORTOS_ES = ("Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom")
_TIPOS_EXCEPCION = [
    ("franco", "Franco rotativo"),
    ("cargado_fudo", "Cargado directo en Fudo"),
    ("feriado", "Feriado / No trabajado"),
    ("cerrado", "Local cerrado"),
]


class DialogoFrancosRapidos(tk.Toplevel):
    """Checklist de los últimos 14 días para marcar francos rotativos antes de procesar."""

    def __init__(self, parent: tk.Misc, memoria: Memoria, on_guardado: Optional[Callable[[], None]] = None):
        super().__init__(parent)
        self.memoria = memoria
        self.on_guardado = on_guardado
        self.title("Marcar Francos Rotativos / Días Omitidos")
        self.geometry("460x500")
        self.resizable(False, False)
        self.configure(bg="#F8F9F9")
        self.transient(parent)
        self.grab_set()

        hoy = date.today()
        desde = hoy - timedelta(days=13)
        existentes = memoria.listar_dias_excepcion(desde.isoformat(), hoy.isoformat())

        ttk.Label(
            self,
            text="Tildá los días en los que NO trabajaste (los cargó otra persona en Fudo):\n"
                 "El detector de correlatividad los omitirá y no los usará para rellenar fechas.",
            padding=10,
            justify="left",
        ).pack(anchor="w")

        f_tipo = ttk.Frame(self, padding=(10, 0))
        f_tipo.pack(fill="x")
        ttk.Label(f_tipo, text="Motivo para días nuevos:").pack(side="left")
        self.var_tipo = tk.StringVar(value="franco")
        ttk.Combobox(
            f_tipo,
            textvariable=self.var_tipo,
            values=[t[0] for t in _TIPOS_EXCEPCION],
            state="readonly",
            width=18,
        ).pack(side="left", padx=8)

        cont = ttk.Frame(self, padding=10)
        cont.pack(fill="both", expand=True)

        self._vars: Dict[str, tk.BooleanVar] = {}
        self._existentes = existentes
        for offset in range(14):
            dt = hoy - timedelta(days=offset)
            iso = dt.isoformat()
            dia_nom = _DIAS_CORTOS_ES[dt.weekday()]
            var = tk.BooleanVar(value=iso in existentes)
            self._vars[iso] = var
            extra = f" [{existentes[iso]['tipo']}]" if iso in existentes else ""
            etiq = f"{dt.strftime('%d-%m-%Y')} ({dia_nom}){' — Hoy' if offset == 0 else ''}{extra}"
            ttk.Checkbutton(cont, text=etiq, variable=var).pack(anchor="w", pady=1)

        footer = tk.Frame(self, bg="#EAEDED", pady=8)
        footer.pack(fill="x", side="bottom")
        ttk.Button(footer, text="Cancelar", command=self.destroy).pack(side="right", padx=8)
        ttk.Button(footer, text="💾 Guardar Días", style="Primary.TButton", command=self._guardar).pack(side="right", padx=4)

    def _guardar(self):
        tipo_nuevo = self.var_tipo.get() or "franco"
        for iso, var in self._vars.items():
            if var.get():
                if iso not in self._existentes:
                    self.memoria.marcar_dia_excepcion(iso, tipo=tipo_nuevo, nota="Marcado rápido")
            else:
                if iso in self._existentes:
                    self.memoria.quitar_dia_excepcion(iso)
        if self.on_guardado:
            self.on_guardado()
        self.destroy()


class DialogoEditarComprobante(tk.Toplevel):
    """Diálogo completo de dos paneles para editar un comprobante del historial y sus artículos."""

    def __init__(
        self,
        parent: tk.Misc,
        comp: Dict[str, Any],
        *,
        memoria: Memoria,
        catalogo: CatalogoFudo,
        ruta_archivo: Optional[Path] = None,
        on_guardado: Optional[Callable[[date], None]] = None,
    ):
        super().__init__(parent)
        self.comp = comp
        self.memoria = memoria
        self.catalogo = catalogo
        self.ruta_archivo = ruta_archivo
        self.on_guardado = on_guardado
        self.guardado = False
        self.fecha_guardada: Optional[date] = None

        titulo_arch = comp.get("archivo") or comp.get("numero_norm") or comp.get("hash", "")[:10]
        self.title(f"Editar Comprobante — {titulo_arch}")
        self.geometry("1100x720")
        self.minsize(880, 560)
        self.configure(bg="#F8F9F9")
        self.transient(parent)
        self.grab_set()

        self.bind("<Control-Return>", lambda _e: self._guardar())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Destroy>", self._on_destroy)

        self._construir_ui()

    def _construir_ui(self):
        paned = ttk.PanedWindow(self, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=10, pady=(8, 4))

        self.visor = VisorComprobanteFrame(
            paned,
            self.ruta_archivo,
            text=" Comprobante Original ",
            angulo_inicial=self.comp.get("rotacion_grados"),
            auto_rotar=True,
            on_rotacion_cambiada=lambda ang: self.memoria.actualizar_rotacion_comprobante(
                self.comp["hash"], ang
            ),
        )
        paned.add(self.visor, weight=5)

        cont_der = ttk.LabelFrame(paned, text=" Datos del Comprobante y Productos ", padding=6)
        paned.add(cont_der, weight=6)
        self._construir_formulario(cont_der)

        footer = tk.Frame(self, bg="#EAEDED", pady=8)
        footer.pack(fill="x", side="bottom", padx=10, pady=(4, 8))
        ttk.Button(footer, text="Cancelar", command=self.destroy).pack(side="right", padx=6)
        ttk.Button(
            footer,
            text="💾 Guardar Cambios (Ctrl+Enter)",
            style="Primary.TButton",
            command=self._guardar,
        ).pack(side="right", padx=6)

    def _construir_formulario(self, parent: ttk.LabelFrame):
        canvas = tk.Canvas(parent, bg="#F8F9F9", highlightthickness=0)
        scroll_y = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
        form = ttk.Frame(canvas, padding=6)

        form.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        win_id = canvas.create_window((0, 0), window=form, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win_id, width=e.width))
        canvas.configure(yscrollcommand=scroll_y.set)

        canvas.pack(side="left", fill="both", expand=True)
        scroll_y.pack(side="right", fill="y")
        canvas.bind("<Enter>", lambda _e: self._bind_scroll(canvas))
        canvas.bind("<Leave>", lambda _e: self._unbind_scroll())

        comp = self.comp
        self.v_fecha = tk.StringVar(value=formatear_fecha_fudo(comp.get("fecha_iso") or comp.get("fecha") or ""))
        self.v_prov = tk.StringVar(value=comp.get("proveedor_display") or comp.get("proveedor_nombre") or "")
        self.v_monto = tk.StringVar(value=f"{float(comp.get('monto') or 0.0):.2f}")
        self.v_monto.trace_add("write", lambda *_: self._actualizar_resumen_articulos())
        self.v_tipo = tk.StringVar(value=comp.get("tipo") or "Factura B")
        self.v_nro = tk.StringVar(value=comp.get("numero_norm") or "")
        self.v_cat = tk.StringVar(value=comp.get("categoria") or "")
        self.v_mp = tk.StringVar(value=comp.get("medio_pago") or "")
        self.v_caja = tk.StringVar(value=comp.get("caja") or "")

        provs = sorted(
            set(self.catalogo.proveedores) | set(self.memoria.listar_nombres_proveedores()),
            key=str.lower,
        )

        row_idx = 0
        ttk.Label(form, text="Fecha (DD-MM-AAAA):").grid(row=row_idx, column=0, sticky="w", pady=3)
        ttk.Entry(form, textvariable=self.v_fecha, width=22).grid(row=row_idx, column=1, sticky="w", padx=6, pady=3)
        row_idx += 1

        ttk.Label(form, text="Proveedor:").grid(row=row_idx, column=0, sticky="w", pady=3)
        ComboboxBuscable(form, textvariable=self.v_prov, values=provs, permitir_nuevo=True, width=36).grid(
            row=row_idx, column=1, sticky="ew", padx=6, pady=3
        )
        row_idx += 1

        ttk.Label(form, text="Monto ($):").grid(row=row_idx, column=0, sticky="w", pady=3)
        f_monto = ttk.Frame(form)
        f_monto.grid(row=row_idx, column=1, sticky="w", padx=6, pady=3)
        ttk.Entry(f_monto, textvariable=self.v_monto, width=18).pack(side="left")
        ttk.Button(f_monto, text="×100", width=5, command=lambda: self._multiplicar_monto(100)).pack(
            side="left", padx=(6, 2)
        )
        ttk.Button(f_monto, text="×1000", width=6, command=lambda: self._multiplicar_monto(1000)).pack(
            side="left", padx=2
        )
        row_idx += 1

        ttk.Label(form, text="Tipo Comprobante:").grid(row=row_idx, column=0, sticky="w", pady=3)
        ttk.Combobox(
            form, textvariable=self.v_tipo, values=self.catalogo.tipos_comprobante, width=28
        ).grid(row=row_idx, column=1, sticky="w", padx=6, pady=3)
        row_idx += 1

        ttk.Label(form, text="N° Comprobante:").grid(row=row_idx, column=0, sticky="w", pady=3)
        ttk.Entry(form, textvariable=self.v_nro, width=28).grid(row=row_idx, column=1, sticky="w", padx=6, pady=3)
        row_idx += 1

        ttk.Label(form, text="Categoría Fudo:").grid(row=row_idx, column=0, sticky="w", pady=3)
        ttk.Combobox(form, textvariable=self.v_cat, values=self.catalogo.categorias, width=32).grid(
            row=row_idx, column=1, sticky="w", padx=6, pady=3
        )
        row_idx += 1

        ttk.Label(form, text="Medio de Pago:").grid(row=row_idx, column=0, sticky="w", pady=3)
        ttk.Combobox(form, textvariable=self.v_mp, values=self.catalogo.medios_pago, width=28).grid(
            row=row_idx, column=1, sticky="w", padx=6, pady=3
        )
        row_idx += 1

        ttk.Label(form, text="Caja:").grid(row=row_idx, column=0, sticky="w", pady=3)
        ttk.Combobox(form, textvariable=self.v_caja, values=self.catalogo.cajas, width=28).grid(
            row=row_idx, column=1, sticky="w", padx=6, pady=3
        )
        row_idx += 1

        arts_actuales = self.memoria.listar_articulos_comprobante(
            comp["hash"],
            numero_comprobante=comp.get("numero_norm"),
            archivo=comp.get("archivo"),
            proveedor_id=comp.get("proveedor_id"),
        )
        comentario_inicial = str(comp.get("comentario") or "")
        self._prefijo_comentario, _ = separar_prefijo_comentario(comentario_inicial)

        self.editor_articulos = EditorArticulosTicket(
            form,
            articulos=arts_actuales,
            get_monto_ticket=lambda: parsear_monto_ar(self.v_monto.get()),
            on_cambio=self._on_articulos_cambiados,
            on_aplicar_monto=lambda suma: self.v_monto.set(f"{suma:.2f}"),
            on_importar_comentario=lambda: extraer_articulos_de_comentario(
                self.txt_comentario.get("1.0", "end").strip(),
                monto_total=parsear_monto_ar(self.v_monto.get()) or 0.0,
            ),
            get_sugerencias_articulos=self.memoria.listar_nombres_articulos,
        )
        self.editor_articulos.grid(row=row_idx, column=0, columnspan=2, sticky="ew", pady=(8, 4))
        row_idx += 1

        self.v_sync_comentario = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            form,
            text="Sincronizar comentario automáticamente desde los productos",
            variable=self.v_sync_comentario,
            command=self._on_toggle_sync_comentario,
        ).grid(row=row_idx, column=1, sticky="w", padx=6, pady=(2, 0))
        row_idx += 1

        ttk.Label(form, text="Comentario:").grid(row=row_idx, column=0, sticky="nw", pady=4)
        self.txt_comentario = tk.Text(form, height=3, width=38, font=("Segoe UI", 9), wrap="word")
        self.txt_comentario.insert("1.0", comentario_inicial)
        self.txt_comentario.grid(row=row_idx, column=1, sticky="ew", padx=6, pady=4)
        row_idx += 1

        form.columnconfigure(1, weight=1)

    def _multiplicar_monto(self, factor: int):
        val = parsear_monto_ar(self.v_monto.get())
        if val is not None and val > 0:
            self.v_monto.set(f"{round(val * factor, 2):.2f}")

    def _actualizar_resumen_articulos(self):
        if getattr(self, "editor_articulos", None) is not None:
            self.editor_articulos.actualizar_resumen()

    def _on_articulos_cambiados(self):
        if getattr(self, "v_sync_comentario", None) and self.v_sync_comentario.get():
            self._sincronizar_comentario()

    def _on_toggle_sync_comentario(self):
        if self.v_sync_comentario.get():
            self._sincronizar_comentario()

    def _sincronizar_comentario(self):
        prefijo_actual, _ = separar_prefijo_comentario(self.txt_comentario.get("1.0", "end").strip())
        prefijo = prefijo_actual or self._prefijo_comentario
        nuevo = formatear_comentario_desde_articulos(
            self.editor_articulos.obtener_articulos(),
            razon_social=self.v_prov.get().strip(),
            prefijo=prefijo,
        )
        self.txt_comentario.delete("1.0", "end")
        self.txt_comentario.insert("1.0", nuevo)

    def _bind_scroll(self, widget: tk.Canvas):
        def _scroll(e):
            if getattr(e, "delta", 0):
                step = -1 if e.delta > 0 else 1
                widget.yview_scroll(step, "units")

        self.bind_all("<MouseWheel>", _scroll)

    def _unbind_scroll(self):
        try:
            self.unbind_all("<MouseWheel>")
        except tk.TclError:
            pass

    def _on_destroy(self, event):
        if event.widget is self:
            self._unbind_scroll()

    def _guardar(self):
        f_dt = parsear_fecha(self.v_fecha.get().strip())
        if not f_dt:
            messagebox.showwarning("Fecha inválida", "Ingresá una fecha válida (ej. 14-12-2026).", parent=self)
            return
        m_val = parsear_monto_ar(self.v_monto.get())
        if m_val is None or m_val < 0:
            messagebox.showwarning("Monto inválido", "Ingresá un monto numérico válido.", parent=self)
            return

        prov_n = self.v_prov.get().strip() or "Sin identificar"
        mem_p = self.memoria.buscar_por_nombre(prov_n)
        pid = mem_p["id"] if mem_p else self.comp.get("proveedor_id")

        fecha_str = f_dt.strftime("%d-%m-%Y")
        tipo_val = self.v_tipo.get().strip() or None
        nro_val = self.v_nro.get().strip() or None
        cat_val = self.v_cat.get().strip() or None
        mp_val = self.v_mp.get().strip() or None
        caja_val = self.v_caja.get().strip() or None
        comentario_val = self.txt_comentario.get("1.0", "end").strip()
        arts_editados = self.editor_articulos.obtener_articulos()

        self.memoria.actualizar_comprobante(
            self.comp["hash"],
            fecha=fecha_str,
            monto=m_val,
            proveedor_nombre=prov_n,
            proveedor_id=pid,
            tipo=tipo_val,
            numero_norm=nro_val,
            categoria=cat_val,
            medio_pago=mp_val,
            caja=caja_val,
            comentario=comentario_val or None,
            fecha_origen="editada_historial",
            rotacion_grados=self.visor.angulo if self.visor.tiene_imagen else self.comp.get("rotacion_grados"),
        )
        self.memoria.reemplazar_articulos_de_comprobante(
            self.comp["hash"],
            fecha=fecha_str,
            proveedor_id=pid,
            proveedor_nombre=prov_n,
            articulos=arts_editados,
            tipo_comprobante=tipo_val,
            numero_comprobante=nro_val,
            archivo=self.comp.get("archivo"),
        )

        self.guardado = True
        self.fecha_guardada = f_dt
        self.destroy()
        if self.on_guardado:
            self.on_guardado(f_dt)


class TabHistorialCalendario(ttk.Frame):
    """Pestaña de Calendario mensual de cobertura, francos e historial editable."""

    def __init__(
        self,
        parent: tk.Misc,
        memoria: Memoria,
        catalogo: CatalogoFudo,
        base_dir: Path,
        fudo_api: Optional[ClienteFudoAPI] = None,
        on_historial_cambiado: Optional[Callable[[], None]] = None,
    ):
        super().__init__(parent)
        self.memoria = memoria
        self.catalogo = catalogo
        self.base_dir = Path(base_dir)
        self.fudo_api = fudo_api
        self.on_historial_cambiado = on_historial_cambiado

        hoy = date.today()
        self._anio = hoy.year
        self._mes = hoy.month
        self._fecha_sel: date = hoy
        self._ver_todo_mes = tk.BooleanVar(value=False)

        self._celdas_cal: List[Dict[str, Any]] = []
        self._comps_actuales: List[Dict[str, Any]] = []
        self._map_prov_display_a_real: Dict[str, str] = {}

        self._construir_ui()
        self.refrescar()

    def _construir_ui(self):
        # 1. Barra superior de navegación y filtros
        top = ttk.LabelFrame(self, text=" Navegación Mensual y Filtro por Proveedor ", padding=8)
        top.pack(fill="x", padx=10, pady=(8, 4))

        ttk.Button(top, text="◀ Mes Ant.", width=10, command=lambda: self._mover_mes(-1)).pack(side="left", padx=2)
        self.lbl_mes = ttk.Label(top, text="", font=("Segoe UI", 11, "bold"), width=18, anchor="center")
        self.lbl_mes.pack(side="left", padx=4)
        ttk.Button(top, text="Mes Sig. ▶", width=10, command=lambda: self._mover_mes(1)).pack(side="left", padx=2)
        ttk.Button(top, text="Hoy", width=6, command=self._ir_hoy).pack(side="left", padx=(4, 12))

        ttk.Label(top, text="Proveedor:").pack(side="left", padx=(0, 4))
        self.var_filtro_prov = tk.StringVar(value="Todos los proveedores")
        self.combo_prov = ComboboxBuscable(
            top,
            textvariable=self.var_filtro_prov,
            permitir_nuevo=False,
            valor_vacio_default="Todos los proveedores",
            width=32,
        )
        self.combo_prov.pack(side="left", padx=4)
        self.combo_prov.bind("<<ComboboxSelected>>", lambda _e: self.refrescar())

        ttk.Button(top, text="🔄 Refrescar", command=self.refrescar).pack(side="left", padx=6)
        ttk.Button(top, text="📥 Exportar Excel Fudo", style="Primary.TButton", command=self._exportar_excel_mes).pack(side="right", padx=4)
        self.btn_verificar_fudo = ttk.Button(
            top,
            text="🔍 Verificar en Fudo",
            style="Action.TButton",
            command=self._verificar_faltantes_fudo,
        )
        self.btn_verificar_fudo.pack(side="right", padx=4)

        # 2. Resumen de cobertura del mes
        self.lbl_resumen_mes = tk.Label(self, text="", bg="#F8F9F9", fg="#1B4F72", font=("Segoe UI", 9, "bold"), anchor="w")
        self.lbl_resumen_mes.pack(fill="x", padx=12, pady=(2, 4))

        # 3. Panel dividido: Calendario izquierda | Comprobantes derecha
        paned = ttk.PanedWindow(self, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=10, pady=4)

        frame_cal_cont = ttk.LabelFrame(paned, text=" Calendario de Cobertura y Francos ", padding=8)
        paned.add(frame_cal_cont, weight=5)
        self._construir_calendario(frame_cal_cont)

        frame_det = ttk.LabelFrame(paned, text=" Comprobantes del Día / Mes ", padding=8)
        paned.add(frame_det, weight=6)
        self._construir_tabla_comprobantes(frame_det)

    def _construir_calendario(self, parent: ttk.LabelFrame):
        # Leyenda
        ley = ttk.Frame(parent)
        ley.pack(fill="x", pady=(0, 6))
        for color, txt in (
            ("#D4EFDF", "Cubierto"),
            ("#D6EAF8", "Franco / Fudo"),
            ("#FCF3CF", "Hueco sin cargar"),
            ("#F2F3F4", "Sin actividad"),
        ):
            swatch = tk.Label(ley, text="   ", bg=color, relief="solid", borderwidth=1)
            swatch.pack(side="left", padx=(0, 3))
            ttk.Label(ley, text=txt, font=("Segoe UI", 8)).pack(side="left", padx=(0, 10))

        grid_f = ttk.Frame(parent)
        grid_f.pack(fill="both", expand=True)

        for col, d_nom in enumerate(_DIAS_CORTOS_ES):
            ttk.Label(grid_f, text=d_nom, font=("Segoe UI", 9, "bold"), anchor="center").grid(
                row=0, column=col, sticky="ew", padx=2, pady=2
            )
            grid_f.columnconfigure(col, weight=1, uniform="calcol")

        self._celdas_cal = []
        for fila in range(1, 7):
            grid_f.rowconfigure(fila, weight=1, uniform="calrow")
            for col in range(7):
                btn = tk.Button(
                    grid_f,
                    text="",
                    font=("Segoe UI", 8),
                    relief="groove",
                    borderwidth=1,
                    bg="#F2F3F4",
                    fg="#2C3E50",
                    justify="center",
                    wraplength=88,
                )
                btn.grid(row=fila, column=col, sticky="nsew", padx=2, pady=2)
                self._celdas_cal.append({"btn": btn, "fecha": None})

        # Controles de Franco / Excepción sobre el día seleccionado
        exc_f = ttk.LabelFrame(parent, text=" Excepción del Día Seleccionado ", padding=6)
        exc_f.pack(fill="x", pady=(8, 0))

        self.lbl_dia_sel = ttk.Label(exc_f, text="", font=("Segoe UI", 9, "bold"))
        self.lbl_dia_sel.pack(anchor="w", pady=(0, 4))

        row_e = ttk.Frame(exc_f)
        row_e.pack(fill="x")
        self.var_tipo_exc = tk.StringVar(value="franco")
        ttk.Combobox(
            row_e,
            textvariable=self.var_tipo_exc,
            values=[t[0] for t in _TIPOS_EXCEPCION],
            state="readonly",
            width=14,
        ).pack(side="left", padx=(0, 4))

        self.var_nota_exc = tk.StringVar()
        ttk.Entry(row_e, textvariable=self.var_nota_exc, width=22).pack(side="left", fill="x", expand=True, padx=4)

        self.btn_toggle_exc = ttk.Button(row_e, text="📌 Marcar Franco", command=self._toggle_excepcion_dia)
        self.btn_toggle_exc.pack(side="right", padx=2)

    def _construir_tabla_comprobantes(self, parent: ttk.LabelFrame):
        bar = ttk.Frame(parent)
        bar.pack(fill="x", pady=(0, 4))
        self.lbl_titulo_lista = ttk.Label(bar, text="Comprobantes", font=("Segoe UI", 9, "bold"))
        self.lbl_titulo_lista.pack(side="left")

        ttk.Checkbutton(
            bar,
            text="Ver todo el mes",
            variable=self._ver_todo_mes,
            command=self._cargar_lista_comprobantes,
        ).pack(side="right")

        cont_t = ttk.Frame(parent)
        cont_t.pack(fill="both", expand=True)

        cols = ("fecha", "proveedor", "comprobante", "monto", "origen", "archivo")
        self.tree_comp = ttk.Treeview(cont_t, columns=cols, show="headings", selectmode="browse")
        for c, tit, w, anc in (
            ("fecha", "Fecha", 85, "center"),
            ("proveedor", "Proveedor", 150, "w"),
            ("comprobante", "Tipo / Nro", 125, "w"),
            ("monto", "Monto", 90, "e"),
            ("origen", "Origen Fecha", 105, "center"),
            ("archivo", "Archivo", 150, "w"),
        ):
            self.tree_comp.heading(c, text=tit)
            self.tree_comp.column(c, width=w, anchor=anc)

        sy = ttk.Scrollbar(cont_t, orient="vertical", command=self.tree_comp.yview)
        self.tree_comp.configure(yscrollcommand=sy.set)
        self.tree_comp.pack(side="left", fill="both", expand=True)
        sy.pack(side="right", fill="y")
        self.tree_comp.bind("<Double-1>", self._on_doble_clic_comp)

        btns = ttk.Frame(parent)
        btns.pack(fill="x", pady=(6, 0))
        ttk.Button(btns, text="✏️ Editar Comprobante...", command=self._editar_seleccionado).pack(side="left", padx=2)
        ttk.Button(btns, text="🖼 Abrir Archivo", command=self._abrir_archivo_seleccionado).pack(side="left", padx=2)
        ttk.Button(btns, text="🗑 Eliminar", command=self._eliminar_seleccionado).pack(side="right", padx=2)

    def _mover_mes(self, delta: int):
        m = self._mes + delta
        y = self._anio
        if m < 1:
            m = 12
            y -= 1
        elif m > 12:
            m = 1
            y += 1
        self._anio, self._mes = y, m
        ultimo_dia = calendar.monthrange(y, m)[1]
        self._fecha_sel = date(y, m, min(self._fecha_sel.day, ultimo_dia))
        self.refrescar()

    def _ir_hoy(self):
        hoy = date.today()
        self._anio, self._mes = hoy.year, hoy.month
        self._fecha_sel = hoy
        self.refrescar()

    def _proveedor_filtrado_real(self) -> Optional[str]:
        sel = self.var_filtro_prov.get()
        if not sel or sel == "Todos los proveedores":
            return None
        return self._map_prov_display_a_real.get(sel, sel)

    def refrescar(self):
        # Actualizar lista de proveedores con indicador de frecuencia
        provs_mem = self.memoria.listar_proveedores_memoria()
        self._map_prov_display_a_real = {}
        opciones = ["Todos los proveedores"]
        vistos = set()

        for p in provs_mem:
            nom = (p.get("proveedor_fudo") or p.get("razon_social") or "").strip()
            if not nom or nom == "Sin identificar" or nom in vistos:
                continue
            vistos.add(nom)
            frec = (p.get("frecuencia_esperada") or "ninguna").lower()
            disp = f"{nom} [{frec}]" if frec != "ninguna" else nom
            self._map_prov_display_a_real[disp] = nom
            opciones.append(disp)

        for comp_p in self.memoria.listar_proveedores_con_articulos():
            if comp_p and comp_p != "Sin identificar" and comp_p not in vistos:
                vistos.add(comp_p)
                self._map_prov_display_a_real[comp_p] = comp_p
                opciones.append(comp_p)

        actual = self.var_filtro_prov.get()
        self.combo_prov["values"] = opciones
        if actual not in opciones:
            self.var_filtro_prov.set("Todos los proveedores")

        self.lbl_mes.config(text=f"{_MESES_ES[self._mes]} {self._anio}")

        primer_dia = date(self._anio, self._mes, 1)
        ultimo_dia = date(self._anio, self._mes, calendar.monthrange(self._anio, self._mes)[1])
        hoy = date.today()

        prov_real = self._proveedor_filtrado_real()
        cubiertas_map = self.memoria.fechas_cubiertas(
            desde_iso=primer_dia.isoformat(),
            hasta_iso=ultimo_dia.isoformat(),
            proveedor_nombre=prov_real,
        )
        excepciones_raw = self.memoria.listar_dias_excepcion(primer_dia.isoformat(), ultimo_dia.isoformat())
        excepciones_dt = {parsear_fecha(k): v["tipo"] for k, v in excepciones_raw.items() if parsear_fecha(k)}

        # Rango activo para analizar huecos del mes
        fechas_cub_dt = [parsear_fecha(k) for k in cubiertas_map.keys() if parsear_fecha(k)]
        if fechas_cub_dt:
            rango_desde = min(fechas_cub_dt)
            rango_hasta = min(hoy, ultimo_dia) if (self._anio == hoy.year and self._mes == hoy.month) else max(fechas_cub_dt)
            res_corr = analizar_correlatividad(fechas_cub_dt, excepciones_dt, rango_desde, max(rango_desde, rango_hasta))
            huecos_set = set(res_corr.huecos)
            total_monto_mes = sum(v["monto_total"] for v in cubiertas_map.values())
            total_tk_mes = sum(v["cantidad"] for v in cubiertas_map.values())
            self.lbl_resumen_mes.config(
                text=f"{prov_real or 'Todos'}: {total_tk_mes} comprobantes (${total_monto_mes:,.2f}) | "
                     f"{len(res_corr.dias_cubiertos)} días cubiertos | {len(excepciones_dt)} francos/excepciones | "
                     f"{len(huecos_set)} huecos detectados ({res_corr.cobertura_pct:.0f}% cobertura)"
            )
        else:
            huecos_set = set()
            self.lbl_resumen_mes.config(
                text=f"{prov_real or 'Todos'}: sin comprobantes en {_MESES_ES[self._mes]} {self._anio} | "
                     f"{len(excepciones_dt)} francos/excepciones marcados"
            )

        # Pintar grilla 7x6
        offset_inicio = primer_dia.weekday()  # 0=Lun
        total_dias = calendar.monthrange(self._anio, self._mes)[1]

        for idx, celda in enumerate(self._celdas_cal):
            btn = celda["btn"]
            dia_num = idx - offset_inicio + 1
            if 1 <= dia_num <= total_dias:
                dt = date(self._anio, self._mes, dia_num)
                iso = dt.isoformat()
                celda["fecha"] = dt
                info_cub = cubiertas_map.get(iso)
                info_exc = excepciones_raw.get(iso)

                lineas = [str(dia_num)]
                bg = "#F2F3F4"
                fg = "#2C3E50"
                if info_cub:
                    bg = "#D4EFDF"
                    fg = "#145A32"
                    lineas.append(f"{info_cub['cantidad']} tk")
                    lineas.append(f"${info_cub['monto_total']:,.0f}")
                elif info_exc:
                    bg = "#D6EAF8"
                    fg = "#1B4F72"
                    lineas.append(info_exc["tipo"][:9])
                elif dt in huecos_set:
                    bg = "#FCF3CF"
                    fg = "#7D6608"
                    lineas.append("HUECO")

                borde = 3 if dt == self._fecha_sel else 1
                relief = "solid" if dt == self._fecha_sel else "groove"
                btn.config(
                    text="\n".join(lineas),
                    bg=bg,
                    fg=fg,
                    borderwidth=borde,
                    relief=relief,
                    state="normal",
                    command=lambda d=dt: self._seleccionar_dia(d),
                )
            else:
                celda["fecha"] = None
                btn.config(text="", bg="#F8F9F9", relief="flat", borderwidth=0, state="disabled", command=lambda: None)

        self._actualizar_panel_excepcion()
        self._cargar_lista_comprobantes()

    def _seleccionar_dia(self, dt: date):
        self._fecha_sel = dt
        self._ver_todo_mes.set(False)
        self.refrescar()

    def _actualizar_panel_excepcion(self):
        iso = self._fecha_sel.isoformat()
        excs = self.memoria.listar_dias_excepcion(iso, iso)
        info = excs.get(iso)
        dia_nom = _DIAS_CORTOS_ES[self._fecha_sel.weekday()]
        if info:
            self.lbl_dia_sel.config(text=f"{self._fecha_sel.strftime('%d-%m-%Y')} ({dia_nom}) — Marcado como: {info['tipo']}")
            self.var_tipo_exc.set(info.get("tipo") or "franco")
            self.var_nota_exc.set(info.get("nota") or "")
            self.btn_toggle_exc.config(text="✖ Quitar Marca")
        else:
            self.lbl_dia_sel.config(text=f"{self._fecha_sel.strftime('%d-%m-%Y')} ({dia_nom}) — Día laboral normal")
            self.var_nota_exc.set("")
            self.btn_toggle_exc.config(text="📌 Marcar Franco / Excepción")

    def _toggle_excepcion_dia(self):
        iso = self._fecha_sel.isoformat()
        excs = self.memoria.listar_dias_excepcion(iso, iso)
        if iso in excs:
            self.memoria.quitar_dia_excepcion(iso)
        else:
            self.memoria.marcar_dia_excepcion(
                iso,
                tipo=self.var_tipo_exc.get() or "franco",
                nota=self.var_nota_exc.get().strip(),
            )
        self.refrescar()

    def _cargar_lista_comprobantes(self):
        for it in self.tree_comp.get_children():
            self.tree_comp.delete(it)

        prov_real = self._proveedor_filtrado_real()
        if self._ver_todo_mes.get():
            desde = date(self._anio, self._mes, 1).isoformat()
            hasta = date(self._anio, self._mes, calendar.monthrange(self._anio, self._mes)[1]).isoformat()
            self.lbl_titulo_lista.config(text=f"Comprobantes de {_MESES_ES[self._mes]} {self._anio}")
        else:
            desde = hasta = self._fecha_sel.isoformat()
            self.lbl_titulo_lista.config(text=f"Comprobantes del {self._fecha_sel.strftime('%d-%m-%Y')}")

        self._comps_actuales = self.memoria.listar_comprobantes(
            desde_iso=desde,
            hasta_iso=hasta,
            proveedor_nombre=prov_real,
            limite=500,
        )
        for comp in self._comps_actuales:
            comp_txt = f"{comp.get('tipo') or ''} {comp.get('numero_norm') or ''}".strip() or "-"
            monto = float(comp.get("monto") or 0.0)
            self.tree_comp.insert(
                "",
                "end",
                iid=comp["hash"],
                values=(
                    formatear_fecha_fudo(comp.get("fecha_iso") or comp.get("fecha") or ""),
                    comp.get("proveedor_display") or "Sin identificar",
                    comp_txt,
                    f"${monto:,.2f}",
                    comp.get("fecha_origen") or "impresa",
                    comp.get("archivo") or "-",
                ),
            )

    def _obtener_seleccionado(self) -> Optional[Dict[str, Any]]:
        sel = self.tree_comp.selection()
        if not sel:
            messagebox.showinfo("Aviso", "Seleccioná un comprobante de la lista.", parent=self)
            return None
        h = sel[0]
        return next((c for c in self._comps_actuales if c["hash"] == h), None)

    def _resolver_ruta_archivo(self, nombre: Optional[str]) -> Optional[Path]:
        if not nombre:
            return None
        for carpeta in (self.base_dir / "procesados", self.base_dir / "input_tickets", self.base_dir):
            cand = carpeta / nombre
            if cand.exists():
                return cand
        return None

    def _on_doble_clic_comp(self, event):
        if self.tree_comp.identify_region(event.x, event.y) in ("cell", "tree"):
            self._editar_seleccionado()

    def _editar_seleccionado(self):
        comp = self._obtener_seleccionado()
        if not comp:
            return

        ruta_arch = self._resolver_ruta_archivo(comp.get("archivo"))

        def _on_guardado(f_dt: date):
            self._fecha_sel = f_dt
            self._anio, self._mes = f_dt.year, f_dt.month
            self.refrescar()
            if self.on_historial_cambiado:
                self.on_historial_cambiado()

        dlg = DialogoEditarComprobante(
            self,
            comp,
            memoria=self.memoria,
            catalogo=self.catalogo,
            ruta_archivo=ruta_arch,
            on_guardado=_on_guardado,
        )
        self.wait_window(dlg)

    def _abrir_archivo_seleccionado(self):
        comp = self._obtener_seleccionado()
        if not comp or not comp.get("archivo"):
            return
        nombre = comp["archivo"]
        cand = self._resolver_ruta_archivo(nombre)
        if cand is not None:
            os.startfile(cand)
            return
        messagebox.showinfo("Archivo no encontrado", f"No se encontró '{nombre}' en procesados/ ni input_tickets/.", parent=self)

    def _eliminar_seleccionado(self):
        comp = self._obtener_seleccionado()
        if not comp:
            return
        ok = messagebox.askyesno(
            "Eliminar comprobante",
            f"¿Eliminar '{comp.get('archivo')}' ({comp.get('proveedor_display')}, ${float(comp.get('monto') or 0):,.2f}) "
            "del historial y de los artículos de precios?",
            parent=self,
        )
        if not ok:
            return
        self.memoria.eliminar_comprobante(comp["hash"])
        self.refrescar()
        if self.on_historial_cambiado:
            self.on_historial_cambiado()

    @staticmethod
    def _comprobantes_a_filas_excel(comps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        filas_gastos = []
        for c in reversed(comps):
            f_fudo = formatear_fecha_fudo(c.get("fecha_iso") or c.get("fecha") or "")
            filas_gastos.append({
                "fecha": f_fudo,
                "monto": float(c.get("monto") or 0.0),
                "proveedor": c.get("proveedor_display") or "Sin identificar",
                "categoria": c.get("categoria") or "Compras y proveedores",
                "comentario": c.get("comentario") or "",
                "tipo_comprobante": c.get("tipo") or "Factura B",
                "numero_comprobante": c.get("numero_norm") or "",
                "medio_pago": c.get("medio_pago") or "Efectivo",
                "caja": c.get("caja") or "",
                "fecha_pago": f_fudo,
                "fecha_vencimiento": None,
            })
        return filas_gastos

    def _exportar_excel_mes(self):
        desde = date(self._anio, self._mes, 1).isoformat()
        hasta = date(self._anio, self._mes, calendar.monthrange(self._anio, self._mes)[1]).isoformat()
        prov_real = self._proveedor_filtrado_real()
        comps = self.memoria.listar_comprobantes(desde_iso=desde, hasta_iso=hasta, proveedor_nombre=prov_real, limite=5000)
        if not comps:
            messagebox.showinfo("Sin datos", "No hay comprobantes en este mes/filtro para exportar.", parent=self)
            return

        filas_gastos = self._comprobantes_a_filas_excel(comps)
        dir_out = self.base_dir / "output_fudo"
        dir_out.mkdir(parents=True, exist_ok=True)
        destino = dir_out / f"Gastos_Historial_{self._anio}{self._mes:02d}_{datetime.now().strftime('%H%M%S')}.xlsx"
        gestor = GestorExcel(template_path=self.base_dir / "Plantilla-Gastos.xlsx", catalogo=self.catalogo)
        wb = gestor.crear_workbook(destino)
        gestor.escribir_lote(wb, filas_gastos, [])
        wb.save(destino)
        wb.close()

        if messagebox.askyesno("Excel exportado", f"Archivo generado:\n{destino.name}\n\n¿Deseás abrirlo ahora?", parent=self):
            os.startfile(destino)

    def _verificar_faltantes_fudo(self):
        if self.fudo_api is None or not self.fudo_api.esta_configurado:
            messagebox.showwarning(
                "Fudo API no configurada",
                "Configurá tus credenciales en '🔌 Conexión Fudo API' (o activá Modo Mock) para verificar qué comprobantes faltan subir.",
                parent=self,
            )
            return

        desde = date(self._anio, self._mes, 1).isoformat()
        hasta = date(self._anio, self._mes, calendar.monthrange(self._anio, self._mes)[1]).isoformat()
        prov_real = self._proveedor_filtrado_real()
        locales = self.memoria.listar_comprobantes(
            desde_iso=desde, hasta_iso=hasta, proveedor_nombre=prov_real, limite=5000
        )
        if not locales:
            messagebox.showinfo("Sin datos", "No hay comprobantes locales en este mes/filtro para comparar.", parent=self)
            return

        self.btn_verificar_fudo.configure(state="disabled")

        def _worker():
            try:
                gastos_fudo = self.fudo_api.listar_gastos(desde_iso=desde, hasta_iso=hasta)
                res = conciliar_comprobantes_con_fudo(locales, gastos_fudo)
                diag = dict(getattr(self.fudo_api, "ultimo_diag_gastos", {}) or {})
                self.after(0, self._mostrar_dialogo_faltantes_fudo, res, desde, hasta, gastos_fudo, diag)
            except Exception as exc:
                self.after(
                    0,
                    messagebox.showerror,
                    "Error al consultar Fudo",
                    f"No se pudieron consultar los gastos en Fudo API:\n\n{exc}",
                )
            finally:
                self.after(0, lambda: self.btn_verificar_fudo.configure(state="normal"))

        threading.Thread(target=_worker, daemon=True).start()

    def _mostrar_dialogo_faltantes_fudo(
        self,
        res: Dict[str, Any],
        desde: str,
        hasta: str,
        gastos_fudo: Optional[List[Any]] = None,
        diag: Optional[Dict[str, Any]] = None,
    ):
        import json

        faltantes = res["faltantes"]
        posibles_escala = list(res.get("posibles_escala") or [])
        coincidentes = list(res["coincidentes"])
        solo_fudo = res["solo_en_fudo"]
        total_fudo = len(coincidentes) + len(posibles_escala) + len(solo_fudo)
        lista_fudo = list(gastos_fudo) if gastos_fudo is not None else list(solo_fudo)
        info_diag = diag or {}
        es_mock = bool(self.fudo_api and self.fudo_api.mock_mode)

        dlg = tk.Toplevel(self)
        dlg.title(f"Conciliación con Fudo ({desde} al {hasta})")
        dlg.geometry("1020x600")
        dlg.transient(self.winfo_toplevel())
        dlg.grab_set()

        header = ttk.Frame(dlg, padding=(10, 10, 10, 4))
        header.pack(fill="x")
        modo_txt = "  [MODO MOCK]" if es_mock else ""
        lbl_header = ttk.Label(
            header,
            text=(
                f"Gastos leídos de Fudo: {total_fudo}{modo_txt}   |   "
                f"Coincidentes: {len(coincidentes)}   |   "
                f"Posible escala: {len(posibles_escala)}   |   "
                f"Faltantes: {len(faltantes)}   |   "
                f"Solo en Fudo: {len(solo_fudo)}"
            ),
            font=("Segoe UI", 10, "bold"),
        )
        lbl_header.pack(side="left")

        con_fecha = info_diag.get("con_fecha", sum(1 for g in lista_fudo if getattr(g, "fecha_iso", "")))
        con_monto = info_diag.get("con_monto", sum(1 for g in lista_fudo if float(getattr(g, "monto", 0.0) or 0.0) > 0))
        con_prov = info_diag.get("con_proveedor", sum(1 for g in lista_fudo if getattr(g, "proveedor_nombre", "")))
        con_nro = info_diag.get("con_numero", sum(1 for g in lista_fudo if getattr(g, "numero_comprobante", "")))
        diag_color = "#C0392B" if (total_fudo > 0 and con_fecha == 0 and con_monto == 0) else "#566573"
        diag_txt = (
            f"Diagnóstico Fudo — Con fecha: {con_fecha}/{total_fudo}   |   "
            f"Con monto > 0: {con_monto}/{total_fudo}   |   "
            f"Con proveedor: {con_prov}/{total_fudo}   |   "
            f"Con nro: {con_nro}/{total_fudo}"
        )
        tk.Label(
            dlg,
            text=diag_txt,
            fg=diag_color,
            bg="#F8F9F9",
            font=("Segoe UI", 8),
            anchor="w",
            padx=12,
        ).pack(fill="x", pady=(0, 4))

        nb = ttk.Notebook(dlg)
        nb.pack(fill="both", expand=True, padx=10, pady=(0, 8))

        # --- Tab 1: Faltantes en Fudo ---
        tab_falt = ttk.Frame(nb, padding=6)
        nb.add(tab_falt, text=f"Faltantes en Fudo ({len(faltantes)})")
        cols = ("fecha", "proveedor", "numero", "monto", "archivo")
        tree = ttk.Treeview(tab_falt, columns=cols, show="headings", height=14)
        for col, txt, w, anc in (
            ("fecha", "Fecha", 100, "center"),
            ("proveedor", "Proveedor", 230, "w"),
            ("numero", "Comprobante", 140, "center"),
            ("monto", "Monto", 120, "e"),
            ("archivo", "Archivo", 280, "w"),
        ):
            tree.heading(col, text=txt)
            tree.column(col, width=w, anchor=anc)
        scroll = ttk.Scrollbar(tab_falt, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        for c in faltantes:
            tree.insert(
                "",
                "end",
                values=(
                    c.get("fecha_iso") or c.get("fecha") or "",
                    c.get("proveedor_display") or "Sin identificar",
                    c.get("numero_norm") or "",
                    f"${float(c.get('monto') or 0.0):,.2f}",
                    c.get("archivo") or "",
                ),
            )

        # --- Tab 2: Posible diferencia de escala (×10 / ×100 / ×1000) ---
        tab_escala = ttk.Frame(nb, padding=6)
        nb.add(tab_escala, text=f"Posible escala ({len(posibles_escala)})")
        top_esc = ttk.Frame(tab_escala)
        top_esc.pack(fill="x", pady=(0, 6))
        ttk.Label(
            top_esc,
            text="Comprobantes con mismo proveedor/número y fecha cuyo monto difiere por ×10 / ×100 / ×1000:",
            foreground="#7D6608",
        ).pack(side="left")

        frame_esc_tbl = ttk.Frame(tab_escala)
        frame_esc_tbl.pack(fill="both", expand=True)
        cols_e = ("fecha", "proveedor", "monto_local", "monto_fudo", "factor", "fudo_id", "archivo")
        tree_e = ttk.Treeview(frame_esc_tbl, columns=cols_e, show="headings", height=12)
        for col, txt, w, anc in (
            ("fecha", "Fecha", 95, "center"),
            ("proveedor", "Proveedor", 200, "w"),
            ("monto_local", "Monto local", 110, "e"),
            ("monto_fudo", "Monto Fudo", 115, "e"),
            ("factor", "Factor", 90, "center"),
            ("fudo_id", "ID Fudo", 75, "center"),
            ("archivo", "Archivo", 220, "w"),
        ):
            tree_e.heading(col, text=txt)
            tree_e.column(col, width=w, anchor=anc)
        scroll_e = ttk.Scrollbar(frame_esc_tbl, orient="vertical", command=tree_e.yview)
        tree_e.configure(yscrollcommand=scroll_e.set)
        tree_e.pack(side="left", fill="both", expand=True)
        scroll_e.pack(side="right", fill="y")

        mapa_escala: Dict[str, Dict[str, Any]] = {}
        for idx_e, item in enumerate(posibles_escala):
            loc = item["local"]
            fg = item["fudo"]
            fac = float(item["factor"])
            fac_txt = f"×{int(fac)}" if fac >= 1 else f"÷{int(round(1.0 / fac))}"
            iid = f"esc_{idx_e}"
            mapa_escala[iid] = item
            tree_e.insert(
                "",
                "end",
                iid=iid,
                values=(
                    loc.get("fecha_iso") or loc.get("fecha") or "",
                    loc.get("proveedor_display") or "Sin identificar",
                    f"${float(loc.get('monto') or 0.0):,.2f}",
                    f"${float(getattr(fg, 'monto', 0.0) or 0.0):,.2f}",
                    fac_txt,
                    getattr(fg, "fudo_id", "") or "",
                    loc.get("archivo") or "",
                ),
            )

        esc_btns = ttk.Frame(tab_escala)
        esc_btns.pack(fill="x", pady=(6, 0))

        def _actualizar_contadores_escala():
            lbl_header.config(
                text=(
                    f"Gastos leídos de Fudo: {total_fudo}{modo_txt}   |   "
                    f"Coincidentes: {len(coincidentes)}   |   "
                    f"Posible escala: {len(mapa_escala)}   |   "
                    f"Faltantes: {len(faltantes)}   |   "
                    f"Solo en Fudo: {len(solo_fudo)}"
                )
            )
            nb.tab(tab_escala, text=f"Posible escala ({len(mapa_escala)})")
            nb.tab(tab_ok, text=f"Coincidentes ({len(coincidentes)})")
            hay_pend = bool(mapa_escala)
            btn_corr_sel.configure(state="normal" if hay_pend else "disabled")
            btn_corr_todos.configure(
                text=f"🛠 Corregir todos ({len(mapa_escala)})",
                state="normal" if hay_pend else "disabled",
            )

        def _aplicar_correccion_items(iids: List[str]):
            corregidos = 0
            for iid in iids:
                item = mapa_escala.get(iid)
                if not item:
                    continue
                loc = item["local"]
                fg = item["fudo"]
                h = str(loc.get("hash") or "").strip()
                loc_m = float(loc.get("monto") or 0.0)
                fg_m = float(getattr(fg, "monto", 0.0) or 0.0)
                if not h or loc_m <= 0 or fg_m <= 0:
                    continue
                fac = float(item["factor"])
                fac_real = fac if abs(loc_m * fac - fg_m) <= 0.01 else (fg_m / loc_m)
                if self.memoria.escalar_comprobante(h, fac_real, escalar_articulos=True):
                    corregidos += 1
                    mapa_escala.pop(iid, None)
                    if tree_e.exists(iid):
                        tree_e.delete(iid)
                    coincidentes.append({
                        "local": {**loc, "monto": round(fg_m, 2)},
                        "fudo": fg,
                        "motivo": f"escala corregida ({item.get('motivo', '')})",
                    })
                    tree_ok.insert(
                        "",
                        "end",
                        values=(
                            loc.get("fecha_iso") or loc.get("fecha") or "",
                            loc.get("proveedor_display") or "Sin identificar",
                            f"${fg_m:,.2f}",
                            f"escala corregida ({item.get('motivo', '')})",
                            getattr(fg, "fudo_id", "") or "",
                        ),
                    )
            if corregidos:
                _actualizar_contadores_escala()
                self.refrescar()
                if self.on_historial_cambiado:
                    self.on_historial_cambiado()
                messagebox.showinfo(
                    "Montos corregidos",
                    f"Se actualizaron {corregidos} comprobante(s) en memoria.db (incluyendo sus artículos).",
                    parent=dlg,
                )

        def _corregir_seleccionado():
            sel = list(tree_e.selection())
            if not sel:
                messagebox.showinfo("Seleccioná una fila", "Elegí un comprobante de la tabla para corregir.", parent=dlg)
                return
            item = mapa_escala.get(sel[0])
            if not item:
                return
            loc = item["local"]
            fg = item["fudo"]
            ok = messagebox.askyesno(
                "Corregir monto local",
                f"¿Actualizar el monto local de '{loc.get('proveedor_display')}' ({loc.get('fecha_iso') or loc.get('fecha')})?\n\n"
                f"  • Monto actual: ${float(loc.get('monto') or 0.0):,.2f}\n"
                f"  • Monto Fudo:   ${float(getattr(fg, 'monto', 0.0) or 0.0):,.2f}\n\n"
                "También se escalarán los precios e importes de sus artículos.",
                parent=dlg,
            )
            if ok:
                _aplicar_correccion_items(sel)

        def _corregir_todos():
            if not mapa_escala:
                return
            ok = messagebox.askyesno(
                "Corregir todos los montos",
                f"¿Actualizar los {len(mapa_escala)} comprobante(s) locales con el monto real de Fudo?\n\n"
                "También se escalarán los precios e importes de sus artículos en memoria.db.",
                parent=dlg,
            )
            if ok:
                _aplicar_correccion_items(list(mapa_escala.keys()))

        btn_corr_sel = ttk.Button(
            esc_btns,
            text="🛠 Corregir seleccionado (usar monto Fudo)",
            style="Action.TButton",
            command=_corregir_seleccionado,
            state="normal" if posibles_escala else "disabled",
        )
        btn_corr_sel.pack(side="left")
        btn_corr_todos = ttk.Button(
            esc_btns,
            text=f"🛠 Corregir todos ({len(posibles_escala)})",
            style="Primary.TButton",
            command=_corregir_todos,
            state="normal" if posibles_escala else "disabled",
        )
        btn_corr_todos.pack(side="left", padx=8)

        # --- Tab 3: Leídos de Fudo ---
        tab_fudo = ttk.Frame(nb, padding=6)
        nb.add(tab_fudo, text=f"Leídos de Fudo ({len(lista_fudo)})")
        cols_f = ("fecha", "proveedor", "numero", "monto", "id", "desc")
        tree_f = ttk.Treeview(tab_fudo, columns=cols_f, show="headings", height=14)
        for col, txt, w, anc in (
            ("fecha", "Fecha", 95, "center"),
            ("proveedor", "Proveedor", 200, "w"),
            ("numero", "Comprobante", 125, "center"),
            ("monto", "Monto", 110, "e"),
            ("id", "ID Fudo", 75, "center"),
            ("desc", "Descripción", 270, "w"),
        ):
            tree_f.heading(col, text=txt)
            tree_f.column(col, width=w, anchor=anc)
        scroll_f = ttk.Scrollbar(tab_fudo, orient="vertical", command=tree_f.yview)
        tree_f.configure(yscrollcommand=scroll_f.set)
        tree_f.pack(side="left", fill="both", expand=True)
        scroll_f.pack(side="right", fill="y")
        for g in sorted(lista_fudo, key=lambda x: getattr(x, "fecha_iso", ""), reverse=True):
            tree_f.insert(
                "",
                "end",
                values=(
                    getattr(g, "fecha_iso", "") or "(vacía)",
                    getattr(g, "proveedor_nombre", "") or (f"ID:{g.proveedor_id}" if getattr(g, "proveedor_id", None) else "(vacío)"),
                    getattr(g, "numero_comprobante", "") or "",
                    f"${float(getattr(g, 'monto', 0.0) or 0.0):,.2f}",
                    getattr(g, "fudo_id", "") or "",
                    (getattr(g, "descripcion", "") or "")[:90],
                ),
            )

        # --- Tab 3: Coincidentes ---
        tab_ok = ttk.Frame(nb, padding=6)
        nb.add(tab_ok, text=f"Coincidentes ({len(coincidentes)})")
        cols_ok = ("fecha", "proveedor", "monto", "motivo", "fudo_id")
        tree_ok = ttk.Treeview(tab_ok, columns=cols_ok, show="headings", height=14)
        for col, txt, w, anc in (
            ("fecha", "Fecha", 100, "center"),
            ("proveedor", "Proveedor", 250, "w"),
            ("monto", "Monto", 120, "e"),
            ("motivo", "Criterio de cruce", 200, "w"),
            ("fudo_id", "ID Fudo", 90, "center"),
        ):
            tree_ok.heading(col, text=txt)
            tree_ok.column(col, width=w, anchor=anc)
        scroll_ok = ttk.Scrollbar(tab_ok, orient="vertical", command=tree_ok.yview)
        tree_ok.configure(yscrollcommand=scroll_ok.set)
        tree_ok.pack(side="left", fill="both", expand=True)
        scroll_ok.pack(side="right", fill="y")
        for item in coincidentes:
            loc = item["local"]
            fg = item["fudo"]
            tree_ok.insert(
                "",
                "end",
                values=(
                    loc.get("fecha_iso") or loc.get("fecha") or "",
                    loc.get("proveedor_display") or "Sin identificar",
                    f"${float(loc.get('monto') or 0.0):,.2f}",
                    item.get("motivo") or "",
                    getattr(fg, "fudo_id", "") or "",
                ),
            )

        if not faltantes and posibles_escala:
            nb.select(tab_escala)

        btns = ttk.Frame(dlg, padding=(10, 0, 10, 10))
        btns.pack(fill="x")

        def _exportar_faltantes():
            if not faltantes:
                return
            filas_gastos = self._comprobantes_a_filas_excel(faltantes)
            dir_out = self.base_dir / "output_fudo"
            dir_out.mkdir(parents=True, exist_ok=True)
            destino = dir_out / f"Gastos_Faltantes_{self._anio}{self._mes:02d}_{datetime.now().strftime('%H%M%S')}.xlsx"
            gestor = GestorExcel(template_path=self.base_dir / "Plantilla-Gastos.xlsx", catalogo=self.catalogo)
            wb = gestor.crear_workbook(destino)
            gestor.escribir_lote(wb, filas_gastos, [])
            wb.save(destino)
            wb.close()
            if messagebox.askyesno(
                "Excel generado",
                f"Se exportaron {len(faltantes)} comprobante(s) faltante(s) a:\n{destino.name}\n\n¿Deseás abrirlo ahora?",
                parent=dlg,
            ):
                os.startfile(destino)

        def _ver_diagnostico_json():
            d_win = tk.Toplevel(dlg)
            d_win.title("Diagnóstico JSON de Fudo /expenses")
            d_win.geometry("760x500")
            d_win.transient(dlg)
            txt = tk.Text(d_win, wrap="word", font=("Consolas", 9))
            sc = ttk.Scrollbar(d_win, orient="vertical", command=txt.yview)
            txt.configure(yscrollcommand=sc.set)
            txt.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
            sc.pack(side="right", fill="y", padx=(0, 8), pady=8)
            resumen = {
                "ruta_usada": info_diag.get("ruta_usada"),
                "total_crudos": info_diag.get("total_crudos"),
                "total_filtrados": info_diag.get("total_filtrados"),
                "con_atributos": info_diag.get("con_atributos"),
                "con_fecha": con_fecha,
                "con_monto": con_monto,
                "con_proveedor": con_prov,
                "con_numero": con_nro,
                "intentos": info_diag.get("intentos"),
                "muestra_raw": info_diag.get("muestra_raw"),
            }
            contenido = json.dumps(resumen, indent=2, ensure_ascii=False, default=str)
            txt.insert("1.0", contenido)
            txt.configure(state="disabled")

        btn_exp = ttk.Button(
            btns,
            text=f"📥 Exportar {len(faltantes)} faltante(s) a Excel Fudo",
            style="Primary.TButton",
            command=_exportar_faltantes,
            state="normal" if faltantes else "disabled",
        )
        btn_exp.pack(side="left")
        ttk.Button(
            btns,
            text="🔎 Ver diagnóstico JSON",
            style="Action.TButton",
            command=_ver_diagnostico_json,
        ).pack(side="left", padx=8)
        ttk.Button(btns, text="Cerrar", command=dlg.destroy).pack(side="right")

