"""Vista 'Pedidos y Presupuesto': memoria de artículos, frecuencias y plan semanal para bajar deudas."""
from datetime import date, timedelta
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable, Dict, List, Optional

from .combobox_buscable import ComboboxBuscable
from .memoria import Memoria
from .planificacion import (
    EstadisticaArticuloPedido,
    EstadisticaProveedorPedido,
    ResumenPresupuestoSemanal,
    SerieSemanal,
    calcular_frecuencia_articulos,
    calcular_frecuencia_proveedores,
    calcular_plan_pagos_semanal,
    calcular_serie_semanal,
    exportar_planificacion_excel,
)
from .validaciones import parsear_monto_ar

_PERIODOS = [
    ("30 días", 30),
    ("60 días", 60),
    ("90 días", 90),
    ("Todo", 0),
]


class TabPlanificacionPedidos(ttk.Frame):
    """Panel analítico de frecuencias de pedidos (artículos/proveedores) y presupuesto semanal."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        memoria: Memoria,
        on_badges_cambiados: Optional[Callable[[], None]] = None,
    ):
        super().__init__(parent)
        self.memoria = memoria
        self.on_badges_cambiados = on_badges_cambiados

        self._stats_arts: List[EstadisticaArticuloPedido] = []
        self._stats_provs: List[EstadisticaProveedorPedido] = []
        self._serie_sem: List[SerieSemanal] = []
        self._resumen: Optional[ResumenPresupuestoSemanal] = None
        self._provs_atrasados = 0

        self._construir_ui()
        self._cargar_preferencias()
        self.refrescar()

    @property
    def proveedores_atrasados(self) -> int:
        return self._provs_atrasados

    def _construir_ui(self):
        # 1. KPIs superiores
        top = ttk.Frame(self, padding=(10, 8, 10, 4))
        top.pack(fill="x")

        self._kpi_vars: Dict[str, tk.StringVar] = {}
        self._kpi_lbls: Dict[str, tk.Label] = {}
        for key, titulo, fg in (
            ("compra", "Compra corriente / sem.", "#1B4F72"),
            ("deuda", "Deuda Cta. Cte. total", "#922B21"),
            ("cuota", "Cuota deuda / sem.", "#B9770E"),
            ("total", "Total a destinar / sem.", "#1E8449"),
            ("disp", "Vs. presupuesto disp.", "#566573"),
        ):
            card = tk.Frame(top, bg="#FFFFFF", highlightbackground="#D5D8DC", highlightthickness=1, padx=10, pady=6)
            card.pack(side="left", padx=(0, 8))
            tk.Label(card, text=titulo, bg="#FFFFFF", fg="#566573", font=("Segoe UI", 8)).pack(anchor="w")
            v = tk.StringVar(value="$0")
            self._kpi_vars[key] = v
            lbl = tk.Label(card, textvariable=v, bg="#FFFFFF", fg=fg, font=("Segoe UI", 12, "bold"))
            lbl.pack(anchor="w")
            self._kpi_lbls[key] = lbl

        # 2. Barra de controles del simulador
        ctrl = ttk.LabelFrame(self, text=" Simulador de Presupuesto Semanal y Período ", padding=8)
        ctrl.pack(fill="x", padx=10, pady=(2, 4))

        ttk.Label(ctrl, text="Período:").pack(side="left")
        self.var_periodo = tk.StringVar(value="60 días")
        cmb_per = ttk.Combobox(ctrl, textvariable=self.var_periodo, values=[p[0] for p in _PERIODOS], state="readonly", width=10)
        cmb_per.pack(side="left", padx=(4, 10))
        cmb_per.bind("<<ComboboxSelected>>", lambda _e: self._recalcular_y_guardar())

        ttk.Label(ctrl, text="Bajar deuda (%):").pack(side="left")
        self.var_pct_deuda = tk.StringVar(value="100")
        cmb_pct = ttk.Combobox(ctrl, textvariable=self.var_pct_deuda, values=["25", "50", "75", "100"], state="readonly", width=6)
        cmb_pct.pack(side="left", padx=(4, 10))
        cmb_pct.bind("<<ComboboxSelected>>", lambda _e: self._recalcular_y_guardar())

        ttk.Label(ctrl, text="Plazo (sem.):").pack(side="left")
        self.var_horizonte = tk.IntVar(value=8)
        spn_h = ttk.Spinbox(ctrl, from_=1, to=52, textvariable=self.var_horizonte, width=5)
        spn_h.pack(side="left", padx=(4, 10))

        ttk.Label(ctrl, text="Presupuesto disp. $/sem:").pack(side="left")
        self.var_presupuesto_disp = tk.StringVar(value="")
        ent_disp = ttk.Entry(ctrl, textvariable=self.var_presupuesto_disp, width=14)
        ent_disp.pack(side="left", padx=(4, 10))
        ent_disp.bind("<Return>", lambda _e: self._recalcular_y_guardar())

        ttk.Button(ctrl, text="↻ Recalcular", style="Primary.TButton", command=self._recalcular_y_guardar).pack(side="left", padx=4)
        ttk.Button(ctrl, text="📤 Exportar Plan (Excel)", command=self._exportar_excel).pack(side="right", padx=2)

        # 3. Sub-pestañas
        self.sub_nb = ttk.Notebook(self)
        self.sub_nb.pack(fill="both", expand=True, padx=10, pady=(4, 8))

        self.sub_pres = ttk.Frame(self.sub_nb)
        self.sub_provs = ttk.Frame(self.sub_nb)
        self.sub_arts = ttk.Frame(self.sub_nb)
        self.sub_sem = ttk.Frame(self.sub_nb)

        self.sub_nb.add(self.sub_pres, text="💰 Presupuesto y Deudas")
        self.sub_nb.add(self.sub_provs, text="🏢 Frecuencia Proveedores")
        self.sub_nb.add(self.sub_arts, text="🛒 Memoria de Artículos")
        self.sub_nb.add(self.sub_sem, text="📅 Histórico por Semana")

        self._construir_sub_presupuesto()
        self._construir_sub_proveedores()
        self._construir_sub_articulos()
        self._construir_sub_semanas()

    # ------------------------------------------------------------------ Sub 1: Presupuesto y Deudas
    def _construir_sub_presupuesto(self):
        f = self.sub_pres
        cont = ttk.Frame(f, padding=(6, 6, 6, 2))
        cont.pack(fill="both", expand=True)

        cols = ("prio", "prov", "frec", "compra", "deuda", "fuente", "sem_deuda", "cuota", "total", "manual")
        self.tree_pres = ttk.Treeview(cont, columns=cols, show="headings", selectmode="browse")
        for cid, tit, w, anc in (
            ("prio", "Prioridad", 72, "center"),
            ("prov", "Proveedor", 200, "w"),
            ("frec", "Frecuencia", 100, "center"),
            ("compra", "Compra $/sem", 105, "e"),
            ("deuda", "Deuda Cta. Cte.", 115, "e"),
            ("fuente", "Fuente", 65, "center"),
            ("sem_deuda", "Sem. deuda", 78, "center"),
            ("cuota", "Cuota deuda/sem", 110, "e"),
            ("total", "Total $/sem", 110, "e"),
            ("manual", "Meta manual", 82, "center"),
        ):
            self.tree_pres.heading(cid, text=tit)
            self.tree_pres.column(cid, width=w, anchor=anc)
        self.tree_pres.tag_configure("Alta", background="#FDEDEC", foreground="#922B21")
        self.tree_pres.tag_configure("Media", background="#FCF3CF", foreground="#7D6608")
        self.tree_pres.tag_configure("Normal", foreground="#1E8449")
        self.tree_pres.bind("<Double-1>", lambda _e: self._editar_meta_seleccionada())

        sy = ttk.Scrollbar(cont, orient="vertical", command=self.tree_pres.yview)
        self.tree_pres.configure(yscrollcommand=sy.set)
        self.tree_pres.pack(side="left", fill="both", expand=True)
        sy.pack(side="right", fill="y")

        btns = ttk.Frame(f, padding=6)
        btns.pack(fill="x")
        ttk.Button(btns, text="✏️ Fijar meta manual $/sem...", command=self._editar_meta_seleccionada).pack(side="left", padx=2)
        ttk.Button(btns, text="↩ Volver a cálculo automático", command=self._quitar_meta_seleccionada).pack(side="left", padx=6)
        self.lbl_resumen_disp = tk.Label(btns, text="", bg="#F8F9F9", fg="#566573", font=("Segoe UI", 8, "bold"))
        self.lbl_resumen_disp.pack(side="right", padx=6)

    # ------------------------------------------------------------------ Sub 2: Frecuencia Proveedores
    def _construir_sub_proveedores(self):
        f = self.sub_provs
        cont = ttk.Frame(f, padding=6)
        cont.pack(fill="both", expand=True)

        cols = ("prov", "pedidos", "cada", "frec_det", "frec_esp", "dias", "ticket", "sem", "mes", "ultima", "prox", "estado")
        self.tree_frec_prov = ttk.Treeview(cont, columns=cols, show="headings", selectmode="browse")
        for cid, tit, w, anc in (
            ("prov", "Proveedor", 180, "w"),
            ("pedidos", "Ped.", 48, "center"),
            ("cada", "Cada (d)", 68, "center"),
            ("frec_det", "Detectada", 95, "center"),
            ("frec_esp", "Esperada", 85, "center"),
            ("dias", "Días hab.", 95, "center"),
            ("ticket", "Ticket prom.", 95, "e"),
            ("sem", "$/Semana", 95, "e"),
            ("mes", "$/Mes proy.", 100, "e"),
            ("ultima", "Última", 88, "center"),
            ("prox", "Próx. est.", 88, "center"),
            ("estado", "Estado", 90, "center"),
        ):
            self.tree_frec_prov.heading(cid, text=tit)
            self.tree_frec_prov.column(cid, width=w, anchor=anc)
        self.tree_frec_prov.tag_configure("Atrasado", background="#FDEDEC", foreground="#922B21")
        self.tree_frec_prov.tag_configure("Pedir pronto", background="#FCF3CF", foreground="#7D6608")
        self.tree_frec_prov.tag_configure("En fecha", foreground="#1E8449")

        sy = ttk.Scrollbar(cont, orient="vertical", command=self.tree_frec_prov.yview)
        self.tree_frec_prov.configure(yscrollcommand=sy.set)
        self.tree_frec_prov.pack(side="left", fill="both", expand=True)
        sy.pack(side="right", fill="y")

    # ------------------------------------------------------------------ Sub 3: Memoria de Artículos
    def _construir_sub_articulos(self):
        f = self.sub_arts
        bar = ttk.Frame(f, padding=6)
        bar.pack(fill="x")

        ttk.Label(bar, text="Buscar artículo:").pack(side="left")
        self.var_art_buscar = tk.StringVar()
        self.var_art_buscar.trace_add("write", lambda *_: self._repintar_articulos())
        ttk.Entry(bar, textvariable=self.var_art_buscar, width=22).pack(side="left", padx=(4, 10))

        ttk.Label(bar, text="Proveedor:").pack(side="left")
        self.var_art_prov = tk.StringVar(value="Todos")
        self.cmb_art_prov = ComboboxBuscable(
            bar,
            textvariable=self.var_art_prov,
            permitir_nuevo=False,
            valor_vacio_default="Todos",
            width=22,
        )
        self.cmb_art_prov.pack(side="left", padx=(4, 10))
        self.cmb_art_prov.bind("<<ComboboxSelected>>", lambda _e: self._repintar_articulos())

        self.var_art_urgentes = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            bar,
            text="Solo atrasados / pedir pronto",
            variable=self.var_art_urgentes,
            command=self._repintar_articulos,
        ).pack(side="left", padx=4)

        cont = ttk.Frame(f, padding=(6, 0, 6, 6))
        cont.pack(fill="both", expand=True)
        cols = ("art", "prov", "pedidos", "cada", "frec", "cant_ped", "cant_sem", "gasto_sem", "ultima", "prox", "estado")
        self.tree_frec_art = ttk.Treeview(cont, columns=cols, show="headings", selectmode="browse")
        for cid, tit, w, anc in (
            ("art", "Artículo", 190, "w"),
            ("prov", "Proveedor princ.", 145, "w"),
            ("pedidos", "Ped.", 46, "center"),
            ("cada", "Cada (d)", 68, "center"),
            ("frec", "Frecuencia", 95, "center"),
            ("cant_ped", "Cant./ped.", 82, "e"),
            ("cant_sem", "Cant./sem.", 82, "e"),
            ("gasto_sem", "$/Semana", 95, "e"),
            ("ultima", "Última", 88, "center"),
            ("prox", "Próx. est.", 88, "center"),
            ("estado", "Estado", 92, "center"),
        ):
            self.tree_frec_art.heading(cid, text=tit)
            self.tree_frec_art.column(cid, width=w, anchor=anc)
        self.tree_frec_art.tag_configure("Atrasado", background="#FDEDEC", foreground="#922B21")
        self.tree_frec_art.tag_configure("Pedir pronto", background="#FCF3CF", foreground="#7D6608")
        self.tree_frec_art.tag_configure("En fecha", foreground="#1E8449")

        sy = ttk.Scrollbar(cont, orient="vertical", command=self.tree_frec_art.yview)
        self.tree_frec_art.configure(yscrollcommand=sy.set)
        self.tree_frec_art.pack(side="left", fill="both", expand=True)
        sy.pack(side="right", fill="y")

    # ------------------------------------------------------------------ Sub 4: Histórico por Semana
    def _construir_sub_semanas(self):
        f = self.sub_sem
        cont = ttk.Frame(f, padding=6)
        cont.pack(fill="both", expand=True)

        cols = ("semana", "rango", "pedidos", "provs", "total", "var", "top_prov")
        self.tree_semanas = ttk.Treeview(cont, columns=cols, show="headings", selectmode="browse")
        for cid, tit, w, anc in (
            ("semana", "Semana ISO", 100, "center"),
            ("rango", "Rango (Lun-Dom)", 130, "center"),
            ("pedidos", "Pedidos", 75, "center"),
            ("provs", "Proveedores", 90, "center"),
            ("total", "Total ($)", 125, "e"),
            ("var", "Var. vs prom.", 105, "center"),
            ("top_prov", "Mayor proveedor", 220, "w"),
        ):
            self.tree_semanas.heading(cid, text=tit)
            self.tree_semanas.column(cid, width=w, anchor=anc)
        self.tree_semanas.tag_configure("alta", foreground="#922B21")
        self.tree_semanas.tag_configure("baja", foreground="#1E8449")

        sy = ttk.Scrollbar(cont, orient="vertical", command=self.tree_semanas.yview)
        self.tree_semanas.configure(yscrollcommand=sy.set)
        self.tree_semanas.pack(side="left", fill="both", expand=True)
        sy.pack(side="right", fill="y")

    # ------------------------------------------------------------------ Preferencias & Cálculo
    def _cargar_preferencias(self):
        dias = self.memoria.obtener_config_app("plan_periodo_dias")
        if dias is not None:
            for lbl, d in _PERIODOS:
                if str(d) == str(dias):
                    self.var_periodo.set(lbl)
                    break
        pct = self.memoria.obtener_config_app("plan_pct_reduccion")
        if pct in ("25", "50", "75", "100"):
            self.var_pct_deuda.set(pct)
        horiz = self.memoria.obtener_config_app("plan_horizonte_semanas")
        if horiz:
            try:
                self.var_horizonte.set(max(1, min(52, int(horiz))))
            except ValueError:
                pass
        disp = self.memoria.obtener_config_app("plan_presupuesto_disp")
        if disp:
            self.var_presupuesto_disp.set(disp)

    def _periodo_dias(self) -> int:
        mapa = dict(_PERIODOS)
        return int(mapa.get(self.var_periodo.get(), 60))

    def _recalcular_y_guardar(self):
        dias = self._periodo_dias()
        self.memoria.guardar_config_app("plan_periodo_dias", dias)
        self.memoria.guardar_config_app("plan_pct_reduccion", self.var_pct_deuda.get())
        try:
            horiz = max(1, min(52, int(self.var_horizonte.get())))
        except (ValueError, tk.TclError):
            horiz = 8
            self.var_horizonte.set(horiz)
        self.memoria.guardar_config_app("plan_horizonte_semanas", horiz)
        self.memoria.guardar_config_app("plan_presupuesto_disp", self.var_presupuesto_disp.get().strip())
        self.refrescar()

    def refrescar(self):
        hoy = date.today()
        dias = self._periodo_dias()
        desde_iso = (hoy - timedelta(days=dias - 1)).isoformat() if dias > 0 else None
        hasta_iso = hoy.isoformat()

        comps = self.memoria.listar_comprobantes(desde_iso=desde_iso, hasta_iso=hasta_iso, limite=5000)
        comps_todos = self.memoria.listar_comprobantes(limite=5000)
        arts = self.memoria.listar_articulos_para_planificacion(desde_iso=desde_iso, limite=10000)
        provs_mem = self.memoria.listar_proveedores_memoria()
        provs_fudo = self.memoria.listar_proveedores_fudo_cache()
        metas = self.memoria.listar_metas_plan_proveedores()

        try:
            horiz = max(1, int(self.var_horizonte.get()))
        except (ValueError, tk.TclError):
            horiz = 8
        pct = float(self.var_pct_deuda.get() or 100.0)
        disp_raw = self.var_presupuesto_disp.get().strip()
        disp_val = parsear_monto_ar(disp_raw) if disp_raw else None

        self._stats_provs = calcular_frecuencia_proveedores(
            comps, provs_mem, provs_fudo, desde_iso=desde_iso, hasta_iso=hasta_iso, hoy=hoy
        )
        self._stats_arts = calcular_frecuencia_articulos(arts, desde_iso=desde_iso, hasta_iso=hasta_iso, hoy=hoy)
        self._serie_sem = calcular_serie_semanal(comps_todos, hoy=hoy, semanas=12)
        self._resumen = calcular_plan_pagos_semanal(
            self._stats_provs,
            metas_manuales=metas,
            horizonte_semanas=horiz,
            pct_reduccion_deuda=pct,
            presupuesto_disponible=disp_val,
        )
        self._provs_atrasados = sum(1 for p in self._stats_provs if p.estado_pedido == "Atrasado")

        self._repintar_kpis()
        self._repintar_presupuesto()
        self._repintar_proveedores()
        provs_art = ["Todos"] + sorted({a.proveedor_principal for a in self._stats_arts}, key=str.lower)
        self.cmb_art_prov["values"] = provs_art
        if self.var_art_prov.get() not in provs_art:
            self.var_art_prov.set("Todos")
        self._repintar_articulos()
        self._repintar_semanas()

        if self.on_badges_cambiados:
            self.on_badges_cambiados()

    def _repintar_kpis(self):
        r = self._resumen
        if not r:
            return
        self._kpi_vars["compra"].set(f"${r.total_compra_semanal:,.0f}")
        self._kpi_vars["deuda"].set(f"${r.total_deuda:,.0f}")
        self._kpi_vars["cuota"].set(f"${r.total_cuota_deuda_semanal:,.0f}")
        self._kpi_vars["total"].set(f"${r.total_objetivo_semanal:,.0f}")
        if r.diferencia_vs_disponible is not None:
            dif = r.diferencia_vs_disponible
            self._kpi_vars["disp"].set(f"${dif:+,.0f}")
            self._kpi_lbls["disp"].configure(fg="#1E8449" if dif >= 0 else "#C0392B")
            if r.semanas_estimadas_con_disponible is not None:
                self.lbl_resumen_disp.configure(
                    text=f"Con ${r.presupuesto_disponible:,.0f}/sem, bajás el {r.pct_reduccion_deuda:g}% en ~{r.semanas_estimadas_con_disponible} sem.",
                    fg="#1E8449" if dif >= 0 else "#B9770E",
                )
            elif dif < 0:
                self.lbl_resumen_disp.configure(
                    text=f"Faltan ${abs(dif):,.0f}/sem para cubrir la meta actual.",
                    fg="#C0392B",
                )
            else:
                self.lbl_resumen_disp.configure(text="")
        else:
            self._kpi_vars["disp"].set("Sin definir")
            self._kpi_lbls["disp"].configure(fg="#566573")
            self.lbl_resumen_disp.configure(text="")

    def _repintar_presupuesto(self):
        for it in self.tree_pres.get_children():
            self.tree_pres.delete(it)
        if not self._resumen:
            return
        for f in self._resumen.filas:
            self.tree_pres.insert(
                "",
                "end",
                iid=f.proveedor_norm,
                values=(
                    f.prioridad,
                    f.proveedor_nombre,
                    f.frecuencia,
                    f"${f.compra_semanal_est:,.2f}",
                    f"${f.saldo_deuda:,.2f}",
                    f.fuente_deuda,
                    f"{f.semanas_deuda:g}" if f.semanas_deuda > 0 else "-",
                    f"${f.cuota_deuda_semanal:,.2f}",
                    f"${f.pago_semanal_objetivo:,.2f}",
                    "Sí" if f.es_meta_manual else "No",
                ),
                tags=(f.prioridad,),
            )

    def _repintar_proveedores(self):
        for it in self.tree_frec_prov.get_children():
            self.tree_frec_prov.delete(it)
        for p in self._stats_provs:
            tag = p.estado_pedido if p.estado_pedido in ("Atrasado", "Pedir pronto", "En fecha") else ""
            self.tree_frec_prov.insert(
                "",
                "end",
                values=(
                    p.proveedor_nombre,
                    p.pedidos_count,
                    f"{p.gap_mediana_dias:g}" if p.gap_mediana_dias is not None else "-",
                    p.frecuencia_detectada,
                    p.frecuencia_esperada,
                    p.dias_habituales,
                    f"${p.ticket_promedio:,.0f}",
                    f"${p.gasto_semanal_prom:,.0f}",
                    f"${p.gasto_mensual_proy:,.0f}",
                    p.ultima_compra_iso,
                    p.proxima_estimada_iso or "-",
                    p.estado_pedido,
                ),
                tags=(tag,) if tag else (),
            )

    def _repintar_articulos(self):
        for it in self.tree_frec_art.get_children():
            self.tree_frec_art.delete(it)
        filtro_t = self.var_art_buscar.get().strip().lower()
        filtro_p = self.var_art_prov.get()
        solo_urg = bool(self.var_art_urgentes.get())

        for a in self._stats_arts:
            if filtro_p != "Todos" and a.proveedor_principal != filtro_p:
                continue
            if solo_urg and a.estado_pedido not in ("Atrasado", "Pedir pronto"):
                continue
            if filtro_t and filtro_t not in a.nombre_mostrar.lower() and filtro_t not in a.producto_normalizado:
                continue
            tag = a.estado_pedido if a.estado_pedido in ("Atrasado", "Pedir pronto", "En fecha") else ""
            self.tree_frec_art.insert(
                "",
                "end",
                values=(
                    a.nombre_mostrar,
                    a.proveedor_principal,
                    a.total_pedidos,
                    f"{a.gap_mediana_dias:g}" if a.gap_mediana_dias is not None else "-",
                    a.frecuencia_label,
                    f"{a.cantidad_prom_pedido:g} {a.unidad_medida}",
                    f"{a.cantidad_semanal_prom:g} {a.unidad_medida}",
                    f"${a.gasto_semanal_prom:,.0f}",
                    a.ultima_compra_iso,
                    a.proxima_estimada_iso or "-",
                    a.estado_pedido,
                ),
                tags=(tag,) if tag else (),
            )

    def _repintar_semanas(self):
        for it in self.tree_semanas.get_children():
            self.tree_semanas.delete(it)
        for s in self._serie_sem:
            var_txt = f"{s.variacion_vs_promedio_pct:+.1f}%" if s.total_gasto > 0 else "-"
            tag = "alta" if s.variacion_vs_promedio_pct >= 15 else ("baja" if 0 < s.total_gasto and s.variacion_vs_promedio_pct <= -15 else "")
            self.tree_semanas.insert(
                "",
                "end",
                values=(
                    s.semana_iso,
                    s.rango_label,
                    s.cantidad_pedidos,
                    s.cantidad_proveedores,
                    f"${s.total_gasto:,.0f}",
                    var_txt,
                    s.top_proveedor,
                ),
                tags=(tag,) if tag else (),
            )

    # ------------------------------------------------------------------ Acciones Meta Manual & Excel
    def _editar_meta_seleccionada(self):
        sel = self.tree_pres.selection()
        if not sel or not self._resumen:
            messagebox.showinfo("Sin selección", "Seleccioná un proveedor de la tabla.", parent=self)
            return
        fila = next((f for f in self._resumen.filas if f.proveedor_norm == sel[0]), None)
        if not fila:
            return

        dlg = tk.Toplevel(self)
        dlg.title(f"Meta semanal — {fila.proveedor_nombre}")
        dlg.geometry("380x210")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()
        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill="both", expand=True)

        ttk.Label(frm, text=f"Pago semanal objetivo ($/sem) para {fila.proveedor_nombre}:").pack(anchor="w")
        v_meta = tk.StringVar(value=f"{fila.pago_semanal_objetivo:.2f}")
        ent = ttk.Entry(frm, textvariable=v_meta, width=18)
        ent.pack(anchor="w", pady=(4, 8))
        ent.focus_set()

        ttk.Label(frm, text="Nota (opcional):").pack(anchor="w")
        v_nota = tk.StringVar(value=fila.nota)
        ttk.Entry(frm, textvariable=v_nota, width=38).pack(fill="x", pady=(4, 10))

        def _ok():
            val = parsear_monto_ar(v_meta.get())
            if val is None or val < 0:
                messagebox.showwarning("Valor inválido", "Ingresá un monto >= 0.", parent=dlg)
                return
            self.memoria.guardar_meta_plan_proveedor(fila.proveedor_nombre, pago_semanal_meta=val, nota=v_nota.get())
            dlg.destroy()
            self.refrescar()

        ttk.Button(frm, text="Guardar meta", style="Primary.TButton", command=_ok).pack(anchor="e")

    def _quitar_meta_seleccionada(self):
        sel = self.tree_pres.selection()
        if not sel or not self._resumen:
            return
        fila = next((f for f in self._resumen.filas if f.proveedor_norm == sel[0]), None)
        if not fila:
            return
        self.memoria.eliminar_meta_plan_proveedor(fila.proveedor_nombre)
        self.refrescar()

    def _exportar_excel(self):
        if not self._resumen:
            return
        ruta = filedialog.asksaveasfilename(
            title="Exportar plan de pedidos y presupuesto semanal",
            defaultextension=".xlsx",
            initialfile=f"Plan_Pedidos_Presupuesto_{date.today().isoformat()}.xlsx",
            filetypes=[("Excel", "*.xlsx")],
        )
        if not ruta:
            return
        exportar_planificacion_excel(Path(ruta), self._resumen, self._stats_provs, self._stats_arts, self._serie_sem)
        messagebox.showinfo("Exportado", f"Plan Excel guardado en:\n{ruta}", parent=self)
