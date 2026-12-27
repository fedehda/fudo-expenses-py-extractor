"""Combobox con búsqueda incremental (sin distinguir mayúsculas ni tildes)."""
import tkinter as tk
from tkinter import ttk
from typing import Any, Iterable, List, Optional, Sequence
import unicodedata


def normalizar_busqueda(texto: Any) -> str:
    """Normaliza texto para búsqueda: minúsculas, sin tildes y espacios colapsados."""
    if texto is None:
        return ""
    s = unicodedata.normalize("NFKD", str(texto)).encode("ascii", "ignore").decode("ascii")
    return " ".join(s.lower().split())


def filtrar_opciones(opciones: Sequence[str], consulta: str) -> List[str]:
    """Filtra y ordena opciones por coincidencia exacta, prefijo, subcadena o múltiples palabras."""
    if not opciones:
        return []
    q = normalizar_busqueda(consulta)
    if not q:
        return list(opciones)

    tokens = q.split()
    exactas: List[str] = []
    prefijo: List[str] = []
    subcadena: List[str] = []
    por_tokens: List[str] = []

    for op in opciones:
        op_s = str(op)
        n = normalizar_busqueda(op_s)
        if n == q:
            exactas.append(op_s)
        elif n.startswith(q):
            prefijo.append(op_s)
        elif q in n:
            subcadena.append(op_s)
        elif all(t in n for t in tokens):
            por_tokens.append(op_s)

    return exactas + prefijo + subcadena + por_tokens


_TECLAS_IGNORADAS = {
    "Up", "Down", "Left", "Right", "Return", "KP_Enter", "Escape", "Tab",
    "ISO_Left_Tab", "Shift_L", "Shift_R", "Control_L", "Control_R",
    "Alt_L", "Alt_R", "Super_L", "Super_R", "Meta_L", "Meta_R",
    "Home", "End", "Prior", "Next", "Caps_Lock", "Num_Lock",
}


class ComboboxBuscable(ttk.Combobox):
    """Drop-in de ttk.Combobox con filtrado en vivo y lista desplegable flotante.

    - Funciona tanto dentro de ventanas normales como de diálogos modales con ``grab_set()``
      (el panel de sugerencias se posiciona dentro del mismo ``winfo_toplevel()``).
    - Preserva ``widget["values"] = [...]``, ``.configure(values=...)``, ``.set(...)``,
      ``.get()`` y el evento ``<<ComboboxSelected>>``.
    - ``permitir_nuevo=False`` reemplaza ``state="readonly"`` permitiendo escribir para buscar
      y restaurando la última selección válida si el texto no coincide al perder el foco.
    """

    def __init__(
        self,
        parent: tk.Misc,
        *,
        values: Optional[Iterable[str]] = None,
        permitir_nuevo: bool = True,
        valor_vacio_default: Optional[str] = None,
        max_visibles: int = 10,
        **kwargs: Any,
    ):
        # Siempre editable para permitir escribir y buscar; permitimos validar en FocusOut si es False.
        kwargs.pop("state", None)
        self._opciones_completas: List[str] = [str(v) for v in (values or [])]
        self._permitir_nuevo = bool(permitir_nuevo)
        self._valor_vacio_default = valor_vacio_default
        self._max_visibles = max(3, int(max_visibles))
        self._ultimo_valido: str = ""
        self._popup_frame: Optional[tk.Frame] = None
        self._listbox: Optional[tk.Listbox] = None
        self._after_hide: Optional[str] = None
        self._bloqueado = False

        super().__init__(parent, values=self._opciones_completas, state="normal", **kwargs)
        self._ultimo_valido = self.get()

        self.bind("<KeyRelease>", self._on_key_release, add="+")
        self.bind("<Down>", self._on_arrow_down, add="+")
        self.bind("<Up>", self._on_arrow_up, add="+")
        self.bind("<Return>", self._on_return, add="+")
        self.bind("<KP_Enter>", self._on_return, add="+")
        self.bind("<Escape>", self._on_escape, add="+")
        self.bind("<FocusOut>", self._on_focus_out, add="+")
        self.bind("<<ComboboxSelected>>", self._on_native_selected, add="+")
        self.bind("<Destroy>", self._on_destroy, add="+")

    # ------------------------------------------------------------------ gestión de opciones
    def set_opciones(self, opciones: Iterable[str]):
        """Actualiza la lista maestra de opciones buscables."""
        lista = [str(v) for v in opciones]
        self._opciones_completas = lista
        super().configure(values=lista)
        if not self._permitir_nuevo:
            actual = self.get()
            if actual and actual in lista:
                self._ultimo_valido = actual
            elif not actual and self._valor_vacio_default is not None:
                self._ultimo_valido = self._valor_vacio_default

    def get_opciones(self) -> List[str]:
        return list(self._opciones_completas)

    def __setitem__(self, key: str, value: Any):
        if key == "values":
            self.set_opciones(value or [])
            return
        super().__setitem__(key, value)

    def configure(self, cnf: Any = None, **kwargs: Any):
        if isinstance(cnf, dict) and "values" in cnf:
            cnf = dict(cnf)
            self.set_opciones(cnf.pop("values") or [])
        if "values" in kwargs:
            vals = kwargs.pop("values")
            self.set_opciones(vals or [])
        if cnf is None and not kwargs:
            return super().configure()
        if cnf is not None:
            return super().configure(cnf, **kwargs)
        return super().configure(**kwargs)

    config = configure

    def set(self, value: str):
        self._bloqueado = True
        try:
            super().set(value)
            if not self._permitir_nuevo and value in self._opciones_completas:
                self._ultimo_valido = value
            elif self._permitir_nuevo:
                self._ultimo_valido = value
            self._ocultar_popup()
        finally:
            self._bloqueado = False

    def current(self, newindex: Any = None):
        if newindex is None:
            return super().current()
        self._bloqueado = True
        try:
            res = super().current(newindex)
            self._ultimo_valido = self.get()
            self._ocultar_popup()
            return res
        finally:
            self._bloqueado = False

    # ------------------------------------------------------------------ eventos
    def _on_native_selected(self, _event=None):
        self._ultimo_valido = self.get()
        self._ocultar_popup()
        # Restaurar lista completa para que al volver a abrir la flecha estén todas las opciones.
        super().configure(values=self._opciones_completas)

    def _on_key_release(self, event):
        if self._bloqueado or not self._opciones_completas:
            return
        keysym = getattr(event, "keysym", "")
        if keysym in _TECLAS_IGNORADAS:
            return
        texto = self.get()
        filtradas = filtrar_opciones(self._opciones_completas, texto)
        super().configure(values=filtradas if filtradas else self._opciones_completas)
        if texto.strip() and filtradas:
            self._mostrar_popup(filtradas)
        else:
            self._ocultar_popup()

    def _on_arrow_down(self, _event=None):
        if not self._opciones_completas:
            return None
        if self._popup_frame is None or self._listbox is None:
            filtradas = filtrar_opciones(self._opciones_completas, self.get())
            if filtradas:
                self._mostrar_popup(filtradas)
                return "break"
            return None
        size = self._listbox.size()
        if size <= 0:
            return None
        sel = self._listbox.curselection()
        idx = (sel[0] + 1) % size if sel else 0
        self._listbox.selection_clear(0, "end")
        self._listbox.selection_set(idx)
        self._listbox.activate(idx)
        self._listbox.see(idx)
        return "break"

    def _on_arrow_up(self, _event=None):
        if self._popup_frame is None or self._listbox is None:
            return None
        size = self._listbox.size()
        if size <= 0:
            return None
        sel = self._listbox.curselection()
        idx = (sel[0] - 1) % size if sel else size - 1
        self._listbox.selection_clear(0, "end")
        self._listbox.selection_set(idx)
        self._listbox.activate(idx)
        self._listbox.see(idx)
        return "break"

    def _on_return(self, _event=None):
        if self._popup_frame is not None and self._listbox is not None:
            sel = self._listbox.curselection()
            if sel:
                valor = self._listbox.get(sel[0])
                self._elegir_valor(valor)
                return "break"
            filtradas = [self._listbox.get(i) for i in range(self._listbox.size())]
            if len(filtradas) == 1:
                self._elegir_valor(filtradas[0])
                return "break"
            if filtradas and not self._permitir_nuevo:
                self._elegir_valor(filtradas[0])
                return "break"
            self._ocultar_popup()
        elif not self._permitir_nuevo:
            self._validar_seleccion_cerrada()
        return None

    def _on_escape(self, _event=None):
        if self._popup_frame is not None:
            self._ocultar_popup()
            return "break"
        return None

    def _on_focus_out(self, _event=None):
        if self._after_hide is not None:
            try:
                self.after_cancel(self._after_hide)
            except tk.TclError:
                pass
        # Pequeña espera para permitir clicks en la lista desplegable antes de ocultarla.
        try:
            self._after_hide = self.after(160, self._finalizar_focus_out)
        except tk.TclError:
            self._after_hide = None

    def _finalizar_focus_out(self):
        self._after_hide = None
        try:
            if not self.winfo_exists():
                return
            foco = self.focus_get()
            if foco is not None:
                if foco is self or foco is self._listbox:
                    return
                if self._popup_frame is not None and str(foco).startswith(str(self._popup_frame)):
                    return
        except (tk.TclError, KeyError):
            return
        self._ocultar_popup()
        super().configure(values=self._opciones_completas)
        if not self._permitir_nuevo:
            self._validar_seleccion_cerrada()

    def _validar_seleccion_cerrada(self):
        actual = self.get().strip()
        if actual in self._opciones_completas:
            if actual != self._ultimo_valido:
                self._ultimo_valido = actual
                self.event_generate("<<ComboboxSelected>>")
            return
        # Buscar coincidencia exacta sin distinguir mayúsculas/tildes
        norm_actual = normalizar_busqueda(actual)
        if norm_actual:
            for op in self._opciones_completas:
                if normalizar_busqueda(op) == norm_actual:
                    self._elegir_valor(op)
                    return
        elif self._valor_vacio_default is not None and self._valor_vacio_default in self._opciones_completas:
            self._elegir_valor(self._valor_vacio_default)
            return
        # Restaurar última selección válida
        if self._ultimo_valido in self._opciones_completas:
            self.set(self._ultimo_valido)
        elif self._opciones_completas:
            self.set(self._opciones_completas[0])

    # ------------------------------------------------------------------ popup flotante
    def _mostrar_popup(self, items: List[str]):
        try:
            top = self.winfo_toplevel()
            top.update_idletasks()
        except tk.TclError:
            return

        if self._popup_frame is None or not self._popup_frame.winfo_exists():
            self._popup_frame = tk.Frame(
                top,
                bg="#FFFFFF",
                bd=1,
                relief="solid",
                highlightthickness=1,
                highlightbackground="#5D6D7E",
            )
            self._listbox = tk.Listbox(
                self._popup_frame,
                activestyle="dotbox",
                exportselection=False,
                bd=0,
                highlightthickness=0,
                font=("Segoe UI", 9),
                selectbackground="#2E86C1",
                selectforeground="#FFFFFF",
            )
            sb = ttk.Scrollbar(self._popup_frame, orient="vertical", command=self._listbox.yview)
            self._listbox.configure(yscrollcommand=sb.set)
            self._listbox.pack(side="left", fill="both", expand=True)
            sb.pack(side="right", fill="y")
            self._listbox.bind("<ButtonRelease-1>", self._on_listbox_click)
            self._listbox.bind("<Return>", self._on_return)
            self._listbox.bind("<Escape>", self._on_escape)

        assert self._listbox is not None
        self._listbox.delete(0, "end")
        for it in items:
            self._listbox.insert("end", it)

        # Seleccionar primer elemento para que Enter funcione de inmediato
        if items:
            self._listbox.selection_set(0)
            self._listbox.activate(0)

        # Calcular coordenadas relativas al toplevel para evitar problemas con grab_set()
        x = self.winfo_rootx() - top.winfo_rootx()
        y_debajo = (self.winfo_rooty() - top.winfo_rooty()) + self.winfo_height()
        w = max(self.winfo_width(), 220)
        filas = min(len(items), self._max_visibles)
        h = max(24, filas * 20 + 6)

        top_h = top.winfo_height()
        top_w = top.winfo_width()
        if top_w > 1 and x + w > top_w - 4:
            x = max(2, top_w - w - 4)
        if top_h > 1 and y_debajo + h > top_h - 4:
            y_arriba = (self.winfo_rooty() - top.winfo_rooty()) - h
            y = y_arriba if y_arriba >= 2 else max(2, top_h - h - 4)
        else:
            y = max(2, y_debajo)

        self._popup_frame.place(x=x, y=y, width=w, height=h)
        self._popup_frame.lift()

    def _on_listbox_click(self, _event=None):
        if self._listbox is None:
            return
        sel = self._listbox.curselection()
        if not sel:
            return
        valor = self._listbox.get(sel[0])
        self._elegir_valor(valor)

    def _elegir_valor(self, valor: str):
        self.set(valor)
        try:
            super().configure(values=self._opciones_completas)
            self.icursor("end")
            self.event_generate("<<ComboboxSelected>>")
        except tk.TclError:
            pass

    def _ocultar_popup(self):
        if self._after_hide is not None:
            try:
                self.after_cancel(self._after_hide)
            except tk.TclError:
                pass
            self._after_hide = None
        if self._popup_frame is not None:
            try:
                if self._popup_frame.winfo_exists():
                    self._popup_frame.place_forget()
            except tk.TclError:
                pass

    def _on_destroy(self, event):
        if event.widget is self:
            if self._after_hide is not None:
                try:
                    self.after_cancel(self._after_hide)
                except tk.TclError:
                    pass
                self._after_hide = None
            if self._popup_frame is not None:
                try:
                    if self._popup_frame.winfo_exists():
                        self._popup_frame.destroy()
                except tk.TclError:
                    pass
                self._popup_frame = None
                self._listbox = None
