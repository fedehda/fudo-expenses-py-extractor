"""Módulo de Control de Stock e Inventario integrado con la API pública de Fudo POS."""
from datetime import date
from pathlib import Path
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable, Dict, List, Optional

from .combobox_buscable import ComboboxBuscable
from .fudo_api import ClienteFudoAPI, ResultadoPatchFudo
from .inventario import (
    PreviewAjusteCompra,
    armar_preview_ajustes_compra,
    calcular_costo_propuesto,
    calcular_diferencia_conteo,
    exportar_ajustes_stock_csv,
    exportar_ajustes_stock_excel,
    sugerir_mapeos_fudo,
)
from .memoria import Memoria
from .validaciones import parsear_monto_ar

_METODOS_COSTO = [
    ("ultimo_costo", "Último costo"),
    ("promedio_ponderado", "Promedio ponderado"),
    ("mantener", "No tocar costo"),
]
_ETIQUETA_METODO = dict(_METODOS_COSTO)
_CICLO_METODO = ["ultimo_costo", "promedio_ponderado", "mantener"]


class _DialogoVincularArticulo(tk.Toplevel):
    """Diálogo modal para mapear un producto de factura con un ingrediente/producto Fudo."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        producto_normalizado: str,
        nombre_factura: str,
        items_fudo: List[Dict[str, Any]],
        mapeo_actual: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(parent)
        self.resultado: Optional[Dict[str, Any]] = None
        self.title(f"Vincular con Fudo — {nombre_factura}")
        self.geometry("540x360")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self._items_fudo = items_fudo
        self._opciones: List[str] = []
        self._mapa_opciones: Dict[str, Dict[str, Any]] = {}
        for it in items_fudo:
            tipo_etiq = "ING" if it["fudo_tipo"] == "ingredient" else "PROD"
            ctrl = " [ctrl]" if it.get("control_stock") else ""
            lbl = f"[{tipo_etiq}] {it['nombre']} ({it.get('unidad') or 'un'}){ctrl}  #{it['fudo_id']}"
            self._opciones.append(lbl)
            self._mapa_opciones[lbl] = it

        frm = ttk.Frame(self, padding=14)
        frm.pack(fill="both", expand=True)

        ttk.Label(frm, text="Producto en facturas:").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Label(frm, text=f"{nombre_factura}  ({producto_normalizado})", font=("Segoe UI", 9, "bold")).grid(
            row=0, column=1, sticky="w", padx=6, pady=4
        )

        ttk.Label(frm, text="Ítem en Fudo *:").grid(row=1, column=0, sticky="w", pady=4)
        self.var_item = tk.StringVar()
        self.cmb_item = ComboboxBuscable(
            frm,
            textvariable=self.var_item,
            values=self._opciones,
            permitir_nuevo=True,
            width=44,
        )
        self.cmb_item.grid(row=1, column=1, sticky="ew", padx=6, pady=4)

        ttk.Label(frm, text="Factor conversión:").grid(row=2, column=0, sticky="w", pady=4)
        self.var_factor = tk.StringVar(
            value=str(mapeo_actual.get("factor_conversion") if mapeo_actual else "1")
        )
        ttk.Entry(frm, textvariable=self.var_factor, width=14).grid(row=2, column=1, sticky="w", padx=6, pady=4)

        ttk.Label(frm, text="Unidad de compra:").grid(row=3, column=0, sticky="w", pady=4)
        self.var_unid_compra = tk.StringVar(
            value=str((mapeo_actual or {}).get("unidad_compra") or "pack / un / kg")
        )
        ttk.Entry(frm, textvariable=self.var_unid_compra, width=18).grid(row=3, column=1, sticky="w", padx=6, pady=4)

        self.lbl_ejemplo = tk.Label(
            frm,
            text="",
            bg="#EBF5FB",
            fg="#1B4F72",
            font=("Segoe UI", 8, "italic"),
            padx=8,
            pady=6,
            justify="left",
            wraplength=480,
        )
        self.lbl_ejemplo.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(10, 8))

        # Preselección si ya existía mapeo
        if mapeo_actual:
            for lbl, it in self._mapa_opciones.items():
                if it["fudo_tipo"] == mapeo_actual["fudo_tipo"] and str(it["fudo_id"]) == str(mapeo_actual["fudo_id"]):
                    self.var_item.set(lbl)
                    break

        self.var_factor.trace_add("write", lambda *_: self._actualizar_ejemplo())
        self.var_item.trace_add("write", lambda *_: self._actualizar_ejemplo())
        self.var_unid_compra.trace_add("write", lambda *_: self._actualizar_ejemplo())
        self._actualizar_ejemplo()

        btns = ttk.Frame(frm)
        btns.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(btns, text="Cancelar", command=self.destroy).pack(side="right", padx=4)
        ttk.Button(btns, text="Guardar Vínculo", style="Primary.TButton", command=self._guardar).pack(
            side="right", padx=4
        )
        frm.columnconfigure(1, weight=1)

    def _actualizar_ejemplo(self):
        it = self._mapa_opciones.get(self.var_item.get())
        fac = parsear_monto_ar(self.var_factor.get()) or 1.0
        uc = self.var_unid_compra.get().strip() or "unid."
        uf = (it.get("unidad") if it else "un") or "un"
        self.lbl_ejemplo.configure(
            text=(
                f"Ejemplo: si comprás 2 {uc}, el módulo sumará {2 * fac:g} {uf} al stock en Fudo "
                f"(costo unit. dividido por {fac:g})."
            )
        )

    def _guardar(self):
        it = self._mapa_opciones.get(self.var_item.get())
        if not it:
            messagebox.showwarning("Selección inválida", "Elegí un ingrediente o producto de la lista de Fudo.", parent=self)
            return
        fac = parsear_monto_ar(self.var_factor.get())
        if fac is None or fac <= 0:
            messagebox.showwarning("Factor inválido", "El factor de conversión debe ser mayor a 0.", parent=self)
            return
        self.resultado = {
            "fudo_tipo": it["fudo_tipo"],
            "fudo_id": str(it["fudo_id"]),
            "fudo_nombre": it["nombre"],
            "factor_conversion": round(float(fac), 4),
            "unidad_compra": self.var_unid_compra.get().strip() or "un",
            "unidad_fudo": it.get("unidad") or "un",
        }
        self.destroy()


class TabInventarioFudo(ttk.Frame):
    """Espacio integral de Stock e Inventario Fudo: reposición, mapeo, PATCH seguro y conteos."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        memoria: Memoria,
        fudo_api: ClienteFudoAPI,
        base_dir: Path,
        on_badges_cambiados: Optional[Callable[[], None]] = None,
        on_abrir_config_fudo: Optional[Callable[[], None]] = None,
        on_proveedores_sincronizados: Optional[Callable[[List[str]], None]] = None,
    ):
        super().__init__(parent)
        self.memoria = memoria
        self.fudo_api = fudo_api
        self.base_dir = Path(base_dir)
        self.on_badges_cambiados = on_badges_cambiados
        self.on_abrir_config_fudo = on_abrir_config_fudo
        self.on_proveedores_sincronizados = on_proveedores_sincronizados

        self._sincronizando = False
        self._aplicando_patch = False
        self._items_cache: List[Dict[str, Any]] = []
        self._previews: List[PreviewAjusteCompra] = []
        self._previews_sel: Dict[int, bool] = {}

        self._construir_ui()
        self.refrescar_todo()

    def _construir_ui(self):
        # 1. Barra superior KPIs + Sync
        top = ttk.Frame(self, padding=(10, 8, 10, 4))
        top.pack(fill="x")

        kpi_frame = ttk.Frame(top)
        kpi_frame.pack(side="left", fill="x", expand=True)

        self._kpi_vars: Dict[str, tk.StringVar] = {}
        for key, titulo, fg in (
            ("ctrl", "Ítems c/control", "#1B4F72"),
            ("bajo", "Bajo mínimo", "#B9770E"),
            ("cero", "Sin stock", "#C0392B"),
            ("pend", "Compras pendientes", "#27AE60"),
        ):
            card = tk.Frame(kpi_frame, bg="#FFFFFF", highlightbackground="#D5D8DC", highlightthickness=1, padx=12, pady=6)
            card.pack(side="left", padx=(0, 8))
            tk.Label(card, text=titulo, bg="#FFFFFF", fg="#566573", font=("Segoe UI", 8)).pack(anchor="w")
            v = tk.StringVar(value="0")
            self._kpi_vars[key] = v
            tk.Label(card, textvariable=v, bg="#FFFFFF", fg=fg, font=("Segoe UI", 14, "bold")).pack(anchor="w")

        sync_box = ttk.Frame(top)
        sync_box.pack(side="right")

        self.btn_sync = ttk.Button(
            sync_box,
            text="↻ Sincronizar con Fudo",
            style="Primary.TButton",
            command=self.sincronizar_desde_fudo_async,
        )
        self.btn_sync.pack(side="top", anchor="e")

        self.lbl_sync_info = tk.Label(
            sync_box,
            text="Sin sincronizar aún.",
            bg="#F8F9F9",
            fg="#566573",
            font=("Segoe UI", 8),
        )
        self.lbl_sync_info.pack(side="top", anchor="e", pady=(3, 0))

        # 2. Sub-pestañas del módulo
        self.sub_nb = ttk.Notebook(self)
        self.sub_nb.pack(fill="both", expand=True, padx=10, pady=(4, 8))

        self.sub_stock = ttk.Frame(self.sub_nb)
        self.sub_mapeo = ttk.Frame(self.sub_nb)
        self.sub_patch = ttk.Frame(self.sub_nb)
        self.sub_conteo = ttk.Frame(self.sub_nb)
        self.sub_proveedores = ttk.Frame(self.sub_nb)

        self.sub_nb.add(self.sub_stock, text="📦 Stock y Reposición")
        self.sub_nb.add(self.sub_mapeo, text="🔗 Vincular Artículos")
        self.sub_nb.add(self.sub_patch, text="🔄 Actualizar desde Facturas (PATCH)")
        self.sub_nb.add(self.sub_conteo, text="📋 Conteo Físico y Merma")
        self.sub_nb.add(self.sub_proveedores, text="🏢 Proveedores y Saldos")

        self._construir_sub_stock()
        self._construir_sub_mapeo()
        self._construir_sub_patch()
        self._construir_sub_conteo()
        self._construir_sub_proveedores()

    # ------------------------------------------------------------------ SUB 1: Stock & Reposición
    def _construir_sub_stock(self):
        f = self.sub_stock
        bar = ttk.Frame(f, padding=6)
        bar.pack(fill="x")

        ttk.Label(bar, text="Buscar:").pack(side="left")
        self.var_st_buscar = tk.StringVar()
        self.var_st_buscar.trace_add("write", lambda *_: self._refrescar_stock())
        ttk.Entry(bar, textvariable=self.var_st_buscar, width=22).pack(side="left", padx=(4, 10))

        ttk.Label(bar, text="Tipo:").pack(side="left")
        self.var_st_tipo = tk.StringVar(value="Todos")
        cmb_t = ttk.Combobox(bar, textvariable=self.var_st_tipo, values=["Todos", "Ingredientes", "Productos"], state="readonly", width=13)
        cmb_t.pack(side="left", padx=(4, 10))
        cmb_t.bind("<<ComboboxSelected>>", lambda _e: self._refrescar_stock())

        self.var_st_ctrl = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="Solo c/control stock", variable=self.var_st_ctrl, command=self._refrescar_stock).pack(side="left", padx=4)

        self.var_st_bajo = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text="Solo bajo mínimo", variable=self.var_st_bajo, command=self._refrescar_stock).pack(side="left", padx=4)

        cont = ttk.Frame(f, padding=(6, 0, 6, 4))
        cont.pack(fill="both", expand=True)

        cols = ("tipo", "nombre", "categoria", "unidad", "stock", "minimo", "costo", "precio", "control", "estado")
        self.tree_stock = ttk.Treeview(cont, columns=cols, show="headings", selectmode="browse")
        specs = [
            ("tipo", "Tipo", 90, "center"),
            ("nombre", "Nombre", 220, "w"),
            ("categoria", "Categoría", 130, "w"),
            ("unidad", "Unid.", 55, "center"),
            ("stock", "Stock Actual", 90, "e"),
            ("minimo", "Stock Mín.", 85, "e"),
            ("costo", "Costo Unit.", 95, "e"),
            ("precio", "P. Venta", 90, "e"),
            ("control", "Ctrl.", 50, "center"),
            ("estado", "Estado", 105, "center"),
        ]
        for cid, tit, w, anc in specs:
            self.tree_stock.heading(cid, text=tit)
            self.tree_stock.column(cid, width=w, anchor=anc)
        self.tree_stock.tag_configure("sin_stock", background="#FADBD8", foreground="#922B21")
        self.tree_stock.tag_configure("bajo", background="#FCF3CF", foreground="#7D6608")
        self.tree_stock.tag_configure("ok", foreground="#1E8449")

        sy = ttk.Scrollbar(cont, orient="vertical", command=self.tree_stock.yview)
        self.tree_stock.configure(yscrollcommand=sy.set)
        self.tree_stock.pack(side="left", fill="both", expand=True)
        sy.pack(side="right", fill="y")

        btns = ttk.Frame(f, padding=6)
        btns.pack(fill="x")
        ttk.Button(btns, text="✏️ Editar Stock Mínimo...", command=self._editar_stock_minimo).pack(side="left", padx=2)
        ttk.Button(btns, text="📋 Cargar Conteo Rápido", command=self._ir_a_conteo_seleccionado).pack(side="left", padx=4)
        ttk.Button(btns, text="📤 Exportar Reposición (Excel)", command=self._exportar_reposicion_excel).pack(side="right", padx=2)

    # ------------------------------------------------------------------ SUB 2: Vincular Artículos
    def _construir_sub_mapeo(self):
        f = self.sub_mapeo
        bar = ttk.Frame(f, padding=6)
        bar.pack(fill="x")
        ttk.Button(bar, text="✨ Sugerir vínculos automáticos", style="Action.TButton", command=self._sugerir_mapeos_auto).pack(side="left", padx=2)
        ttk.Button(bar, text="✏️ Vincular / Editar...", style="Primary.TButton", command=self._editar_mapeo_seleccionado).pack(side="left", padx=6)
        ttk.Button(bar, text="🗑 Quitar vínculo", command=self._quitar_mapeo).pack(side="left", padx=2)

        cont = ttk.Frame(f, padding=(6, 0, 6, 6))
        cont.pack(fill="both", expand=True)

        cols = ("prod_fact", "prod_norm", "fudo_item", "fudo_tipo", "factor", "u_compra", "u_fudo", "estado")
        self.tree_mapeo = ttk.Treeview(cont, columns=cols, show="headings", selectmode="browse")
        for cid, tit, w, anc in (
            ("prod_fact", "Producto en Facturas", 220, "w"),
            ("prod_norm", "Clave Normalizada", 160, "w"),
            ("fudo_item", "Ítem Fudo Vinculado", 210, "w"),
            ("fudo_tipo", "Tipo", 85, "center"),
            ("factor", "Factor Conv.", 85, "e"),
            ("u_compra", "Unid. Compra", 95, "center"),
            ("u_fudo", "Unid. Fudo", 80, "center"),
            ("estado", "Estado", 95, "center"),
        ):
            self.tree_mapeo.heading(cid, text=tit)
            self.tree_mapeo.column(cid, width=w, anchor=anc)
        self.tree_mapeo.tag_configure("vinculado", foreground="#1E8449")
        self.tree_mapeo.tag_configure("pendiente", foreground="#7F8C8D")
        self.tree_mapeo.bind("<Double-1>", lambda _e: self._editar_mapeo_seleccionado())

        sy = ttk.Scrollbar(cont, orient="vertical", command=self.tree_mapeo.yview)
        self.tree_mapeo.configure(yscrollcommand=sy.set)
        self.tree_mapeo.pack(side="left", fill="both", expand=True)
        sy.pack(side="right", fill="y")

    # ------------------------------------------------------------------ SUB 3: Vista Previa PATCH
    def _construir_sub_patch(self):
        f = self.sub_patch
        bar = ttk.Frame(f, padding=6)
        bar.pack(fill="x")

        ttk.Label(bar, text="Costo por defecto:").pack(side="left")
        self.var_metodo_global = tk.StringVar(value="ultimo_costo")
        cmb_m = ttk.Combobox(
            bar,
            values=[etiq for _k, etiq in _METODOS_COSTO],
            state="readonly",
            width=20,
        )
        cmb_m.current(0)
        cmb_m.pack(side="left", padx=(4, 6))
        self._cmb_metodo_global = cmb_m
        ttk.Button(bar, text="Aplicar a todas", command=self._aplicar_metodo_todas).pack(side="left", padx=2)
        ttk.Button(bar, text="Alternar costo fila", command=self._alternar_costo_fila).pack(side="left", padx=6)
        ttk.Button(bar, text="☑ Marcar / Desmarcar todas", command=self._toggle_todas_patch).pack(side="left", padx=2)

        cont = ttk.Frame(f, padding=(6, 0, 6, 4))
        cont.pack(fill="both", expand=True)

        cols = ("sel", "fecha", "factura", "fudo", "st_act", "delta", "st_new", "co_act", "co_comp", "metodo", "co_new")
        self.tree_patch = ttk.Treeview(cont, columns=cols, show="headings", selectmode="browse")
        for cid, tit, w, anc in (
            ("sel", "OK", 38, "center"),
            ("fecha", "Fecha", 80, "center"),
            ("factura", "Producto Factura", 150, "w"),
            ("fudo", "Ítem Fudo", 150, "w"),
            ("st_act", "St. Act.", 68, "e"),
            ("delta", "+Ingreso", 72, "e"),
            ("st_new", "St. Nuevo", 72, "e"),
            ("co_act", "C. Fudo", 82, "e"),
            ("co_comp", "C. Compra", 82, "e"),
            ("metodo", "Método Costo", 125, "center"),
            ("co_new", "C. Nuevo", 82, "e"),
        ):
            self.tree_patch.heading(cid, text=tit)
            self.tree_patch.column(cid, width=w, anchor=anc)
        self.tree_patch.bind("<Double-1>", lambda _e: self._toggle_sel_patch())
        self.tree_patch.bind("<space>", lambda _e: self._toggle_sel_patch())

        sy = ttk.Scrollbar(cont, orient="vertical", command=self.tree_patch.yview)
        self.tree_patch.configure(yscrollcommand=sy.set)
        self.tree_patch.pack(side="left", fill="both", expand=True)
        sy.pack(side="right", fill="y")

        btns = ttk.Frame(f, padding=6)
        btns.pack(fill="x")
        self.btn_aplicar_patch = ttk.Button(
            btns,
            text="⚡ Aplicar seleccionados en Fudo...",
            style="Primary.TButton",
            command=self._confirmar_y_aplicar_patch,
        )
        self.btn_aplicar_patch.pack(side="right", padx=2)
        ttk.Button(btns, text="📤 Exportar ajustes (CSV/Excel)", command=self._exportar_patch_respaldo).pack(
            side="right", padx=6
        )

    # ------------------------------------------------------------------ SUB 4: Conteo Físico & Merma
    def _construir_sub_conteo(self):
        f = self.sub_conteo
        form = ttk.LabelFrame(f, text=" Registrar Conteo Físico vs Fudo ", padding=10)
        form.pack(fill="x", padx=8, pady=6)

        ttk.Label(form, text="Ítem Fudo:").grid(row=0, column=0, sticky="w", pady=3)
        self.var_cnt_item = tk.StringVar()
        self.cmb_cnt_item = ComboboxBuscable(
            form,
            textvariable=self.var_cnt_item,
            permitir_nuevo=True,
            width=42,
        )
        self.cmb_cnt_item.grid(row=0, column=1, columnspan=3, sticky="ew", padx=6, pady=3)
        self.cmb_cnt_item.bind("<<ComboboxSelected>>", lambda _e: self._actualizar_preview_conteo())

        ttk.Label(form, text="Stock Real:").grid(row=1, column=0, sticky="w", pady=3)
        self.var_cnt_real = tk.StringVar()
        self.var_cnt_real.trace_add("write", lambda *_: self._actualizar_preview_conteo())
        ttk.Entry(form, textvariable=self.var_cnt_real, width=14).grid(row=1, column=1, sticky="w", padx=6, pady=3)

        ttk.Label(form, text="Motivo:").grid(row=1, column=2, sticky="w", pady=3)
        self.var_cnt_motivo = tk.StringVar(value="Ajuste conteo")
        ttk.Combobox(
            form,
            textvariable=self.var_cnt_motivo,
            values=["Ajuste conteo", "Merma", "Rotura", "Consumo interno", "Diferencia proveedor"],
            width=20,
        ).grid(row=1, column=3, sticky="w", padx=6, pady=3)

        ttk.Label(form, text="Nota:").grid(row=2, column=0, sticky="w", pady=3)
        self.var_cnt_nota = tk.StringVar()
        ttk.Entry(form, textvariable=self.var_cnt_nota, width=46).grid(row=2, column=1, columnspan=3, sticky="ew", padx=6, pady=3)

        self.lbl_cnt_preview = tk.Label(form, text="Seleccioná un ítem e ingresá el stock físico.", bg="#F8F9F9", fg="#566573", font=("Segoe UI", 9, "bold"))
        self.lbl_cnt_preview.grid(row=3, column=0, columnspan=4, sticky="w", pady=(6, 4))

        b_cnt = ttk.Frame(form)
        b_cnt.grid(row=4, column=0, columnspan=4, sticky="ew", pady=(4, 0))
        ttk.Button(b_cnt, text="💾 Registrar solo local", command=lambda: self._guardar_conteo(enviar_fudo=False)).pack(side="left", padx=2)
        ttk.Button(b_cnt, text="⚡ Registrar y Enviar PATCH a Fudo...", style="Primary.TButton", command=lambda: self._guardar_conteo(enviar_fudo=True)).pack(side="left", padx=6)
        ttk.Button(b_cnt, text="📤 Exportar conteos (Excel)", command=self._exportar_conteos_excel).pack(side="right", padx=2)
        form.columnconfigure(1, weight=1)

        cont = ttk.Frame(f, padding=(8, 0, 8, 6))
        cont.pack(fill="both", expand=True)
        cols = ("fecha", "item", "fudo", "real", "dif", "merma", "motivo", "estado")
        self.tree_conteos = ttk.Treeview(cont, columns=cols, show="headings", selectmode="browse")
        for cid, tit, w, anc in (
            ("fecha", "Fecha", 90, "center"),
            ("item", "Ítem Fudo", 200, "w"),
            ("fudo", "St. Fudo", 80, "e"),
            ("real", "St. Real", 80, "e"),
            ("dif", "Diferencia", 85, "e"),
            ("merma", "Merma ($)", 100, "e"),
            ("motivo", "Motivo", 125, "w"),
            ("estado", "Estado", 110, "center"),
        ):
            self.tree_conteos.heading(cid, text=tit)
            self.tree_conteos.column(cid, width=w, anchor=anc)
        self.tree_conteos.tag_configure("neg", foreground="#C0392B")
        self.tree_conteos.tag_configure("pos", foreground="#1E8449")

        sy = ttk.Scrollbar(cont, orient="vertical", command=self.tree_conteos.yview)
        self.tree_conteos.configure(yscrollcommand=sy.set)
        self.tree_conteos.pack(side="left", fill="both", expand=True)
        sy.pack(side="right", fill="y")

    # ------------------------------------------------------------------ SUB 5: Proveedores y Saldos Cta. Cte.
    def _construir_sub_proveedores(self):
        f = self.sub_proveedores
        bar = ttk.Frame(f, padding=6)
        bar.pack(fill="x")

        ttk.Label(bar, text="Buscar proveedor / CUIT:").pack(side="left")
        self.var_prov_fudo_buscar = tk.StringVar()
        self.var_prov_fudo_buscar.trace_add("write", lambda *_: self._refrescar_proveedores_fudo())
        ttk.Entry(bar, textvariable=self.var_prov_fudo_buscar, width=26).pack(side="left", padx=(4, 12))

        self.lbl_total_deuda_fudo = tk.Label(
            bar,
            text="Deuda Cta. Cte. total: $0.00",
            bg="#F8F9F9",
            fg="#1B4F72",
            font=("Segoe UI", 9, "bold"),
        )
        self.lbl_total_deuda_fudo.pack(side="right", padx=6)

        cont = ttk.Frame(f, padding=(6, 0, 6, 6))
        cont.pack(fill="both", expand=True)

        cols = ("fudo_id", "nombre", "cuit", "telefono", "saldo_deuda", "actualizado")
        self.tree_provs_fudo = ttk.Treeview(cont, columns=cols, show="headings", selectmode="browse")
        for cid, tit, w, anc in (
            ("fudo_id", "ID Fudo", 90, "center"),
            ("nombre", "Nombre Oficial en Fudo", 260, "w"),
            ("cuit", "CUIT", 130, "center"),
            ("telefono", "Teléfono", 130, "center"),
            ("saldo_deuda", "Saldo Deuda Cta. Cte.", 150, "e"),
            ("actualizado", "Últ. Sync", 145, "center"),
        ):
            self.tree_provs_fudo.heading(cid, text=tit)
            self.tree_provs_fudo.column(cid, width=w, anchor=anc)
        self.tree_provs_fudo.tag_configure("deuda", foreground="#922B21", background="#FDEDEC")
        self.tree_provs_fudo.tag_configure("sin_deuda", foreground="#1E8449")

        sy = ttk.Scrollbar(cont, orient="vertical", command=self.tree_provs_fudo.yview)
        self.tree_provs_fudo.configure(yscrollcommand=sy.set)
        self.tree_provs_fudo.pack(side="left", fill="both", expand=True)
        sy.pack(side="right", fill="y")

    def _refrescar_proveedores_fudo(self):
        if not hasattr(self, "tree_provs_fudo"):
            return
        for it in self.tree_provs_fudo.get_children():
            self.tree_provs_fudo.delete(it)
        filas = self.memoria.listar_proveedores_fudo_cache(self.var_prov_fudo_buscar.get())
        total_deuda = 0.0
        for p in filas:
            deuda = float(p.get("saldo_deuda") or 0.0)
            total_deuda += deuda
            tag = "deuda" if deuda > 0 else "sin_deuda"
            self.tree_provs_fudo.insert(
                "",
                "end",
                iid=str(p["fudo_id"]),
                values=(
                    p["fudo_id"],
                    p["nombre"],
                    p.get("cuit") or "-",
                    p.get("telefono") or "-",
                    f"${deuda:,.2f}" if deuda > 0 else "$0.00",
                    str(p.get("actualizado") or "").replace("T", " "),
                ),
                tags=(tag,),
            )
        self.lbl_total_deuda_fudo.configure(
            text=f"Proveedores: {len(filas)} | Deuda Cta. Cte. total: ${total_deuda:,.2f}"
        )

    # ------------------------------------------------------------------ Sincronización & Refresh
    def sincronizar_desde_fudo_async(self):
        if self._sincronizando:
            return
        if not self.fudo_api.esta_configurado:
            if messagebox.askyesno(
                "Sin configurar Fudo API",
                "Todavía no hay credenciales de Fudo ni Modo Mock activo.\n¿Querés ir a 'Conexión Fudo API' para configurarlo?",
                parent=self,
            ):
                if self.on_abrir_config_fudo:
                    self.on_abrir_config_fudo()
            return

        self._sincronizando = True
        self.btn_sync.configure(state="disabled")
        self.lbl_sync_info.configure(text="Sincronizando con Fudo...", fg="#1B4F72")

        def _worker():
            try:
                items, advs = self.fudo_api.listar_inventario_completo(solo_con_stock=False)
                self.memoria.sincronizar_cache_inventario(items)

                nombres_provs: List[str] = []
                stats_p = {"cache_guardados": 0, "memoria_actualizados": 0, "memoria_nuevos": 0}
                try:
                    provs = self.fudo_api.listar_proveedores()
                    stats_p = self.memoria.sincronizar_cache_proveedores(provs)
                    nombres_provs = [p.nombre for p in provs if p.nombre]
                except Exception as exc_p:
                    advs.append(f"Proveedores no disponibles: {exc_p}")

                msg = f"{len(items)} ítems · {stats_p['cache_guardados']} prov."
                if self.fudo_api.mock_mode:
                    msg += " (Mock)"
                if advs:
                    msg += f" — aviso: {advs[0][:50]}"
                self.after(0, lambda: self._on_sync_ok(msg, nombres_provs))
            except Exception as exc:
                self.after(0, lambda e=exc: self._on_sync_err(str(e)))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_sync_ok(self, msg: str, nombres_provs: Optional[List[str]] = None):
        self._sincronizando = False
        self.btn_sync.configure(state="normal")
        self.lbl_sync_info.configure(text=msg, fg="#1E8449")
        if nombres_provs and self.on_proveedores_sincronizados:
            self.on_proveedores_sincronizados(nombres_provs)
        self.refrescar_todo()

    def _on_sync_err(self, err: str):
        self._sincronizando = False
        self.btn_sync.configure(state="normal")
        self.lbl_sync_info.configure(text="Error al sincronizar", fg="#C0392B")
        messagebox.showerror("Error de sincronización Fudo", err, parent=self)

    def refrescar_todo(self):
        self._items_cache = self.memoria.listar_inventario_cache()
        self._refrescar_kpis()
        self._refrescar_stock()
        self._refrescar_mapeo()
        self._refrescar_patch()
        self._refrescar_conteos()
        self._refrescar_proveedores_fudo()
        if self.on_badges_cambiados:
            self.on_badges_cambiados()

    def _refrescar_kpis(self):
        con_ctrl = [i for i in self._items_cache if i.get("control_stock")]
        bajo = [
            i for i in con_ctrl
            if float(i.get("stock_minimo") or 0) > 0 and float(i.get("stock_actual") or 0) <= float(i.get("stock_minimo") or 0)
        ]
        cero = [i for i in con_ctrl if float(i.get("stock_actual") or 0) <= 0]
        pends = self.memoria.listar_articulos_pendientes_stock(limite=500)
        self._kpi_vars["ctrl"].set(str(len(con_ctrl)))
        self._kpi_vars["bajo"].set(str(len(bajo)))
        self._kpi_vars["cero"].set(str(len(cero)))
        self._kpi_vars["pend"].set(str(len(pends)))

    def _refrescar_stock(self):
        for it in self.tree_stock.get_children():
            self.tree_stock.delete(it)

        tipo_raw = self.var_st_tipo.get()
        f_tipo = "ingredient" if tipo_raw == "Ingredientes" else ("product" if tipo_raw == "Productos" else None)
        filas = self.memoria.listar_inventario_cache(
            filtro_texto=self.var_st_buscar.get(),
            filtro_tipo=f_tipo,
            solo_con_control=bool(self.var_st_ctrl.get()),
            solo_bajo_minimo=bool(self.var_st_bajo.get()),
        )
        for it in filas:
            st = float(it.get("stock_actual") or 0)
            st_min = float(it.get("stock_minimo") or 0)
            ctrl = bool(it.get("control_stock"))
            if ctrl and st <= 0:
                est, tag = "Sin stock", "sin_stock"
            elif ctrl and st_min > 0 and st <= st_min:
                est, tag = "Reponer", "bajo"
            else:
                est, tag = "OK", "ok"
            iid = f"{it['fudo_tipo']}:{it['fudo_id']}"
            self.tree_stock.insert(
                "",
                "end",
                iid=iid,
                values=(
                    "Ingrediente" if it["fudo_tipo"] == "ingredient" else "Producto",
                    it["nombre"],
                    it.get("categoria") or "-",
                    it.get("unidad") or "un",
                    f"{st:g}",
                    f"{st_min:g}",
                    f"${float(it.get('costo_actual') or 0):,.2f}",
                    f"${float(it.get('precio_venta') or 0):,.2f}" if it["fudo_tipo"] == "product" else "-",
                    "Sí" if ctrl else "No",
                    est,
                ),
                tags=(tag,),
            )

        # Actualizar combo de conteo físico
        self._cnt_map: Dict[str, Dict[str, Any]] = {}
        opciones = []
        for it in self._items_cache:
            t_lbl = "ING" if it["fudo_tipo"] == "ingredient" else "PROD"
            lbl = f"[{t_lbl}] {it['nombre']} ({it.get('unidad') or 'un'}) — stock: {float(it.get('stock_actual') or 0):g}"
            opciones.append(lbl)
            self._cnt_map[lbl] = it
        self.cmb_cnt_item["values"] = opciones

    def _refrescar_mapeo(self):
        for it in self.tree_mapeo.get_children():
            self.tree_mapeo.delete(it)
        mapeos = self.memoria.listar_mapeos_articulos()
        resumenes = self.memoria.consultar_resumen_productos()
        self._mapeo_rows: Dict[str, Dict[str, Any]] = {}
        vistos = set()

        for r in resumenes:
            pn = r.producto_normalizado
            if pn in vistos:
                continue
            vistos.add(pn)
            mp = mapeos.get(pn)
            self._mapeo_rows[pn] = {"producto_normalizado": pn, "nombre_mostrar": r.nombre_mostrar, "mapeo": mp}
            if mp:
                self.tree_mapeo.insert(
                    "",
                    "end",
                    iid=pn,
                    values=(
                        r.nombre_mostrar,
                        pn,
                        mp["fudo_nombre"],
                        "Ingrediente" if mp["fudo_tipo"] == "ingredient" else "Producto",
                        f"{float(mp.get('factor_conversion') or 1):g}",
                        mp.get("unidad_compra") or "-",
                        mp.get("unidad_fudo") or "-",
                        "Vinculado",
                    ),
                    tags=("vinculado",),
                )
            else:
                self.tree_mapeo.insert(
                    "",
                    "end",
                    iid=pn,
                    values=(r.nombre_mostrar, pn, "(Sin vincular)", "-", "1", "-", "-", "Pendiente"),
                    tags=("pendiente",),
                )

    def _refrescar_patch(self):
        for it in self.tree_patch.get_children():
            self.tree_patch.delete(it)
        mapeos = self.memoria.listar_mapeos_articulos()
        pendientes = self.memoria.listar_articulos_pendientes_stock(limite=300)
        metodo_def = self._metodo_global_key()
        self._previews = armar_preview_ajustes_compra(
            pendientes, mapeos, self._items_cache, metodo_costo_default=metodo_def
        )
        # Conservar selecciones previas
        nuevas_sel = {}
        for p in self._previews:
            nuevas_sel[p.articulo_id] = self._previews_sel.get(p.articulo_id, True)
        self._previews_sel = nuevas_sel
        self._repintar_tree_patch()

    def _repintar_tree_patch(self):
        for it in self.tree_patch.get_children():
            self.tree_patch.delete(it)
        for p in self._previews:
            chk = "☑" if self._previews_sel.get(p.articulo_id, True) else "☐"
            self.tree_patch.insert(
                "",
                "end",
                iid=str(p.articulo_id),
                values=(
                    chk,
                    p.fecha,
                    p.producto_factura,
                    p.fudo_nombre,
                    f"{p.stock_actual:g}",
                    f"+{p.delta_fudo:g} {p.unidad_fudo}",
                    f"{p.stock_nuevo:g}",
                    f"${p.costo_actual:,.2f}",
                    f"${p.costo_compra_unit_fudo:,.2f}",
                    _ETIQUETA_METODO.get(p.metodo_costo, p.metodo_costo),
                    f"${p.costo_nuevo:,.2f}",
                ),
            )

    def _refrescar_conteos(self):
        for it in self.tree_conteos.get_children():
            self.tree_conteos.delete(it)
        for c in self.memoria.listar_conteos_stock(limite=150):
            dif = float(c.get("diferencia") or 0)
            tag = "neg" if dif < 0 else ("pos" if dif > 0 else "")
            self.tree_conteos.insert(
                "",
                "end",
                values=(
                    c["fecha_iso"],
                    c["fudo_nombre"],
                    f"{float(c['stock_fudo']):g}",
                    f"{float(c['stock_real']):g}",
                    f"{dif:+g}",
                    f"${float(c.get('valor_merma') or 0):,.2f}",
                    c.get("motivo") or "",
                    c.get("estado") or "",
                ),
                tags=(tag,) if tag else (),
            )

    # ------------------------------------------------------------------ Acciones Stock
    def _editar_stock_minimo(self):
        sel = self.tree_stock.selection()
        if not sel:
            messagebox.showinfo("Sin selección", "Elegí un ítem de la tabla para editar su stock mínimo.", parent=self)
            return
        f_tipo, f_id = sel[0].split(":", 1)
        it = next((x for x in self._items_cache if x["fudo_tipo"] == f_tipo and str(x["fudo_id"]) == f_id), None)
        if not it:
            return

        dlg = tk.Toplevel(self)
        dlg.title(f"Stock Mínimo — {it['nombre']}")
        dlg.geometry("340x150")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()
        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text=f"Stock mínimo ({it.get('unidad') or 'un'}):").pack(anchor="w")
        v = tk.StringVar(value=f"{float(it.get('stock_minimo') or 0):g}")
        ent = ttk.Entry(frm, textvariable=v, width=16)
        ent.pack(anchor="w", pady=6)
        ent.focus_set()

        def _ok():
            val = parsear_monto_ar(v.get())
            if val is None or val < 0:
                messagebox.showwarning("Valor inválido", "Ingresá un número >= 0.", parent=dlg)
                return
            self.memoria.actualizar_stock_minimo(f_tipo, f_id, val)
            dlg.destroy()
            self.refrescar_todo()

        ttk.Button(frm, text="Guardar", style="Primary.TButton", command=_ok).pack(anchor="e", pady=(6, 0))

    def _ir_a_conteo_seleccionado(self):
        sel = self.tree_stock.selection()
        if not sel:
            self.sub_nb.select(self.sub_conteo)
            return
        f_tipo, f_id = sel[0].split(":", 1)
        for lbl, it in self._cnt_map.items():
            if it["fudo_tipo"] == f_tipo and str(it["fudo_id"]) == f_id:
                self.var_cnt_item.set(lbl)
                self._actualizar_preview_conteo()
                break
        self.sub_nb.select(self.sub_conteo)

    def _exportar_reposicion_excel(self):
        ruta = filedialog.asksaveasfilename(
            title="Exportar reposición de stock",
            defaultextension=".xlsx",
            initialfile=f"Reposicion_Stock_{date.today().isoformat()}.xlsx",
            filetypes=[("Excel", "*.xlsx")],
        )
        if not ruta:
            return
        filas = self.memoria.listar_inventario_cache(solo_con_control=True, solo_bajo_minimo=False)
        reponer = [
            {
                "tipo": "Ingrediente" if i["fudo_tipo"] == "ingredient" else "Producto",
                "nombre": i["nombre"],
                "categoria": i.get("categoria") or "",
                "unidad": i.get("unidad") or "un",
                "stock_actual": float(i.get("stock_actual") or 0),
                "stock_minimo": float(i.get("stock_minimo") or 0),
                "faltante": max(0.0, round(float(i.get("stock_minimo") or 0) - float(i.get("stock_actual") or 0), 2)),
                "costo_actual": float(i.get("costo_actual") or 0),
            }
            for i in filas
        ]
        cols = [
            ("tipo", "Tipo"), ("nombre", "Nombre"), ("categoria", "Categoría"),
            ("unidad", "Unidad"), ("stock_actual", "Stock Actual"),
            ("stock_minimo", "Stock Mínimo"), ("faltante", "Faltante"),
            ("costo_actual", "Costo Unit."),
        ]
        exportar_ajustes_stock_excel(Path(ruta), cols, reponer, titulo_hoja="Reposición Stock")
        messagebox.showinfo("Exportado", f"Reporte guardado en:\n{ruta}", parent=self)

    # ------------------------------------------------------------------ Acciones Mapeo
    def _sugerir_mapeos_auto(self):
        if not self._items_cache:
            messagebox.showinfo("Sin catálogo Fudo", "Primero sincronizá el inventario con Fudo.", parent=self)
            return
        mapeos = self.memoria.listar_mapeos_articulos()
        pendientes = [
            {"producto_normalizado": pn, "nombre_mostrar": d["nombre_mostrar"]}
            for pn, d in self._mapeo_rows.items()
            if pn not in mapeos
        ]
        sugs = sugerir_mapeos_fudo(pendientes, self._items_cache, umbral=0.58)
        if not sugs:
            messagebox.showinfo("Sin coincidencias claras", "No se encontraron sugerencias automáticas nuevas.", parent=self)
            return
        if not messagebox.askyesno(
            "Confirmar vínculos sugeridos",
            f"Se encontraron {len(sugs)} vínculo(s) automáticos (factor 1:1).\n¿Guardar estos mapeos? Después podés ajustar los factores.",
            parent=self,
        ):
            return
        for s in sugs:
            self.memoria.guardar_mapeo_articulo(
                producto_normalizado=s.producto_normalizado,
                fudo_tipo=s.fudo_tipo,
                fudo_id=s.fudo_id,
                fudo_nombre=s.fudo_nombre,
                factor_conversion=1.0,
                unidad_fudo=s.unidad_fudo,
                confirmado=False,
            )
        self.refrescar_todo()

    def _editar_mapeo_seleccionado(self):
        sel = self.tree_mapeo.selection()
        if not sel:
            messagebox.showinfo("Sin selección", "Seleccioná un producto de factura para vincular.", parent=self)
            return
        if not self._items_cache:
            messagebox.showinfo("Sin catálogo Fudo", "Primero sincronizá el inventario con Fudo.", parent=self)
            return
        pn = sel[0]
        row = self._mapeo_rows.get(pn)
        if not row:
            return
        dlg = _DialogoVincularArticulo(
            self,
            producto_normalizado=pn,
            nombre_factura=row["nombre_mostrar"],
            items_fudo=self._items_cache,
            mapeo_actual=row.get("mapeo"),
        )
        self.wait_window(dlg)
        if dlg.resultado is None:
            return
        self.memoria.guardar_mapeo_articulo(
            producto_normalizado=pn,
            confirmado=True,
            **dlg.resultado,
        )
        self.refrescar_todo()

    def _quitar_mapeo(self):
        sel = self.tree_mapeo.selection()
        if not sel:
            return
        self.memoria.eliminar_mapeo_articulo(sel[0])
        self.refrescar_todo()

    # ------------------------------------------------------------------ Acciones PATCH
    def _metodo_global_key(self) -> str:
        idx = self._cmb_metodo_global.current()
        return _METODOS_COSTO[idx][0] if 0 <= idx < len(_METODOS_COSTO) else "ultimo_costo"

    def _aplicar_metodo_todas(self):
        m = self._metodo_global_key()
        for p in self._previews:
            p.metodo_costo = m
            p.costo_nuevo = calcular_costo_propuesto(
                p.stock_actual, p.costo_actual, p.delta_fudo, p.costo_compra_unit_fudo, metodo=m
            )
        self._repintar_tree_patch()

    def _alternar_costo_fila(self):
        sel = self.tree_patch.selection()
        if not sel:
            return
        aid = int(sel[0])
        p = next((x for x in self._previews if x.articulo_id == aid), None)
        if not p:
            return
        i = (_CICLO_METODO.index(p.metodo_costo) + 1) % len(_CICLO_METODO)
        p.metodo_costo = _CICLO_METODO[i]
        p.costo_nuevo = calcular_costo_propuesto(
            p.stock_actual, p.costo_actual, p.delta_fudo, p.costo_compra_unit_fudo, metodo=p.metodo_costo
        )
        self._repintar_tree_patch()
        self.tree_patch.selection_set(sel[0])

    def _toggle_sel_patch(self):
        sel = self.tree_patch.selection()
        if not sel:
            return
        aid = int(sel[0])
        self._previews_sel[aid] = not self._previews_sel.get(aid, True)
        self._repintar_tree_patch()
        self.tree_patch.selection_set(sel[0])

    def _toggle_todas_patch(self):
        if not self._previews:
            return
        todas_on = all(self._previews_sel.get(p.articulo_id, True) for p in self._previews)
        for p in self._previews:
            self._previews_sel[p.articulo_id] = not todas_on
        self._repintar_tree_patch()

    def _confirmar_y_aplicar_patch(self):
        if self._aplicando_patch:
            return
        elegidos = [p for p in self._previews if self._previews_sel.get(p.articulo_id, True)]
        if not elegidos:
            messagebox.showinfo("Sin filas seleccionadas", "Marcá al menos una fila para aplicar.", parent=self)
            return
        modo_txt = "MODO MOCK (simulado localmente)" if self.fudo_api.mock_mode else f"FUDO API ({self.fudo_api.api_url})"
        if not messagebox.askyesno(
            "Confirmar actualización de Stock en Fudo",
            f"Se enviarán {len(elegidos)} ajuste(s) hacia:\n{modo_txt}\n\n"
            "¿Confirmás aplicar estos cambios de stock y costo?",
            parent=self,
        ):
            return

        self._aplicando_patch = True
        self.btn_aplicar_patch.configure(state="disabled")

        def _worker():
            ok_cnt = 0
            sin_permiso: List[PreviewAjusteCompra] = []
            errores: List[str] = []
            hoy_iso = date.today().isoformat()
            for p in elegidos:
                costo_enviar = None if p.metodo_costo == "mantener" else p.costo_nuevo
                res: ResultadoPatchFudo = self.fudo_api.actualizar_item_stock(
                    p.fudo_tipo, p.fudo_id, stock=p.stock_nuevo, costo=costo_enviar
                )
                if res.ok:
                    ok_cnt += 1
                    self.memoria.actualizar_item_cache_local(
                        p.fudo_tipo,
                        p.fudo_id,
                        stock_actual=p.stock_nuevo,
                        costo_actual=p.costo_nuevo if costo_enviar is not None else p.costo_actual,
                    )
                    self.memoria.registrar_movimiento_stock(
                        fecha_iso=hoy_iso,
                        origen="compra_factura",
                        referencia=p.comprobante_hash,
                        articulo_id=p.articulo_id,
                        fudo_tipo=p.fudo_tipo,
                        fudo_id=p.fudo_id,
                        fudo_nombre=p.fudo_nombre,
                        stock_anterior=p.stock_actual,
                        delta_cantidad=p.delta_fudo,
                        stock_nuevo=p.stock_nuevo,
                        costo_anterior=p.costo_actual,
                        costo_nuevo=p.costo_nuevo,
                        metodo_costo=p.metodo_costo,
                        estado=res.estado,
                        detalle=res.mensaje,
                    )
                else:
                    if res.sin_permiso_escritura:
                        sin_permiso.append(p)
                    errores.append(f"{p.fudo_nombre}: {res.mensaje}")
            self.after(0, lambda: self._on_patch_terminado(ok_cnt, sin_permiso, errores))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_patch_terminado(self, ok_cnt: int, sin_permiso: List[PreviewAjusteCompra], errores: List[str]):
        self._aplicando_patch = False
        self.btn_aplicar_patch.configure(state="normal")
        self.refrescar_todo()
        if sin_permiso:
            if messagebox.askyesno(
                "Fudo restringió la escritura (403)",
                f"Aplicados: {ok_cnt}\nSin permiso de escritura: {len(sin_permiso)} ítem(s).\n\n"
                "¿Exportar ahora los ajustes pendientes a CSV/Excel para cargarlos en Fudo?",
                parent=self,
            ):
                self._exportar_patch_respaldo(solo_items=sin_permiso)
            return
        if errores:
            messagebox.showwarning(
                "Actualización parcial",
                f"Aplicados: {ok_cnt}\nErrores ({len(errores)}):\n" + "\n".join(errores[:6]),
                parent=self,
            )
        else:
            messagebox.showinfo("Actualización completada", f"Se aplicaron {ok_cnt} ajuste(s) correctamente.", parent=self)

    def _exportar_patch_respaldo(self, solo_items: Optional[List[PreviewAjusteCompra]] = None):
        items = solo_items if solo_items is not None else [
            p for p in self._previews if self._previews_sel.get(p.articulo_id, True)
        ]
        if not items:
            messagebox.showinfo("Sin datos", "No hay ajustes seleccionados para exportar.", parent=self)
            return
        ruta = filedialog.asksaveasfilename(
            title="Exportar ajustes de stock",
            defaultextension=".xlsx",
            initialfile=f"Ajustes_Stock_Fudo_{date.today().isoformat()}.xlsx",
            filetypes=[("Excel", "*.xlsx"), ("CSV (UTF-8)", "*.csv")],
        )
        if not ruta:
            return
        cols = [
            ("fudo_tipo", "Tipo"), ("fudo_id", "ID Fudo"), ("fudo_nombre", "Ítem Fudo"),
            ("stock_actual", "Stock Anterior"), ("delta_fudo", "Delta Ingreso"),
            ("stock_nuevo", "Stock Nuevo"), ("costo_actual", "Costo Anterior"),
            ("costo_nuevo", "Costo Nuevo"), ("metodo_costo", "Método Costo"),
        ]
        filas = [p.__dict__ for p in items]
        dest = Path(ruta)
        if dest.suffix.lower() == ".csv":
            exportar_ajustes_stock_csv(dest, cols, filas)
        else:
            exportar_ajustes_stock_excel(dest, cols, filas, titulo_hoja="Ajustes Stock Fudo")
        messagebox.showinfo("Exportado", f"Ajustes guardados en:\n{dest}", parent=self)

    # ------------------------------------------------------------------ Acciones Conteo
    def _actualizar_preview_conteo(self):
        it = self._cnt_map.get(self.var_cnt_item.get()) if hasattr(self, "_cnt_map") else None
        real = parsear_monto_ar(self.var_cnt_real.get())
        if not it or real is None:
            self.lbl_cnt_preview.configure(text="Seleccioná un ítem e ingresá el stock físico.", fg="#566573")
            return
        dif, merma = calcular_diferencia_conteo(
            float(it.get("stock_actual") or 0), real, float(it.get("costo_actual") or 0)
        )
        color = "#C0392B" if dif < 0 else ("#1E8449" if dif > 0 else "#566573")
        self.lbl_cnt_preview.configure(
            text=f"Stock Fudo: {float(it.get('stock_actual') or 0):g} → Real: {real:g} | Diferencia: {dif:+g} {it.get('unidad') or 'un'} | Impacto: ${merma:+,.2f}",
            fg=color,
        )

    def _guardar_conteo(self, *, enviar_fudo: bool):
        it = self._cnt_map.get(self.var_cnt_item.get()) if hasattr(self, "_cnt_map") else None
        if not it:
            messagebox.showwarning("Falta ítem", "Seleccioná un ingrediente o producto de Fudo.", parent=self)
            return
        real = parsear_monto_ar(self.var_cnt_real.get())
        if real is None or real < 0:
            messagebox.showwarning("Stock inválido", "Ingresá un stock físico mayor o igual a 0.", parent=self)
            return
        st_fudo = float(it.get("stock_actual") or 0)
        costo = float(it.get("costo_actual") or 0)
        dif, merma = calcular_diferencia_conteo(st_fudo, real, costo)
        motivo = self.var_cnt_motivo.get().strip() or "Ajuste conteo"
        nota = self.var_cnt_nota.get().strip()
        hoy_iso = date.today().isoformat()

        estado = "registrado"
        if enviar_fudo:
            if not messagebox.askyesno(
                "Confirmar ajuste físico en Fudo",
                f"¿Actualizar '{it['nombre']}' de {st_fudo:g} a {real:g} {it.get('unidad') or 'un'}?",
                parent=self,
            ):
                return
            res = self.fudo_api.actualizar_item_stock(it["fudo_tipo"], it["fudo_id"], stock=real)
            estado = res.estado if res.ok else ("error_permiso" if res.sin_permiso_escritura else "error_api")
            if res.ok:
                self.memoria.actualizar_item_cache_local(it["fudo_tipo"], it["fudo_id"], stock_actual=real)
                self.memoria.registrar_movimiento_stock(
                    fecha_iso=hoy_iso,
                    origen="conteo_fisico",
                    fudo_tipo=it["fudo_tipo"],
                    fudo_id=it["fudo_id"],
                    fudo_nombre=it["nombre"],
                    stock_anterior=st_fudo,
                    delta_cantidad=dif,
                    stock_nuevo=real,
                    costo_anterior=costo,
                    costo_nuevo=costo,
                    metodo_costo="mantener",
                    estado=res.estado,
                    detalle=f"{motivo}: {nota}",
                )
            else:
                messagebox.showwarning("No se pudo actualizar en Fudo", res.mensaje, parent=self)

        self.memoria.registrar_conteo_stock(
            fecha_iso=hoy_iso,
            fudo_tipo=it["fudo_tipo"],
            fudo_id=it["fudo_id"],
            fudo_nombre=it["nombre"],
            stock_fudo=st_fudo,
            stock_real=real,
            diferencia=dif,
            costo_unit=costo,
            valor_merma=merma,
            motivo=motivo,
            nota=nota,
            estado=estado,
        )
        self.var_cnt_real.set("")
        self.var_cnt_nota.set("")
        self.refrescar_todo()

    def _exportar_conteos_excel(self):
        ruta = filedialog.asksaveasfilename(
            title="Exportar conteos físicos y merma",
            defaultextension=".xlsx",
            initialfile=f"Conteos_Merma_Fudo_{date.today().isoformat()}.xlsx",
            filetypes=[("Excel", "*.xlsx")],
        )
        if not ruta:
            return
        cols = [
            ("fecha_iso", "Fecha"), ("fudo_nombre", "Ítem"),
            ("stock_fudo", "Stock Fudo"), ("stock_real", "Stock Real"),
            ("diferencia", "Diferencia"), ("valor_merma", "Merma ($)"),
            ("motivo", "Motivo"), ("nota", "Nota"), ("estado", "Estado"),
        ]
        exportar_ajustes_stock_excel(Path(ruta), cols, self.memoria.listar_conteos_stock(500), titulo_hoja="Conteos")
        messagebox.showinfo("Exportado", f"Conteos guardados en:\n{ruta}", parent=self)
