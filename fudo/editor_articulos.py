"""Widget embebible para editar la lista de artículos/productos de un comprobante."""
import re
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from .combobox_buscable import ComboboxBuscable
from .precios import inferir_precio_unitario, normalizar_dict_articulo
from .validaciones import parsear_monto_ar

_RE_SALDO_ANTERIOR = re.compile(
    r"\b(saldo\s+anterior|deuda\s+(?:previa|anterior)|cta\.?\s*cte\.?\s*anterior)\b",
    re.I,
)
_UNIDADES_COMUNES = ["", "un", "kg", "g", "lts", "ml", "pack", "cajon", "bolsa", "doc"]


def _fmt_dinero(val: Optional[float]) -> str:
    if val is None:
        return "-"
    return f"${val:,.2f}"


class _DialogoLineaArticulo(tk.Toplevel):
    """Diálogo modal para agregar o editar un renglón de producto dentro de un ticket."""

    def __init__(
        self,
        parent: tk.Misc,
        articulo: Optional[Dict[str, Any]] = None,
        sugerencias_articulos: Optional[Iterable[str]] = None,
    ):
        super().__init__(parent)
        self.resultado: Optional[Dict[str, Any]] = None
        es_edicion = articulo is not None
        self.title("Editar Producto del Ticket" if es_edicion else "Agregar Producto al Ticket")
        self.geometry("460x340")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        art = normalizar_dict_articulo(articulo or {})
        self.var_desc = tk.StringVar(value=art["descripcion"])
        self.var_cant = tk.StringVar(
            value=art["cantidad"]
            or (f"{art['cantidad_numerica']:g}" if art["cantidad_numerica"] is not None else "")
        )
        self.var_unid = tk.StringVar(value=art["unidad_medida"] or "")
        self.var_pu = tk.StringVar(
            value=f"{art['precio_unitario']:.2f}" if art["precio_unitario"] is not None else ""
        )
        self.var_imp_trib = tk.StringVar(
            value=f"{art['impuestos']:.2f}" if art["impuestos"] else "0.00"
        )
        self.var_imp = tk.StringVar(
            value=f"{art['importe']:.2f}" if art["importe"] is not None else ""
        )

        frm = ttk.Frame(self, padding=14)
        frm.pack(fill="both", expand=True)

        ttk.Label(frm, text="Descripción *:").grid(row=0, column=0, sticky="w", pady=4)
        sug_list = list(sugerencias_articulos or [])
        ent_desc = ComboboxBuscable(
            frm,
            textvariable=self.var_desc,
            values=sug_list,
            permitir_nuevo=True,
            width=36,
        )
        ent_desc.grid(row=0, column=1, columnspan=2, sticky="ew", pady=4)

        ttk.Label(frm, text="Cantidad:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(frm, textvariable=self.var_cant, width=16).grid(row=1, column=1, sticky="w", pady=4)

        ttk.Label(frm, text="Unidad:").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Combobox(frm, textvariable=self.var_unid, values=_UNIDADES_COMUNES, width=14).grid(
            row=2, column=1, sticky="w", pady=4
        )

        ttk.Label(frm, text="Precio Unitario ($):").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Entry(frm, textvariable=self.var_pu, width=16).grid(row=3, column=1, sticky="w", pady=4)
        ttk.Button(frm, text="🧮 Calc. P.U.", command=self._calcular_pu).grid(
            row=3, column=2, sticky="w", padx=6
        )

        ttk.Label(frm, text="Impuestos línea ($):").grid(row=4, column=0, sticky="w", pady=4)
        ttk.Entry(frm, textvariable=self.var_imp_trib, width=16).grid(row=4, column=1, sticky="w", pady=4)

        ttk.Label(frm, text="Importe Total ($):").grid(row=5, column=0, sticky="w", pady=4)
        ttk.Entry(frm, textvariable=self.var_imp, width=16).grid(row=5, column=1, sticky="w", pady=4)
        ttk.Button(frm, text="🧮 Calc. Importe", command=self._calcular_importe).grid(
            row=5, column=2, sticky="w", padx=6
        )

        ttk.Label(
            frm,
            text="Tip: usá 15000 o 15.000,00. Si este ticket tiene impuestos aparte, podés sumarlos acá.",
            foreground="#566573",
            wraplength=420,
        ).grid(row=6, column=0, columnspan=3, sticky="w", pady=(8, 10))

        btns = ttk.Frame(frm)
        btns.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        ttk.Button(btns, text="Cancelar", command=self.destroy).pack(side="right", padx=4)
        ttk.Button(btns, text="Aceptar", style="Primary.TButton", command=self._aceptar).pack(
            side="right", padx=4
        )

        frm.columnconfigure(1, weight=1)
        self.bind("<Return>", lambda _e: self._aceptar())
        self.bind("<Escape>", lambda _e: self.destroy())
        ent_desc.focus_set()

    def _parse_campo_num(self, raw: str, nombre: str) -> Tuple[bool, Optional[float]]:
        txt = raw.strip()
        if not txt:
            return True, None
        val = parsear_monto_ar(txt)
        if val is None or val < 0:
            messagebox.showwarning(
                "Dato numérico inválido",
                f"El campo '{nombre}' debe ser un número mayor o igual a 0.",
                parent=self,
            )
            return False, None
        return True, val

    def _calcular_importe(self):
        ok_c, cant = self._parse_campo_num(self.var_cant.get(), "Cantidad")
        ok_p, pu = self._parse_campo_num(self.var_pu.get(), "Precio Unitario")
        ok_i, imp_t = self._parse_campo_num(self.var_imp_trib.get(), "Impuestos")
        if not (ok_c and ok_p and ok_i):
            return
        if pu is None:
            messagebox.showinfo(
                "Falta Precio Unitario",
                "Ingresá un Precio Unitario para calcular el Importe Total.",
                parent=self,
            )
            return
        c_val = cant if (cant is not None and cant > 0) else 1.0
        total = round(c_val * pu + (imp_t or 0.0), 2)
        self.var_imp.set(f"{total:.2f}")

    def _calcular_pu(self):
        ok_c, cant = self._parse_campo_num(self.var_cant.get(), "Cantidad")
        ok_t, imp = self._parse_campo_num(self.var_imp.get(), "Importe Total")
        if not (ok_c and ok_t):
            return
        pu = inferir_precio_unitario(imp, cant, None)
        if pu is not None:
            self.var_pu.set(f"{pu:.2f}")

    def _aceptar(self):
        desc = self.var_desc.get().strip()
        if not desc:
            messagebox.showwarning("Falta descripción", "Ingresá el nombre del producto o ítem.", parent=self)
            return
        if _RE_SALDO_ANTERIOR.search(desc):
            if not messagebox.askyesno(
                "Posible Saldo Anterior",
                "El texto parece corresponder a un 'Saldo anterior / Deuda previa' de cuenta corriente.\n"
                "Eso normalmente NO debe cargarse como un artículo de compra.\n\n"
                "¿Querés guardarlo de todas formas?",
                parent=self,
            ):
                return

        cant_txt = self.var_cant.get().strip() or None
        cant_num: Optional[float] = None
        if cant_txt:
            m_num = re.match(r"^\s*(\d+(?:[.,]\d+)?)\b", cant_txt)
            if m_num:
                cant_num = float(m_num.group(1).replace(",", "."))
            else:
                ok_c, c_val = self._parse_campo_num(cant_txt, "Cantidad")
                if not ok_c:
                    return
                cant_num = c_val

        ok_pu, p_unit = self._parse_campo_num(self.var_pu.get(), "Precio Unitario")
        if not ok_pu:
            return
        ok_it, imp_trib = self._parse_campo_num(self.var_imp_trib.get(), "Impuestos")
        if not ok_it:
            return
        ok_im, importe = self._parse_campo_num(self.var_imp.get(), "Importe Total")
        if not ok_im:
            return

        # Autocompletar importe si cargó cantidad + P.U. pero dejó vacío Importe Total
        if importe is None and p_unit is not None:
            c_mult = cant_num if (cant_num is not None and cant_num > 0) else 1.0
            importe = round(c_mult * p_unit + (imp_trib or 0.0), 2)

        p_unit_final = inferir_precio_unitario(importe, cant_num, p_unit)
        if p_unit_final is None and p_unit is not None:
            p_unit_final = p_unit

        self.resultado = {
            "descripcion": desc,
            "cantidad": cant_txt,
            "cantidad_numerica": cant_num,
            "unidad_medida": self.var_unid.get().strip() or None,
            "precio_unitario": p_unit_final,
            "importe": round(importe, 2) if importe is not None else None,
            "impuestos": round(imp_trib or 0.0, 2),
        }
        self.destroy()


class EditorArticulosTicket(ttk.LabelFrame):
    """Grilla interactiva reutilizable para editar los productos de un comprobante."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        articulos: Optional[Iterable[Any]] = None,
        get_monto_ticket: Optional[Callable[[], Optional[float]]] = None,
        on_cambio: Optional[Callable[[], None]] = None,
        on_aplicar_monto: Optional[Callable[[float], None]] = None,
        on_importar_comentario: Optional[Callable[[], List[Dict[str, Any]]]] = None,
        get_sugerencias_articulos: Optional[Callable[[], List[str]]] = None,
        text: str = " Productos del Comprobante ",
    ):
        super().__init__(parent, text=text, padding=6)
        self.get_monto_ticket = get_monto_ticket
        self.on_cambio = on_cambio
        self.on_aplicar_monto = on_aplicar_monto
        self.on_importar_comentario = on_importar_comentario
        self.get_sugerencias_articulos = get_sugerencias_articulos

        self._articulos: List[Dict[str, Any]] = []
        self._construir_ui()
        if articulos is not None:
            self.cargar_articulos(articulos, notificar=False)
        else:
            self.actualizar_resumen()

    def _construir_ui(self):
        bar1 = ttk.Frame(self)
        bar1.pack(fill="x", pady=(0, 4))

        ttk.Button(bar1, text="➕ Agregar", command=self._agregar).pack(side="left", padx=2)
        ttk.Button(bar1, text="✏️ Editar", command=self._editar_seleccionado).pack(side="left", padx=2)
        ttk.Button(bar1, text="🗑 Quitar", command=self._quitar_seleccionados).pack(side="left", padx=2)
        ttk.Separator(bar1, orient="vertical").pack(side="left", fill="y", padx=6, pady=2)
        ttk.Button(bar1, text="×100", width=5, command=lambda: self._escalar_seleccionados(100)).pack(
            side="left", padx=2
        )
        ttk.Button(bar1, text="×1000", width=6, command=lambda: self._escalar_seleccionados(1000)).pack(
            side="left", padx=2
        )

        if self.on_aplicar_monto is not None or self.on_importar_comentario is not None:
            bar2 = ttk.Frame(self)
            bar2.pack(fill="x", pady=(0, 4))
            if self.on_aplicar_monto is not None:
                ttk.Button(
                    bar2,
                    text="Σ Usar suma como Monto",
                    command=self._aplicar_suma_como_monto,
                ).pack(side="left", padx=2)
            if self.on_importar_comentario is not None:
                ttk.Button(
                    bar2,
                    text="📥 Importar desde Comentario",
                    command=self._importar_desde_comentario,
                ).pack(side="left", padx=2)

        cont_t = ttk.Frame(self)
        cont_t.pack(fill="both", expand=True)

        cols = ("num", "descripcion", "cantidad", "unidad", "impuestos", "precio_unitario", "importe")
        self.tree = ttk.Treeview(cont_t, columns=cols, show="headings", height=6, selectmode="extended")

        specs = [
            ("num", "#", 32, "center", False),
            ("descripcion", "Producto / Descripción", 190, "w", True),
            ("cantidad", "Cant.", 54, "e", False),
            ("unidad", "Unid.", 52, "center", False),
            ("impuestos", "Impuestos", 76, "e", False),
            ("precio_unitario", "P. Unit.", 82, "e", False),
            ("importe", "Importe", 88, "e", False),
        ]
        for cid, titulo, ancho, anchor, stretch in specs:
            self.tree.heading(cid, text=titulo)
            self.tree.column(cid, width=ancho, anchor=anchor, stretch=stretch)

        sy = ttk.Scrollbar(cont_t, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sy.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sy.pack(side="right", fill="y")

        self.tree.bind("<Double-1>", lambda _e: self._editar_seleccionado())
        self.tree.bind("<Delete>", lambda _e: self._quitar_seleccionados())

        self.lbl_resumen = tk.Label(
            self,
            text="",
            bg="#F8F9F9",
            fg="#566573",
            font=("Segoe UI", 8),
            anchor="w",
            justify="left",
        )
        self.lbl_resumen.pack(fill="x", pady=(4, 0))

    def cargar_articulos(self, articulos: Iterable[Any], *, notificar: bool = False):
        self._articulos = []
        for raw in articulos or []:
            norm = normalizar_dict_articulo(raw)
            if norm["descripcion"]:
                self._articulos.append(norm)
        self._refrescar_tabla()
        if notificar and self.on_cambio:
            self.on_cambio()

    def obtener_articulos(self) -> List[Dict[str, Any]]:
        return [dict(a) for a in self._articulos]

    def calcular_totales(self) -> Tuple[int, float, float]:
        suma_imp = round(
            sum(float(a["importe"]) for a in self._articulos if a.get("importe") is not None),
            2,
        )
        suma_trib = round(
            sum(float(a.get("impuestos") or 0.0) for a in self._articulos),
            2,
        )
        return len(self._articulos), suma_imp, suma_trib

    def _refrescar_tabla(self, seleccionar_indices: Optional[List[int]] = None):
        self.tree.delete(*self.tree.get_children())
        for idx, art in enumerate(self._articulos):
            cant_str = art["cantidad"] or (
                f"{art['cantidad_numerica']:g}" if art["cantidad_numerica"] is not None else "-"
            )
            unid_str = art["unidad_medida"] or "-"
            imp_trib = _fmt_dinero(art["impuestos"]) if (art.get("impuestos") or 0.0) > 0 else "$0.00"
            pu_str = _fmt_dinero(art["precio_unitario"])
            imp_str = _fmt_dinero(art["importe"])
            self.tree.insert(
                "",
                "end",
                iid=str(idx),
                values=(idx + 1, art["descripcion"], cant_str, unid_str, imp_trib, pu_str, imp_str),
            )

        if seleccionar_indices:
            validos = [str(i) for i in seleccionar_indices if 0 <= i < len(self._articulos)]
            if validos:
                self.tree.selection_set(validos)
                self.tree.see(validos[0])

        self.actualizar_resumen()

    def actualizar_resumen(self):
        n, suma, suma_trib = self.calcular_totales()
        partes = [f"Ítems: {n}", f"Suma ítems: ${suma:,.2f}"]
        if suma_trib > 0:
            partes.append(f"Impuestos ítems: ${suma_trib:,.2f}")

        fg = "#566573"
        monto = self.get_monto_ticket() if self.get_monto_ticket else None
        if n > 0 and monto is not None and monto > 0:
            dif = round(monto - suma, 2)
            if abs(dif) <= 1.0:
                partes.append("Cuadra con Monto ✔")
                fg = "#1E8449"
            else:
                partes.append(f"Dif. vs Monto: ${dif:+,.2f}")
                fg = "#B9770E" if abs(dif) <= monto * 0.25 else "#C0392B"

        self.lbl_resumen.configure(text=" | ".join(partes), fg=fg)

    def _indices_seleccionados(self) -> List[int]:
        indices = []
        for iid in self.tree.selection():
            try:
                idx = int(iid)
            except ValueError:
                continue
            if 0 <= idx < len(self._articulos):
                indices.append(idx)
        return sorted(indices)

    def _sugerencias_actuales(self) -> List[str]:
        if not self.get_sugerencias_articulos:
            return []
        try:
            return list(self.get_sugerencias_articulos() or [])
        except Exception:
            return []

    def _agregar(self):
        dlg = _DialogoLineaArticulo(
            self.winfo_toplevel(),
            sugerencias_articulos=self._sugerencias_actuales(),
        )
        self.wait_window(dlg)
        if dlg.resultado is None:
            return
        self._articulos.append(dlg.resultado)
        self._refrescar_tabla([len(self._articulos) - 1])
        if self.on_cambio:
            self.on_cambio()

    def _editar_seleccionado(self):
        sel = self._indices_seleccionados()
        if not sel:
            messagebox.showinfo("Sin selección", "Seleccioná un producto de la tabla para editar.", parent=self)
            return
        idx = sel[0]
        dlg = _DialogoLineaArticulo(
            self.winfo_toplevel(),
            articulo=self._articulos[idx],
            sugerencias_articulos=self._sugerencias_actuales(),
        )
        self.wait_window(dlg)
        if dlg.resultado is None:
            return
        self._articulos[idx] = dlg.resultado
        self._refrescar_tabla([idx])
        if self.on_cambio:
            self.on_cambio()

    def _quitar_seleccionados(self):
        sel = self._indices_seleccionados()
        if not sel:
            return
        for idx in reversed(sel):
            self._articulos.pop(idx)
        self._refrescar_tabla()
        if self.on_cambio:
            self.on_cambio()

    def _escalar_seleccionados(self, factor: int):
        sel = self._indices_seleccionados()
        if not sel:
            messagebox.showinfo(
                "Sin selección",
                f"Seleccioná al menos un producto para multiplicar sus montos por {factor}.",
                parent=self,
            )
            return
        for idx in sel:
            self._aplicar_escala_sin_refrescar(idx, factor)
        self._refrescar_tabla(sel)
        if self.on_cambio:
            self.on_cambio()

    def _aplicar_escala_sin_refrescar(self, idx: int, factor: int) -> bool:
        if not (0 <= idx < len(self._articulos)) or factor <= 0:
            return False
        art = self._articulos[idx]
        if art.get("precio_unitario") is not None:
            art["precio_unitario"] = round(float(art["precio_unitario"]) * factor, 2)
        if art.get("importe") is not None:
            art["importe"] = round(float(art["importe"]) * factor, 2)
        if art.get("impuestos"):
            art["impuestos"] = round(float(art["impuestos"]) * factor, 2)
        return True

    def aplicar_escala_indice(self, idx: int, factor: int) -> bool:
        """Multiplica precios/importes del ítem en `idx` por `factor` (usado por SugerenciaEscala)."""
        if not self._aplicar_escala_sin_refrescar(idx, factor):
            return False
        self._refrescar_tabla([idx])
        if self.on_cambio:
            self.on_cambio()
        return True

    def _aplicar_suma_como_monto(self):
        n, suma, _ = self.calcular_totales()
        if n == 0:
            messagebox.showinfo("Sin ítems", "Agregá al menos un producto antes de calcular el monto.", parent=self)
            return
        if self.on_aplicar_monto:
            self.on_aplicar_monto(suma)
            self.actualizar_resumen()

    def _importar_desde_comentario(self):
        if not self.on_importar_comentario:
            return
        nuevos = self.on_importar_comentario() or []
        if not nuevos:
            messagebox.showinfo(
                "Sin productos detectados",
                "No se pudieron extraer productos del texto actual del comentario.",
                parent=self,
            )
            return
        if self._articulos:
            if not messagebox.askyesno(
                "Reemplazar lista actual",
                f"Ya hay {len(self._articulos)} ítem(s) en la tabla.\n"
                f"¿Reemplazarlos por los {len(nuevos)} ítem(s) importados del comentario?",
                parent=self,
            ):
                return
        self.cargar_articulos(nuevos, notificar=True)
