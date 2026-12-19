"""Menú lateral izquierdo oscuro, colapsable y con badges numéricos en vivo."""
from dataclasses import dataclass
import tkinter as tk
from typing import Callable, Dict, List, Optional, Tuple


@dataclass
class ItemSidebar:
    key: str
    icono: str
    texto: str
    seccion: str


class _Tooltip:
    """Tooltip discreto para mostrar el nombre del módulo cuando el menú está colapsado."""

    def __init__(self, widget: tk.Widget, texto: str):
        self.widget = widget
        self.texto = texto
        self._win: Optional[tk.Toplevel] = None
        widget.bind("<Enter>", self._mostrar, add="+")
        widget.bind("<Leave>", self._ocultar, add="+")
        widget.bind("<Destroy>", self._ocultar, add="+")

    def _mostrar(self, _e=None):
        if self._win or not self.texto:
            return
        try:
            x = self.widget.winfo_rootx() + self.widget.winfo_width() + 6
            y = self.widget.winfo_rooty() + 4
            win = tk.Toplevel(self.widget)
            win.wm_overrideredirect(True)
            win.wm_geometry(f"+{x}+{y}")
            lbl = tk.Label(
                win,
                text=self.texto,
                bg="#111921",
                fg="#ECF0F1",
                font=("Segoe UI", 8, "bold"),
                padx=8,
                pady=4,
                relief="solid",
                bd=1,
            )
            lbl.pack()
            self._win = win
        except tk.TclError:
            self._win = None

    def _ocultar(self, _e=None):
        if self._win is not None:
            try:
                self._win.destroy()
            except tk.TclError:
                pass
            self._win = None


class SidebarMenuFrame(tk.Frame):
    """Barra lateral de navegación profesional con soporte colapsable (228px ↔ 58px)."""

    BG = "#1A252F"
    BG_HOVER = "#243442"
    BG_ACTIVE = "#1B4F72"
    FG_TEXT = "#ECF0F1"
    FG_MUTED = "#85929E"
    ACCENT = "#27AE60"
    ANCHO_EXPANDIDO = 232
    ANCHO_COLAPSADO = 58

    def __init__(
        self,
        parent: tk.Misc,
        secciones: List[Tuple[str, List[Tuple[str, str, str]]]],
        on_select: Callable[[str], None],
        *,
        app_title: str = "FudoExtractor",
        version_str: str = "",
    ):
        super().__init__(parent, bg=self.BG, width=self.ANCHO_EXPANDIDO)
        self.pack_propagate(False)

        self._on_select = on_select
        self._app_title = app_title
        self._version_str = version_str
        self._colapsado = False
        self._activo: Optional[str] = None
        self._badges: Dict[str, Tuple[int, str]] = {}

        self._items: Dict[str, ItemSidebar] = {}
        self._row_widgets: Dict[str, Dict[str, tk.Widget]] = {}
        self._section_labels: List[tk.Label] = []
        self._section_dividers: List[tk.Frame] = []

        self._construir_header()
        self._construir_items(secciones)

    def _construir_header(self):
        hdr = tk.Frame(self, bg="#15202B", height=54)
        hdr.pack(fill="x", side="top")
        hdr.pack_propagate(False)

        self._lbl_brand = tk.Label(
            hdr,
            text=f"🧾 {self._app_title}",
            bg="#15202B",
            fg="#FFFFFF",
            font=("Segoe UI", 11, "bold"),
            anchor="w",
        )
        self._lbl_brand.pack(side="left", padx=(12, 4), pady=12, fill="x", expand=True)

        self._btn_toggle = tk.Button(
            hdr,
            text="«",
            bg="#15202B",
            fg="#D4E6F1",
            activebackground=self.BG_HOVER,
            activeforeground="#FFFFFF",
            font=("Segoe UI", 11, "bold"),
            relief="flat",
            cursor="hand2",
            width=3,
            command=self.toggle_colapsar,
        )
        self._btn_toggle.pack(side="right", padx=6, pady=10)
        _Tooltip(self._btn_toggle, "Colapsar / expandir menú")

    def _construir_items(self, secciones: List[Tuple[str, List[Tuple[str, str, str]]]]):
        cont = tk.Frame(self, bg=self.BG)
        cont.pack(fill="both", expand=True, pady=(6, 4))

        for s_idx, (titulo_sec, items) in enumerate(secciones):
            if s_idx > 0:
                div = tk.Frame(cont, bg="#2C3E50", height=1)
                div.pack(fill="x", padx=12, pady=(8, 4))
                self._section_dividers.append(div)

            lbl_sec = tk.Label(
                cont,
                text=titulo_sec.upper(),
                bg=self.BG,
                fg=self.FG_MUTED,
                font=("Segoe UI", 7, "bold"),
                anchor="w",
            )
            lbl_sec.pack(fill="x", padx=14, pady=(6, 2))
            self._section_labels.append(lbl_sec)

            for key, icono, texto in items:
                item = ItemSidebar(key=key, icono=icono, texto=texto, seccion=titulo_sec)
                self._items[key] = item

                row = tk.Frame(cont, bg=self.BG, cursor="hand2", height=36)
                row.pack(fill="x", padx=4, pady=1)
                row.pack_propagate(False)

                bar = tk.Frame(row, bg=self.BG, width=4)
                bar.pack(side="left", fill="y")

                lbl_ico = tk.Label(
                    row,
                    text=icono,
                    bg=self.BG,
                    fg=self.FG_TEXT,
                    font=("Segoe UI Emoji", 11),
                    width=3,
                    anchor="center",
                    cursor="hand2",
                )
                lbl_ico.pack(side="left", padx=(4, 0))

                lbl_txt = tk.Label(
                    row,
                    text=texto,
                    bg=self.BG,
                    fg=self.FG_TEXT,
                    font=("Segoe UI", 9),
                    anchor="w",
                    cursor="hand2",
                )
                lbl_txt.pack(side="left", fill="x", expand=True, padx=(2, 4))

                lbl_badge = tk.Label(
                    row,
                    text="",
                    bg="#C0392B",
                    fg="#FFFFFF",
                    font=("Segoe UI", 7, "bold"),
                    padx=5,
                    pady=1,
                )
                # Oculto hasta que count > 0

                def _click(_e=None, k=key):
                    self.seleccionar(k, notificar=True)

                def _enter(_e=None, k=key):
                    if k != self._activo:
                        self._pintar_fila(k, self.BG_HOVER, self.BG_HOVER, bold=False)

                def _leave(_e=None, k=key):
                    if k != self._activo:
                        self._pintar_fila(k, self.BG, self.BG, bold=False)

                for w in (row, bar, lbl_ico, lbl_txt, lbl_badge):
                    w.bind("<Button-1>", _click)
                    w.bind("<Enter>", _enter)
                    w.bind("<Leave>", _leave)

                _Tooltip(lbl_ico, texto)

                self._row_widgets[key] = {
                    "row": row,
                    "bar": bar,
                    "ico": lbl_ico,
                    "txt": lbl_txt,
                    "badge": lbl_badge,
                }

        # Footer con versión
        if self._version_str:
            self._lbl_ver = tk.Label(
                self,
                text=f"v{self._version_str}",
                bg=self.BG,
                fg=self.FG_MUTED,
                font=("Segoe UI", 8),
                anchor="w",
            )
            self._lbl_ver.pack(side="bottom", fill="x", padx=14, pady=8)
        else:
            self._lbl_ver = None

    def _pintar_fila(self, key: str, bg: str, bar_bg: str, *, bold: bool):
        w = self._row_widgets.get(key)
        if not w:
            return
        w["row"].configure(bg=bg)
        w["bar"].configure(bg=bar_bg)
        w["ico"].configure(bg=bg)
        w["txt"].configure(bg=bg, font=("Segoe UI", 9, "bold") if bold else ("Segoe UI", 9))

    def seleccionar(self, key: str, *, notificar: bool = False):
        if key not in self._row_widgets:
            return
        prev = self._activo
        if prev and prev != key:
            self._pintar_fila(prev, self.BG, self.BG, bold=False)
        self._activo = key
        self._pintar_fila(key, self.BG_ACTIVE, self.ACCENT, bold=True)
        if notificar and self._on_select:
            self._on_select(key)

    def set_badge(self, key: str, count: int, *, color: str = "#C0392B"):
        self._badges[key] = (int(count or 0), color)
        w = self._row_widgets.get(key)
        if not w:
            return
        badge_lbl: tk.Label = w["badge"]  # type: ignore[assignment]
        n = int(count or 0)
        if n <= 0 or self._colapsado:
            badge_lbl.pack_forget()
        else:
            txt = "99+" if n > 99 else str(n)
            badge_lbl.configure(text=txt, bg=color)
            badge_lbl.pack(side="right", padx=(0, 8))

    def toggle_colapsar(self):
        self.set_colapsado(not self._colapsado)

    def set_colapsado(self, colapsado: bool):
        self._colapsado = bool(colapsado)
        if self._colapsado:
            self.configure(width=self.ANCHO_COLAPSADO)
            self._lbl_brand.pack_forget()
            self._btn_toggle.configure(text="☰")
            for lbl in self._section_labels:
                lbl.pack_forget()
            for w in self._row_widgets.values():
                w["txt"].pack_forget()
                w["badge"].pack_forget()
            if self._lbl_ver:
                self._lbl_ver.configure(text="v", anchor="center")
        else:
            self.configure(width=self.ANCHO_EXPANDIDO)
            self._lbl_brand.pack(side="left", padx=(12, 4), pady=12, fill="x", expand=True, before=self._btn_toggle)
            self._btn_toggle.configure(text="«")
            # Re-mostrar títulos y textos
            for lbl in self._section_labels:
                lbl.pack(fill="x", padx=14, pady=(6, 2))
            # Restaurar orden de widgets dentro de cada fila
            for key, w in self._row_widgets.items():
                w["txt"].pack(side="left", fill="x", expand=True, padx=(2, 4))
                cnt, color = self._badges.get(key, (0, "#C0392B"))
                if cnt > 0:
                    self.set_badge(key, cnt, color=color)
            if self._lbl_ver and self._version_str:
                self._lbl_ver.configure(text=f"v{self._version_str}", anchor="w")

    @property
    def colapsado(self) -> bool:
        return self._colapsado

    @property
    def activo(self) -> Optional[str]:
        return self._activo
