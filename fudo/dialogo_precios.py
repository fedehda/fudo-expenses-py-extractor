"""Diálogos de auditoría masiva de escala (x100/x1000) y unificación de productos."""
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable, List, Optional

from .config import Config
from .escala_precios import AnomaliaHistorica, detectar_anomalias_escala_en_memoria
from .memoria import Memoria


class DialogoAuditarEscala(tk.Toplevel):
    """Escanea precios e importes sospechosos (con ceros de menos) en memoria.db y los corrige en lote."""

    def __init__(
        self,
        parent: tk.Misc,
        memoria: Memoria,
        on_actualizado: Optional[Callable[[], None]] = None,
    ):
        super().__init__(parent)
        self.memoria = memoria
        self.on_actualizado = on_actualizado
        self._anomalias: List[AnomaliaHistorica] = []

        self.title("Auditoría y Limpieza de Escala (×100 / ×1000)")
        self.geometry("980x540")
        self.minsize(820, 420)
        self.configure(bg="#F8F9F9")
        self.transient(parent)
        self.grab_set()

        self._construir_ui()
        self._cargar_anomalias()
        self.focus_set()

    def _construir_ui(self):
        ttk.Label(
            self,
            text="Detecta precios unitarios y totales de facturas que quedaron con ceros de menos respecto al historial o la escala ARS.\n"
                 "Seleccioná filas individuales o corregí todo el listado en un clic.",
            padding=10,
            justify="left",
        ).pack(anchor="w")

        self.lbl_resumen = ttk.Label(self, text="", font=("Segoe UI", 9, "bold"), padding=(10, 0, 10, 6))
        self.lbl_resumen.pack(anchor="w")

        cont = ttk.Frame(self, padding=(10, 0, 10, 6))
        cont.pack(fill="both", expand=True)

        cols = ("tipo", "fecha", "proveedor", "producto", "actual", "mediana", "factor", "corregido", "razon")
        self.tree = ttk.Treeview(cont, columns=cols, show="headings", selectmode="extended")
        for c, tit, w, anc in (
            ("tipo", "Tipo", 80, "center"),
            ("fecha", "Fecha", 85, "center"),
            ("proveedor", "Proveedor", 145, "w"),
            ("producto", "Producto / Archivo", 175, "w"),
            ("actual", "Valor Actual", 90, "e"),
            ("mediana", "Mediana Ref.", 90, "e"),
            ("factor", "Factor", 60, "center"),
            ("corregido", "Nuevo Valor", 95, "e"),
            ("razon", "Motivo", 180, "w"),
        ):
            self.tree.heading(c, text=tit)
            self.tree.column(c, width=w, anchor=anc)

        sy = ttk.Scrollbar(cont, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sy.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sy.pack(side="right", fill="y")

        footer = tk.Frame(self, bg="#EAEDED", pady=8)
        footer.pack(fill="x", side="bottom", padx=10, pady=(4, 8))

        ttk.Button(footer, text="🔄 Re-analizar", command=self._cargar_anomalias).pack(side="left", padx=6)
        ttk.Button(footer, text="✔ Corregir Seleccionados", command=self._corregir_seleccionados).pack(side="left", padx=4)
        ttk.Button(footer, text="✔ Corregir Todos", style="Primary.TButton", command=self._corregir_todos).pack(side="left", padx=6)
        ttk.Button(footer, text="Cerrar", command=self.destroy).pack(side="right", padx=8)

    def _cargar_anomalias(self):
        for it in self.tree.get_children():
            self.tree.delete(it)
        self._anomalias = detectar_anomalias_escala_en_memoria(
            self.memoria,
            umbral_monto_bajo=Config.umbral_monto_sospechoso,
        )
        self.lbl_resumen.config(text=f"Anomalías detectadas: {len(self._anomalias)}")
        for idx, a in enumerate(self._anomalias):
            med_txt = f"${a.mediana_ref:,.2f}" if a.mediana_ref > 0 else "-"
            self.tree.insert(
                "",
                "end",
                iid=str(idx),
                values=(
                    "Artículo" if a.tipo == "articulo" else "Factura",
                    a.fecha,
                    a.proveedor,
                    a.producto,
                    f"${a.valor_actual:,.2f}",
                    med_txt,
                    f"×{a.factor_sugerido}",
                    f"${a.valor_sugerido:,.2f}",
                    a.razon,
                ),
            )

    def _aplicar_lista(self, indices: List[int]):
        if not indices:
            messagebox.showinfo("Aviso", "No hay anomalías seleccionadas para corregir.", parent=self)
            return
        corregidos = 0
        for idx in indices:
            a = self._anomalias[idx]
            if a.tipo == "articulo":
                if self.memoria.escalar_articulo_historico(int(a.registro_id), a.factor_sugerido):
                    corregidos += 1
            else:
                if self.memoria.escalar_comprobante(str(a.registro_id), a.factor_sugerido, escalar_articulos=False):
                    corregidos += 1
        self._cargar_anomalias()
        if self.on_actualizado:
            self.on_actualizado()
        messagebox.showinfo("Corrección aplicada", f"Se corrigieron {corregidos} registros en memoria.db.", parent=self)

    def _corregir_seleccionados(self):
        sel = [int(i) for i in self.tree.selection()]
        self._aplicar_lista(sel)

    def _corregir_todos(self):
        if not self._anomalias:
            messagebox.showinfo("Sin anomalías", "No quedan anomalías para corregir.", parent=self)
            return
        if not messagebox.askyesno(
            "Confirmar corrección masiva",
            f"¿Aplicar los factores sugeridos (×100 / ×1000) a los {len(self._anomalias)} registros?",
            parent=self,
        ):
            return
        self._aplicar_lista(list(range(len(self._anomalias))))


class DialogoUnificarProductos(tk.Toplevel):
    """Permite fusionar nombres duplicados o equivalentes de un mismo producto en el histórico."""

    def __init__(
        self,
        parent: tk.Misc,
        memoria: Memoria,
        producto_preseleccionado: Optional[str] = None,
        on_actualizado: Optional[Callable[[], None]] = None,
    ):
        super().__init__(parent)
        self.memoria = memoria
        self.producto_preseleccionado = producto_preseleccionado
        self.on_actualizado = on_actualizado
        self._todos_prods: List[str] = []

        self.title("Unificar Productos Duplicados / Sinónimos")
        self.geometry("680x560")
        self.minsize(580, 460)
        self.configure(bg="#F8F9F9")
        self.transient(parent)
        self.grab_set()

        self._construir_ui()
        self._cargar_datos()
        self.focus_set()

    def _construir_ui(self):
        top = ttk.LabelFrame(self, text=" 1. Seleccionar productos a agrupar ", padding=8)
        top.pack(fill="both", expand=True, padx=10, pady=(8, 4))

        bar = ttk.Frame(top)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Label(bar, text="Filtrar:").pack(side="left")
        self.var_filtro = tk.StringVar()
        self.var_filtro.trace_add("write", lambda *_: self._filtrar_lista())
        ttk.Entry(bar, textvariable=self.var_filtro, width=30).pack(side="left", padx=6)
        ttk.Label(bar, text="(Ctrl + clic para elegir varios)", foreground="#566573").pack(side="left")

        cont_lb = ttk.Frame(top)
        cont_lb.pack(fill="both", expand=True)
        self.listbox = tk.Listbox(cont_lb, selectmode="extended", font=("Segoe UI", 9), exportselection=False)
        sy = ttk.Scrollbar(cont_lb, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=sy.set)
        self.listbox.pack(side="left", fill="both", expand=True)
        sy.pack(side="right", fill="y")

        mid = ttk.LabelFrame(self, text=" 2. Nombre Unificado (Canónico) ", padding=8)
        mid.pack(fill="x", padx=10, pady=4)

        self.var_canonico = tk.StringVar(value=self.producto_preseleccionado or "")
        ttk.Label(mid, text="Nombre destino:").pack(side="left")
        ttk.Entry(mid, textvariable=self.var_canonico, width=34).pack(side="left", padx=8, fill="x", expand=True)
        ttk.Button(mid, text="🔗 Unificar Seleccionados", style="Primary.TButton", command=self._on_unificar).pack(side="right", padx=4)

        bot = ttk.LabelFrame(self, text=" Reglas de Unificación Guardadas (Alias activos) ", padding=8)
        bot.pack(fill="both", expand=False, padx=10, pady=(4, 8))

        cols = ("origen", "canonico")
        self.tree_alias = ttk.Treeview(bot, columns=cols, show="headings", height=5, selectmode="browse")
        self.tree_alias.heading("origen", text="Nombre Detectado")
        self.tree_alias.heading("canonico", text="Agrupado Como")
        self.tree_alias.column("origen", width=260)
        self.tree_alias.column("canonico", width=260)
        self.tree_alias.pack(side="left", fill="both", expand=True)

        f_btn_al = ttk.Frame(bot)
        f_btn_al.pack(side="right", fill="y", padx=(6, 0))
        ttk.Button(f_btn_al, text="🗑 Quitar Alias", command=self._quitar_alias).pack(pady=4)
        ttk.Button(f_btn_al, text="Cerrar", command=self.destroy).pack(side="bottom", pady=4)

    def _cargar_datos(self):
        resumenes = self.memoria.consultar_resumen_productos()
        self._todos_prods = sorted({r.producto_normalizado for r in resumenes if r.producto_normalizado})
        self._filtrar_lista()

        for it in self.tree_alias.get_children():
            self.tree_alias.delete(it)
        for orig, canon in self.memoria.listar_alias_productos().items():
            self.tree_alias.insert("", "end", iid=orig, values=(orig, canon))

    def _filtrar_lista(self):
        q = self.var_filtro.get().strip().lower()
        self.listbox.delete(0, "end")
        for p in self._todos_prods:
            if not q or q in p.lower():
                self.listbox.insert("end", p)
                if self.producto_preseleccionado and p == self.producto_preseleccionado:
                    idx = self.listbox.size() - 1
                    self.listbox.selection_set(idx)

    def _on_unificar(self):
        idxs = self.listbox.curselection()
        elegidos = [self.listbox.get(i) for i in idxs]
        canon = self.var_canonico.get().strip()
        if not elegidos:
            messagebox.showwarning("Sin selección", "Seleccioná al menos un producto de la lista.", parent=self)
            return
        if not canon:
            messagebox.showwarning("Falta nombre", "Ingresá el nombre unificado destino.", parent=self)
            return
        afectados = self.memoria.unificar_productos(elegidos, canon)
        self._cargar_datos()
        if self.on_actualizado:
            self.on_actualizado()
        messagebox.showinfo(
            "Productos unificados",
            f"Se agruparon {len(elegidos)} variantes bajo '{canon}' ({afectados} compras actualizadas).",
            parent=self,
        )

    def _quitar_alias(self):
        sel = self.tree_alias.selection()
        if not sel:
            return
        self.memoria.eliminar_alias_producto(sel[0])
        self._cargar_datos()
