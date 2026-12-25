"""Componente reutilizable para previsualizar el comprobante (imagen o PDF)."""
import os
from pathlib import Path
import tkinter as tk
from tkinter import ttk
from typing import Callable, Optional

from PIL import Image, ImageTk

from .imagen import abrir_imagen, detectar_rotacion_local, normalizar_rotacion_grados


class VisorComprobanteFrame(ttk.LabelFrame):
    """Panel lateral con zoom, rotación manual/automática, ajuste y apertura en visor del sistema."""

    def __init__(
        self,
        parent: tk.Misc,
        ruta_archivo: Optional[Path] = None,
        *,
        text: str = " Comprobante Original ",
        mensaje_ausente: Optional[str] = None,
        angulo_inicial: Optional[int] = None,
        auto_rotar: bool = True,
        on_rotacion_cambiada: Optional[Callable[[int], None]] = None,
    ):
        super().__init__(parent, text=text, padding=6)
        self.ruta_archivo: Optional[Path] = Path(ruta_archivo) if ruta_archivo else None
        self._mensaje_ausente = mensaje_ausente
        self._auto_rotar = auto_rotar
        self.on_rotacion_cambiada = on_rotacion_cambiada

        self._img_original: Optional[Image.Image] = None
        self._angulo = 0
        self._zoom: Optional[float] = None
        self._photo_ref: Optional[ImageTk.PhotoImage] = None
        self.canvas_img: Optional[tk.Canvas] = None
        self._cont_cuerpo: Optional[tk.Widget] = None

        self._construir_toolbar()
        self.cargar_archivo(
            self.ruta_archivo,
            mensaje_ausente=self._mensaje_ausente,
            angulo_inicial=angulo_inicial,
            auto_rotar=auto_rotar,
        )
        self.bind("<Destroy>", self._on_destroy, add="+")

    @property
    def angulo(self) -> int:
        return self._angulo

    @property
    def tiene_imagen(self) -> bool:
        return self._img_original is not None

    def _construir_toolbar(self):
        toolbar = ttk.Frame(self)
        toolbar.pack(fill="x", pady=(0, 6))

        self.btn_zoom_mas = ttk.Button(
            toolbar, text="🔍+", width=4, command=lambda: self._cambiar_zoom(1.25)
        )
        self.btn_zoom_mas.pack(side="left", padx=1)

        self.btn_zoom_menos = ttk.Button(
            toolbar, text="🔍-", width=4, command=lambda: self._cambiar_zoom(0.8)
        )
        self.btn_zoom_menos.pack(side="left", padx=1)

        self.btn_rotar_izq = ttk.Button(
            toolbar, text="↺", width=3, command=lambda: self._rotar_paso(-90)
        )
        self.btn_rotar_izq.pack(side="left", padx=1)

        self.btn_rotar = ttk.Button(
            toolbar, text="↻", width=3, command=lambda: self._rotar_paso(90)
        )
        self.btn_rotar.pack(side="left", padx=1)

        self.btn_auto_rotar = ttk.Button(
            toolbar, text="🧭 Auto", width=7, command=self._auto_rotar_ahora
        )
        self.btn_auto_rotar.pack(side="left", padx=2)

        self.btn_ajustar = ttk.Button(toolbar, text="Ajustar", width=7, command=self._ajustar_imagen)
        self.btn_ajustar.pack(side="left", padx=1)

        self.btn_abrir = ttk.Button(toolbar, text="Abrir archivo", command=self._abrir_externo)
        self.btn_abrir.pack(side="right", padx=2)

    def cargar_archivo(
        self,
        ruta_archivo: Optional[Path],
        *,
        mensaje_ausente: Optional[str] = None,
        angulo_inicial: Optional[int] = None,
        auto_rotar: Optional[bool] = None,
    ):
        if self._cont_cuerpo is not None:
            self._unbind_scroll()
            self._cont_cuerpo.destroy()
            self._cont_cuerpo = None
        self.canvas_img = None
        self._photo_ref = None
        self._angulo = 0
        self._zoom = None

        self.ruta_archivo = Path(ruta_archivo) if ruta_archivo else None
        self._mensaje_ausente = mensaje_ausente or self._mensaje_ausente
        usar_auto = self._auto_rotar if auto_rotar is None else auto_rotar
        existe = bool(self.ruta_archivo and self.ruta_archivo.exists())
        self._img_original = abrir_imagen(self.ruta_archivo) if existe and self.ruta_archivo else None

        if self._img_original is not None:
            if angulo_inicial is not None:
                self._angulo = normalizar_rotacion_grados(angulo_inicial)
            elif usar_auto:
                self._angulo = detectar_rotacion_local(self._img_original)
                if self._angulo != 0 and self.on_rotacion_cambiada:
                    self.on_rotacion_cambiada(self._angulo)

        estado_img = "normal" if self._img_original is not None else "disabled"
        for btn in (
            self.btn_zoom_mas,
            self.btn_zoom_menos,
            self.btn_rotar_izq,
            self.btn_rotar,
            self.btn_auto_rotar,
            self.btn_ajustar,
        ):
            btn.configure(state=estado_img)
        self.btn_abrir.configure(state="normal" if existe else "disabled")

        if not existe:
            panel_vacio = tk.Frame(self, bg="#EAECEE")
            panel_vacio.pack(fill="both", expand=True)
            msg = self._mensaje_ausente or (
                "No se encontró el archivo físico del comprobante en disco\n"
                "(carpetas 'procesados/' o 'input_tickets/').\n\n"
                "Podés editar igualmente los datos y productos desde el panel derecho."
            )
            tk.Label(
                panel_vacio,
                text=msg,
                bg="#EAECEE",
                fg="#566573",
                font=("Segoe UI", 10),
                justify="center",
                wraplength=360,
            ).pack(pady=(90, 12), padx=16)
            self._cont_cuerpo = panel_vacio
            return

        if self._img_original is None and self.ruta_archivo is not None:
            panel_pdf = tk.Frame(self, bg="#EAECEE")
            panel_pdf.pack(fill="both", expand=True)
            ext = self.ruta_archivo.suffix.upper() or "archivo"
            msg = (
                f"Vista previa no disponible para '{ext}'.\n"
                "Abrilo con el visor del sistema para revisar los datos."
            )
            tk.Label(
                panel_pdf, text=msg, bg="#EAECEE", fg="#2C3E50", font=("Segoe UI", 10), justify="center"
            ).pack(pady=(80, 12), padx=12)
            ttk.Button(
                panel_pdf,
                text="Abrir en visor del sistema",
                style="Primary.TButton",
                command=self._abrir_externo,
            ).pack()
            self._cont_cuerpo = panel_pdf
            return

        cont_canvas = ttk.Frame(self)
        cont_canvas.pack(fill="both", expand=True)
        self._cont_cuerpo = cont_canvas

        self.canvas_img = tk.Canvas(cont_canvas, bg="#2C3E50", highlightthickness=0)
        scroll_y = ttk.Scrollbar(cont_canvas, orient="vertical", command=self.canvas_img.yview)
        scroll_x = ttk.Scrollbar(cont_canvas, orient="horizontal", command=self.canvas_img.xview)
        self.canvas_img.configure(yscrollcommand=scroll_y.set, xscrollcommand=scroll_x.set)

        self.canvas_img.grid(row=0, column=0, sticky="nsew")
        scroll_y.grid(row=0, column=1, sticky="ns")
        scroll_x.grid(row=1, column=0, sticky="ew")
        cont_canvas.rowconfigure(0, weight=1)
        cont_canvas.columnconfigure(0, weight=1)

        self.canvas_img.bind("<Configure>", lambda _e: self._on_canvas_img_resize())
        self.canvas_img.bind("<Enter>", lambda _e: self._bind_scroll())
        self.canvas_img.bind("<Leave>", lambda _e: self._unbind_scroll())
        self.after(60, self._refrescar_imagen)

    def _on_canvas_img_resize(self):
        if self._zoom is None:
            self._refrescar_imagen()

    def _refrescar_imagen(self):
        if self._img_original is None or self.canvas_img is None:
            return
        try:
            if not self.canvas_img.winfo_exists():
                return
        except tk.TclError:
            return

        img = self._img_original
        if self._angulo:
            img = img.rotate(-self._angulo, expand=True)

        cw = max(self.canvas_img.winfo_width(), 420)
        ch = max(self.canvas_img.winfo_height(), 460)

        if self._zoom is None:
            escala = min((cw - 16) / img.width, (ch - 16) / img.height, 1.0)
            escala = max(escala, 0.15)
        else:
            escala = self._zoom

        nuevo_w = max(1, int(img.width * escala))
        nuevo_h = max(1, int(img.height * escala))
        img_res = img.resize((nuevo_w, nuevo_h), Image.Resampling.LANCZOS)

        self._photo_ref = ImageTk.PhotoImage(img_res)
        self.canvas_img.delete("all")
        self.canvas_img.create_image(0, 0, anchor="nw", image=self._photo_ref)
        self.canvas_img.configure(scrollregion=(0, 0, nuevo_w, nuevo_h))

    def _cambiar_zoom(self, factor: float):
        if self._img_original is None or self.canvas_img is None:
            return
        if self._zoom is None:
            cw = max(self.canvas_img.winfo_width(), 420)
            ch = max(self.canvas_img.winfo_height(), 460)
            iw, ih = self._img_original.width, self._img_original.height
            if self._angulo % 180 == 90:
                iw, ih = ih, iw
            self._zoom = min((cw - 16) / iw, (ch - 16) / ih, 1.0)
        self._zoom = max(0.15, min(4.0, self._zoom * factor))
        self._refrescar_imagen()

    def _rotar_paso(self, delta: int):
        if self._img_original is None:
            return
        self._angulo = (self._angulo + delta) % 360
        self._refrescar_imagen()
        if self.on_rotacion_cambiada:
            self.on_rotacion_cambiada(self._angulo)

    def _rotar_imagen(self):
        self._rotar_paso(90)

    def _auto_rotar_ahora(self):
        if self._img_original is None:
            return
        self._angulo = detectar_rotacion_local(self._img_original)
        self._zoom = None
        self._refrescar_imagen()
        if self.on_rotacion_cambiada:
            self.on_rotacion_cambiada(self._angulo)

    def _ajustar_imagen(self):
        self._zoom = None
        self._refrescar_imagen()

    def _abrir_externo(self):
        if self.ruta_archivo and self.ruta_archivo.exists():
            os.startfile(self.ruta_archivo)

    def _bind_scroll(self):
        if self.canvas_img is None:
            return
        top = self.winfo_toplevel()

        def _scroll(e):
            if self.canvas_img is not None and getattr(e, "delta", 0):
                step = -1 if e.delta > 0 else 1
                self.canvas_img.yview_scroll(step, "units")

        top.bind_all("<MouseWheel>", _scroll)

    def _unbind_scroll(self):
        try:
            self.winfo_toplevel().unbind_all("<MouseWheel>")
        except tk.TclError:
            pass

    def _on_destroy(self, event):
        if event.widget is self:
            self._unbind_scroll()
