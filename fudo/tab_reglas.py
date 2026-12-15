"""Pestaña 'Reglas y Excepciones' + configuración global de fechas y duplicados."""
import json
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable, Dict, List, Optional

from .catalogo import CatalogoFudo
from .config import Config
from .dialogo_reglas import DialogoEditorRegla
from .memoria import Memoria
from .reglas import ReglaNegocio, resumir_regla_legible, simular_regla_en_historial


class TabReglasExcepciones(ttk.Frame):
    """Gestión de parámetros operativos (fechas/duplicados) y reglas de negocio."""

    def __init__(
        self,
        parent: tk.Misc,
        memoria: Memoria,
        catalogo: CatalogoFudo,
        on_reglas_cambiadas: Optional[Callable[[], None]] = None,
    ):
        super().__init__(parent)
        self.memoria = memoria
        self.catalogo = catalogo
        self.on_reglas_cambiadas = on_reglas_cambiadas
        self._reglas: List[Dict[str, Any]] = []

        self._construir_ui()
        self.refrescar()

    def _construir_ui(self):
        # 1. Parámetros globales de fechas y duplicados
        cfg_f = ttk.LabelFrame(self, text=" Parámetros Globales de Fechas y Duplicados ", padding=10)
        cfg_f.pack(fill="x", padx=10, pady=(8, 4))

        params = self.memoria.cargar_parametros_operativos(Config)
        self.var_max_dias = tk.IntVar(value=params["max_dias_antiguedad"])
        self.var_max_dias_sin_fecha = tk.IntVar(value=params.get("max_dias_sin_fecha", 7))
        self.var_conv_mes_actual = tk.BooleanVar(value=params.get("conversor_mes_actual_sin_fecha", True))
        self.var_autocorregir = tk.BooleanVar(value=params["autocorregir_ddmm"])
        self.var_dup_pct = tk.DoubleVar(value=params["duplicado_tol_monto_pct"])
        self.var_dup_abs = tk.DoubleVar(value=params["duplicado_tol_monto_abs"])
        self.var_dup_dias = tk.IntVar(value=params["duplicado_ventana_dias"])

        ttk.Label(cfg_f, text="Ventana normal máx. (días):").grid(row=0, column=0, sticky="w", padx=(0, 4), pady=3)
        ttk.Spinbox(cfg_f, from_=1, to=365, textvariable=self.var_max_dias, width=6).grid(row=0, column=1, sticky="w", padx=4)

        ttk.Label(cfg_f, text="Máx. días atrás (sin fecha):").grid(row=0, column=2, sticky="w", padx=(12, 4), pady=3)
        ttk.Spinbox(cfg_f, from_=0, to=31, textvariable=self.var_max_dias_sin_fecha, width=5).grid(row=0, column=3, sticky="w", padx=4)

        ttk.Checkbutton(
            cfg_f,
            text="Autocorregir DD/MM ↔ MM/DD",
            variable=self.var_autocorregir,
        ).grid(row=0, column=4, columnspan=2, sticky="w", padx=10)

        ttk.Checkbutton(
            cfg_f,
            text="Conversor automático a año y mes en curso cuando falte fecha (máx. 1 semana)",
            variable=self.var_conv_mes_actual,
        ).grid(row=1, column=0, columnspan=6, sticky="w", pady=2)

        ttk.Label(cfg_f, text="Duplicado probable — Tol. monto (%):").grid(row=2, column=0, sticky="w", pady=3)
        ttk.Spinbox(cfg_f, from_=0.0, to=25.0, increment=0.5, textvariable=self.var_dup_pct, width=6).grid(row=2, column=1, sticky="w", padx=4)

        ttk.Label(cfg_f, text="Tol. mínima ($):").grid(row=2, column=2, sticky="w", padx=(12, 4))
        ttk.Spinbox(cfg_f, from_=0.0, to=5000.0, increment=5.0, textvariable=self.var_dup_abs, width=8).grid(row=2, column=3, sticky="w", padx=4)

        ttk.Label(cfg_f, text="Ventana (± días):").grid(row=2, column=4, sticky="w", padx=(12, 4))
        ttk.Spinbox(cfg_f, from_=0, to=7, textvariable=self.var_dup_dias, width=5).grid(row=2, column=5, sticky="w", padx=4)

        ttk.Button(cfg_f, text="💾 Guardar Parámetros", style="Primary.TButton", command=self._guardar_params).grid(
            row=0, column=6, rowspan=3, padx=10, sticky="e"
        )
        cfg_f.columnconfigure(6, weight=1)

        # 2. Tabla de reglas de negocio
        reg_f = ttk.LabelFrame(self, text=" Reglas y Excepciones Condicionales (SI / Y / O / EXCEPTO / SI NO) ", padding=8)
        reg_f.pack(fill="both", expand=True, padx=10, pady=4)

        bar = ttk.Frame(reg_f)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Button(bar, text="➕ Nueva Regla", style="Primary.TButton", command=self._nueva_regla).pack(side="left", padx=2)
        ttk.Button(bar, text="✏️ Editar", command=self._editar_regla).pack(side="left", padx=2)
        ttk.Button(bar, text="✔/✖ Activar/Desactivar", command=self._toggle_regla).pack(side="left", padx=2)
        ttk.Button(bar, text="▲ Subir", command=lambda: self._mover_prioridad(-10)).pack(side="left", padx=2)
        ttk.Button(bar, text="▼ Bajar", command=lambda: self._mover_prioridad(10)).pack(side="left", padx=2)
        ttk.Button(bar, text="🧪 Probar", command=self._probar_regla).pack(side="left", padx=2)
        ttk.Button(bar, text="🗑 Eliminar", command=self._eliminar_regla).pack(side="left", padx=2)

        ttk.Button(bar, text="📥 Importar JSON", command=self._importar_json).pack(side="right", padx=2)
        ttk.Button(bar, text="📤 Exportar JSON", command=self._exportar_json).pack(side="right", padx=2)

        cont_t = ttk.Frame(reg_f)
        cont_t.pack(fill="both", expand=True)

        cols = ("prioridad", "estado", "nombre", "resumen")
        self.tree_reglas = ttk.Treeview(cont_t, columns=cols, show="headings", selectmode="browse")
        self.tree_reglas.heading("prioridad", text="Prioridad")
        self.tree_reglas.heading("estado", text="Estado")
        self.tree_reglas.heading("nombre", text="Nombre")
        self.tree_reglas.heading("resumen", text="Lógica (SI / EXCEPTO / ENTONCES / SI NO)")

        self.tree_reglas.column("prioridad", width=75, anchor="center")
        self.tree_reglas.column("estado", width=85, anchor="center")
        self.tree_reglas.column("nombre", width=210, anchor="w")
        self.tree_reglas.column("resumen", width=560, anchor="w")

        self.tree_reglas.tag_configure("inactiva", foreground="#7F8C8D")
        self.tree_reglas.bind("<Double-1>", lambda _e: self._editar_regla())

        sy = ttk.Scrollbar(cont_t, orient="vertical", command=self.tree_reglas.yview)
        self.tree_reglas.configure(yscrollcommand=sy.set)
        self.tree_reglas.pack(side="left", fill="both", expand=True)
        sy.pack(side="right", fill="y")

    def _guardar_params(self):
        self.memoria.guardar_config_app("max_dias_antiguedad", self.var_max_dias.get())
        self.memoria.guardar_config_app("max_dias_sin_fecha", self.var_max_dias_sin_fecha.get())
        self.memoria.guardar_config_app(
            "conversor_mes_actual_sin_fecha",
            "1" if self.var_conv_mes_actual.get() else "0",
        )
        self.memoria.guardar_config_app("autocorregir_ddmm", "1" if self.var_autocorregir.get() else "0")
        self.memoria.guardar_config_app("duplicado_tol_monto_pct", self.var_dup_pct.get())
        self.memoria.guardar_config_app("duplicado_tol_monto_abs", self.var_dup_abs.get())
        self.memoria.guardar_config_app("duplicado_ventana_dias", self.var_dup_dias.get())
        messagebox.showinfo("Parámetros guardados", "La configuración de fechas y duplicados fue actualizada.", parent=self)

    def refrescar(self):
        for it in self.tree_reglas.get_children():
            self.tree_reglas.delete(it)
        self._reglas = self.memoria.listar_reglas(solo_activas=False)
        for r in self._reglas:
            tag = () if r["activa"] else ("inactiva",)
            self.tree_reglas.insert(
                "",
                "end",
                iid=str(r["id"]),
                values=(
                    r["prioridad"],
                    "Activa" if r["activa"] else "Pausada",
                    r["nombre"],
                    resumir_regla_legible(r),
                ),
                tags=tag,
            )

    def _regla_seleccionada(self) -> Optional[Dict[str, Any]]:
        sel = self.tree_reglas.selection()
        if not sel:
            messagebox.showinfo("Aviso", "Seleccioná una regla de la lista.", parent=self)
            return None
        rid = int(sel[0])
        return next((r for r in self._reglas if int(r["id"]) == rid), None)

    def _notificar_cambio(self):
        self.refrescar()
        if self.on_reglas_cambiadas:
            self.on_reglas_cambiadas()

    def _nueva_regla(self):
        dlg = DialogoEditorRegla(self, self.catalogo, self.memoria, on_guardada=lambda _id: self._notificar_cambio())
        self.wait_window(dlg)

    def _editar_regla(self):
        r = self._regla_seleccionada()
        if not r:
            return
        dlg = DialogoEditorRegla(
            self,
            self.catalogo,
            self.memoria,
            regla_inicial=r,
            on_guardada=lambda _id: self._notificar_cambio(),
        )
        self.wait_window(dlg)

    def _toggle_regla(self):
        r = self._regla_seleccionada()
        if not r:
            return
        self.memoria.toggle_regla(int(r["id"]), not bool(r["activa"]))
        self._notificar_cambio()

    def _mover_prioridad(self, delta: int):
        r = self._regla_seleccionada()
        if not r:
            return
        nueva = max(1, int(r["prioridad"]) + delta)
        self.memoria.reordenar_prioridad_regla(int(r["id"]), nueva)
        self._notificar_cambio()

    def _probar_regla(self):
        r = self._regla_seleccionada()
        if not r:
            return
        hits = simular_regla_en_historial(ReglaNegocio.from_dict(r), self.memoria, limite=200)
        resumen = "\n".join(
            f"• {h['fecha']} | {h['proveedor']} | ${h['monto']:,.2f} ({h['archivo']})"
            for h in hits[:15]
        ) or "Ningún comprobante del historial reciente coincidió con esta regla."
        messagebox.showinfo(
            f"Prueba de Regla ({len(hits)} coincidencias)",
            resumen,
            parent=self,
        )

    def _eliminar_regla(self):
        r = self._regla_seleccionada()
        if not r:
            return
        if messagebox.askyesno("Eliminar regla", f"¿Eliminar la regla '{r['nombre']}'?", parent=self):
            self.memoria.eliminar_regla(int(r["id"]))
            self._notificar_cambio()

    def _exportar_json(self):
        if not self._reglas:
            messagebox.showinfo("Sin reglas", "No hay reglas para exportar.", parent=self)
            return
        f = filedialog.asksaveasfilename(
            title="Exportar reglas a JSON",
            defaultextension=".json",
            filetypes=[("JSON", "*.json")],
        )
        if not f:
            return
        clean = [{k: v for k, v in r.items() if k not in ("id", "creado", "actualizado")} for r in self._reglas]
        Path(f).write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
        messagebox.showinfo("Exportado", f"Se exportaron {len(clean)} reglas.", parent=self)

    def _importar_json(self):
        f = filedialog.askopenfilename(title="Importar reglas JSON", filetypes=[("JSON", "*.json")])
        if not f:
            return
        try:
            datos = json.loads(Path(f).read_text(encoding="utf-8"))
            if not isinstance(datos, list):
                raise ValueError("El archivo JSON debe contener una lista de reglas.")
            cant = 0
            for item in datos:
                if isinstance(item, dict) and item.get("condiciones_si") and item.get("acciones_entonces"):
                    item.pop("id", None)
                    self.memoria.guardar_regla(item)
                    cant += 1
            self._notificar_cambio()
            messagebox.showinfo("Importación completada", f"Se importaron {cant} reglas.", parent=self)
        except Exception as e:
            messagebox.showerror("Error al importar", f"No se pudo importar el JSON:\n{e}", parent=self)
