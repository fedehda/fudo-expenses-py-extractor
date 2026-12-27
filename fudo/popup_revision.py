"""Diálogo interactivo modal para revisar dudas en vivo durante el procesamiento
y consolidar correcciones directamente en memoria.db para los siguientes tickets del lote.
"""
from dataclasses import dataclass, field
from pathlib import Path
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable, Dict, List, Optional

from .catalogo import CatalogoFudo
from .combobox_buscable import ComboboxBuscable
from .dialogo_reglas import DialogoEditorRegla, prefill_desde_resultado
from .editor_articulos import EditorArticulosTicket
from .huella import senales_de
from .memoria import Memoria
from .precios import (
    extraer_articulos_de_comentario,
    formatear_comentario_desde_articulos,
    separar_prefijo_comentario,
)
from .router import ResultadoProcesamiento
from .validaciones import cuit_valido, formatear_cuit, parsear_monto_ar, solo_digitos
from .visor_comprobante import VisorComprobanteFrame


@dataclass
class DecisionRevision:
    accion: str  # "confirmar", "omitir", "omitir_todo", "descartar"
    correcciones: Dict[str, Any] = field(default_factory=dict)
    recordar_en_memoria: bool = True


def _parsear_importe_ui(texto: str) -> Optional[float]:
    return parsear_monto_ar(texto)


def _resumen_senales_preview(res: ResultadoProcesamiento) -> str:
    ext = res.extraccion
    if not ext:
        return "Sin señales visuales extraídas."
    senales = senales_de(ext, ext.cuit_emisor if cuit_valido(ext.cuit_emisor) else None)
    partes = []
    if senales.get("cuit"):
        partes.append(f"CUIT: {', '.join(sorted(senales['cuit']))}")
    if senales.get("telefono"):
        partes.append(f"Tel: {', '.join(sorted(senales['telefono'])[:2])}")
    if senales.get("alias_cbu"):
        partes.append(f"Alias/CBU: {', '.join(sorted(senales['alias_cbu'])[:1])}")
    if senales.get("encabezado"):
        enc = sorted(senales["encabezado"])[0]
        partes.append(f"Encabezado: '{enc[:40]}'")
    if senales.get("items"):
        partes.append(f"{len(senales['items'])} palabras de artículos")
    return " | ".join(partes) if partes else "Se guardará proveedor y hábitos contables."


class DialogoRevisionComprobante(tk.Toplevel):
    """Pop-up modal de dos paneles: visor del ticket + formulario de corrección con memoria."""

    def __init__(
        self,
        parent: tk.Misc,
        res: ResultadoProcesamiento,
        ruta_archivo: Path,
        indice: int,
        total_lote: int,
        catalogo: CatalogoFudo,
        memoria: Memoria,
        on_regla_creada: Optional[Callable[[], None]] = None,
    ):
        super().__init__(parent)
        self.res = res
        self.ruta_archivo = Path(ruta_archivo)
        self.indice = indice
        self.total_lote = total_lote
        self.catalogo = catalogo
        self.memoria = memoria
        self.on_regla_creada = on_regla_creada
        self.decision = DecisionRevision(accion="omitir")

        self.title(f"Revisión en Vivo ({indice}/{total_lote}) — {self.ruta_archivo.name}")
        self.geometry("1120x740")
        self.minsize(920, 600)
        self.configure(bg="#F8F9F9")
        self.transient(parent)
        self.grab_set()

        self._construir_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_omitir)
        self.bind("<Control-Return>", lambda _e: self._on_confirmar())
        self.bind("<Destroy>", self._on_destroy)

        self.focus_set()

    # ------------------------------------------------------------------ UI
    def _construir_ui(self):
        # 1. Banner superior con alertas
        banner = tk.Frame(self, bg="#FEF5E7", highlightbackground="#F39C12", highlightthickness=1)
        banner.pack(fill="x", padx=10, pady=(8, 4))

        lbl_tit = tk.Label(
            banner,
            text=f"Comprobante {self.indice} de {self.total_lote}: {self.ruta_archivo.name}",
            font=("Segoe UI", 10, "bold"),
            fg="#7E5109",
            bg="#FEF5E7",
            anchor="w",
        )
        lbl_tit.pack(fill="x", padx=10, pady=(6, 2))

        motivos = self.res.motivos or ["El comprobante requiere confirmación manual."]
        texto_motivos = "\n".join(f"  • {m}" for m in motivos)
        lbl_mot = tk.Label(
            banner,
            text=texto_motivos,
            font=("Segoe UI", 9),
            fg="#9C640C",
            bg="#FEF5E7",
            justify="left",
            anchor="w",
        )
        lbl_mot.pack(fill="x", padx=10, pady=(0, 6))

        # 2. Panel central dividido
        paned = ttk.PanedWindow(self, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=10, pady=4)

        self.visor = VisorComprobanteFrame(
            paned,
            self.ruta_archivo,
            text=" Comprobante Original ",
            angulo_inicial=getattr(self.res, "rotacion_grados", None),
            auto_rotar=True,
        )
        paned.add(self.visor, weight=5)

        frame_form_cont = ttk.LabelFrame(paned, text=" Corrección Rápida y Memoria ", padding=6)
        paned.add(frame_form_cont, weight=6)
        self._construir_formulario(frame_form_cont)

        # 3. Barra inferior de acciones
        footer = tk.Frame(self, bg="#EAEDED", pady=8)
        footer.pack(fill="x", side="bottom", padx=10, pady=(4, 8))

        btn_desc = ttk.Button(
            footer,
            text="Descartar comprobante",
            style="Action.TButton",
            command=self._on_descartar,
        )
        btn_desc.pack(side="left", padx=(8, 4))

        btn_omitir = ttk.Button(
            footer,
            text="Omitir (a Revisar)",
            style="Action.TButton",
            command=self._on_omitir,
        )
        btn_omitir.pack(side="left", padx=4)

        btn_omitir_todo = ttk.Button(
            footer,
            text="Omitir resto del lote",
            style="Action.TButton",
            command=self._on_omitir_todo,
        )
        btn_omitir_todo.pack(side="left", padx=4)

        btn_regla = ttk.Button(
            footer,
            text="⚡ Crear regla...",
            style="Action.TButton",
            command=self._on_crear_regla,
        )
        btn_regla.pack(side="left", padx=8)

        btn_conf = ttk.Button(
            footer,
            text="Confirmar y Guardar (Ctrl+Enter)",
            style="Primary.TButton",
            command=self._on_confirmar,
        )
        btn_conf.pack(side="right", padx=8)

    def _construir_formulario(self, parent: ttk.LabelFrame):
        # Contenedor scrollable para adaptarse a pantallas más pequeñas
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
        self._canvas_form = canvas

        fila = self.res.fila_gastos or {}
        ext = self.res.extraccion

        row_idx = 0

        # A0) Tarjeta de Posible Duplicado (si existe)
        dup = getattr(self.res, "duplicado_probable", None)
        if dup is not None:
            card_dup = tk.LabelFrame(
                form,
                text=" ⚠ Posible Comprobante Duplicado ",
                bg="#FDEDEC",
                fg="#922B21",
                font=("Segoe UI", 9, "bold"),
                padx=8,
                pady=6,
            )
            card_dup.grid(row=row_idx, column=0, columnspan=2, sticky="ew", pady=(0, 8))
            row_idx += 1

            det_dup = (
                f"Coincide con '{dup.archivo_previo}' ({dup.origen}):\n"
                f"Proveedor: {dup.proveedor_previo or '-'} | Fecha: {dup.fecha_previa or '-'} | "
                f"Monto: ${float(dup.monto_previo or 0.0):,.2f}"
            )
            if dup.numero_previo:
                det_dup += f" | Nro: {dup.numero_previo}"
            tk.Label(
                card_dup,
                text=det_dup,
                bg="#FDEDEC",
                fg="#78281F",
                font=("Segoe UI", 8),
                justify="left",
                wraplength=460,
            ).pack(anchor="w", pady=(0, 6))

            ttk.Button(
                card_dup,
                text="🗑 Descartar (es duplicado)",
                style="Action.TButton",
                command=self._on_descartar_duplicado,
            ).pack(anchor="w")

        # A) Tarjeta condicional de Saldo Anterior / Cuenta Corriente
        self.var_saldo_ant = tk.StringVar(
            value=f"{self.res.saldo_anterior:.2f}" if self.res.saldo_anterior is not None else ""
        )
        self.var_modo_monto = tk.StringVar(value="compra")
        monto_inicial = float(fila.get("monto") or 0.0)

        if self.res.saldo_anterior is not None or self.res.es_cuenta_corriente:
            card = tk.LabelFrame(
                form,
                text=" Cuenta Corriente / Saldo Anterior Detectado ",
                bg="#EBF5FB",
                fg="#1B4F72",
                font=("Segoe UI", 9, "bold"),
                padx=8,
                pady=6,
            )
            card.grid(row=row_idx, column=0, columnspan=2, sticky="ew", pady=(0, 8))
            row_idx += 1

            if self.res.evidencia_saldo_anterior:
                tk.Label(
                    card,
                    text=f"Texto detectado: {self.res.evidencia_saldo_anterior}",
                    bg="#EBF5FB",
                    fg="#2C3E50",
                    font=("Segoe UI", 8, "italic"),
                    wraplength=460,
                    justify="left",
                ).pack(anchor="w", pady=(0, 4))

            f_sa = tk.Frame(card, bg="#EBF5FB")
            f_sa.pack(fill="x", pady=2)
            tk.Label(f_sa, text="Saldo anterior ($):", bg="#EBF5FB", fg="#1B4F72").pack(side="left")
            ttk.Entry(f_sa, textvariable=self.var_saldo_ant, width=14).pack(side="left", padx=6)

            rb_compra = tk.Radiobutton(
                card,
                text=f"Cargar solo la compra actual (${monto_inicial:,.2f}) — Recomendado",
                variable=self.var_modo_monto,
                value="compra",
                bg="#EBF5FB",
                command=self._on_cambio_modo_monto,
            )
            rb_compra.pack(anchor="w")

            if self.res.monto_con_saldo is not None and self.res.monto_con_saldo > 0:
                rb_saldo = tk.Radiobutton(
                    card,
                    text=f"Cargar total con saldo acumulado (${self.res.monto_con_saldo:,.2f})",
                    variable=self.var_modo_monto,
                    value="con_saldo",
                    bg="#EBF5FB",
                    command=self._on_cambio_modo_monto,
                )
                rb_saldo.pack(anchor="w")

            rb_manual = tk.Radiobutton(
                card,
                text="Ingresar importe manualmente abajo",
                variable=self.var_modo_monto,
                value="manual",
                bg="#EBF5FB",
            )
            rb_manual.pack(anchor="w")

        # B) Proveedor y candidatos de huella
        ttk.Label(form, text="Proveedor:", font=("Segoe UI", 9, "bold")).grid(row=row_idx, column=0, sticky="w", pady=4)
        provs_combinados = sorted(
            set(self.catalogo.proveedores) | set(self.memoria.listar_nombres_proveedores()),
            key=str.lower,
        )
        self.var_proveedor = tk.StringVar(value=fila.get("proveedor", ""))
        self.combo_prov = ComboboxBuscable(
            form,
            textvariable=self.var_proveedor,
            values=provs_combinados,
            permitir_nuevo=True,
            width=38,
        )
        self.combo_prov.grid(row=row_idx, column=1, sticky="ew", padx=6, pady=4)
        self.combo_prov.bind("<<ComboboxSelected>>", lambda _e: self._on_proveedor_elegido())
        row_idx += 1

        if self.res.candidatos_huella:
            f_cands = ttk.Frame(form)
            f_cands.grid(row=row_idx, column=1, sticky="w", padx=6, pady=(0, 4))
            ttk.Label(f_cands, text="Sugeridos:", foreground="#566573").pack(side="left", padx=(0, 4))
            for cand in self.res.candidatos_huella[:3]:
                ttk.Button(
                    f_cands,
                    text=f"{cand.nombre} ({cand.puntaje:.0%})",
                    style="Action.TButton",
                    command=lambda n=cand.nombre: self._seleccionar_candidato(n),
                ).pack(side="left", padx=2)
            row_idx += 1

        # CUIT con validador en vivo
        ttk.Label(form, text="CUIT Emisor:").grid(row=row_idx, column=0, sticky="w", pady=4)
        f_cuit = ttk.Frame(form)
        f_cuit.grid(row=row_idx, column=1, sticky="ew", padx=6, pady=4)
        cuit_inicial = formatear_cuit(ext.cuit_emisor) if ext and ext.cuit_emisor else ""
        self.var_cuit = tk.StringVar(value=cuit_inicial or "")
        self.var_cuit.trace_add("write", lambda *_: self._actualizar_badge_cuit())
        ttk.Entry(f_cuit, textvariable=self.var_cuit, width=18).pack(side="left")
        self.lbl_cuit_estado = tk.Label(f_cuit, text="", bg="#F8F9F9", font=("Segoe UI", 8, "bold"))
        self.lbl_cuit_estado.pack(side="left", padx=8)
        self._actualizar_badge_cuit()
        row_idx += 1

        # C) Datos contables del comprobante
        ttk.Label(form, text="Monto ($):", font=("Segoe UI", 9, "bold")).grid(row=row_idx, column=0, sticky="w", pady=4)
        f_monto = ttk.Frame(form)
        f_monto.grid(row=row_idx, column=1, sticky="w", padx=6, pady=4)
        self.var_monto = tk.StringVar(value=f"{monto_inicial:.2f}" if monto_inicial else "0.00")
        self.var_monto.trace_add("write", lambda *_: self._actualizar_resumen_articulos())
        ttk.Entry(f_monto, textvariable=self.var_monto, width=18).pack(side="left")
        ttk.Button(f_monto, text="×100", width=5, command=lambda: self._multiplicar_monto_ui(100)).pack(side="left", padx=(6, 2))
        ttk.Button(f_monto, text="×1000", width=6, command=lambda: self._multiplicar_monto_ui(1000)).pack(side="left", padx=2)
        row_idx += 1

        sugs_esc = getattr(self.res, "sugerencias_escala", None) or []
        if sugs_esc:
            card_esc = tk.LabelFrame(
                form,
                text=" ⚠ Posible error de escala (ceros faltantes) ",
                bg="#FEF9E7",
                fg="#7D6608",
                font=("Segoe UI", 8, "bold"),
                padx=6,
                pady=4,
            )
            card_esc.grid(row=row_idx, column=1, sticky="ew", padx=6, pady=(0, 6))
            row_idx += 1
            for sug in sugs_esc[:3]:
                if sug.objetivo == "monto_total":
                    ttk.Button(
                        card_esc,
                        text=f"Aplicar ×{sug.factor} al Monto (${sug.valor_actual:,.2f} -> ${sug.valor_sugerido:,.2f})",
                        style="Action.TButton",
                        command=lambda v=sug.valor_sugerido: self.var_monto.set(f"{v:.2f}"),
                    ).pack(anchor="w", fill="x", pady=1)
                elif str(sug.objetivo).startswith("articulo:"):
                    try:
                        idx_art = int(str(sug.objetivo).split(":", 1)[1])
                    except ValueError:
                        idx_art = -1
                    if idx_art >= 0:
                        ttk.Button(
                            card_esc,
                            text=(
                                f"Aplicar ×{sug.factor} al ítem #{idx_art + 1} "
                                f"(${sug.valor_actual:,.2f} -> ${sug.valor_sugerido:,.2f})"
                            ),
                            style="Action.TButton",
                            command=lambda i=idx_art, fac=sug.factor: self.editor_articulos.aplicar_escala_indice(i, fac),
                        ).pack(anchor="w", fill="x", pady=1)
                else:
                    tk.Label(
                        card_esc,
                        text=f"• {sug.razon} -> sugerido ${sug.valor_sugerido:,.2f}",
                        bg="#FEF9E7",
                        fg="#7D6608",
                        font=("Segoe UI", 8),
                        wraplength=430,
                        justify="left",
                    ).pack(anchor="w")

        ttk.Label(form, text="Fecha (DD-MM-AAAA):").grid(row=row_idx, column=0, sticky="w", pady=4)
        self.var_fecha = tk.StringVar(value=str(fila.get("fecha", "")))
        ttk.Entry(form, textvariable=self.var_fecha, width=20).grid(row=row_idx, column=1, sticky="w", padx=6, pady=4)
        row_idx += 1

        cands_fecha = getattr(self.res, "candidatos_fecha", None) or []
        if cands_fecha:
            card_fec = tk.LabelFrame(
                form,
                text=" Fechas Sugeridas (Correlatividad / Foto / DD-MM) ",
                bg="#FEF9E7",
                fg="#7D6608",
                font=("Segoe UI", 8, "bold"),
                padx=6,
                pady=4,
            )
            card_fec.grid(row=row_idx, column=1, sticky="ew", padx=6, pady=(0, 6))
            row_idx += 1
            for cand in cands_fecha[:4]:
                ttk.Button(
                    card_fec,
                    text=cand.etiqueta_ui,
                    style="Action.TButton",
                    command=lambda f=cand.fecha_fudo: self.var_fecha.set(f),
                ).pack(anchor="w", fill="x", pady=1)

        ttk.Label(form, text="Tipo Comprobante:").grid(row=row_idx, column=0, sticky="w", pady=4)
        self.var_tipo = tk.StringVar(value=str(fila.get("tipo_comprobante", "Factura B")))
        ttk.Combobox(
            form,
            textvariable=self.var_tipo,
            values=self.catalogo.tipos_comprobante,
            width=26,
        ).grid(row=row_idx, column=1, sticky="w", padx=6, pady=4)
        row_idx += 1

        ttk.Label(form, text="N° Comprobante:").grid(row=row_idx, column=0, sticky="w", pady=4)
        self.var_numero = tk.StringVar(value=str(fila.get("numero_comprobante", "")))
        ttk.Entry(form, textvariable=self.var_numero, width=26).grid(row=row_idx, column=1, sticky="w", padx=6, pady=4)
        row_idx += 1

        ttk.Label(form, text="Categoría Fudo:").grid(row=row_idx, column=0, sticky="w", pady=4)
        self.var_categoria = tk.StringVar(value=str(fila.get("categoria", "")))
        ttk.Combobox(
            form,
            textvariable=self.var_categoria,
            values=self.catalogo.categorias,
            width=36,
        ).grid(row=row_idx, column=1, sticky="ew", padx=6, pady=4)
        row_idx += 1

        ttk.Label(form, text="Medio de Pago:").grid(row=row_idx, column=0, sticky="w", pady=4)
        self.var_medio_pago = tk.StringVar(value=str(fila.get("medio_pago", "")))
        ttk.Combobox(
            form,
            textvariable=self.var_medio_pago,
            values=self.catalogo.medios_pago,
            width=26,
        ).grid(row=row_idx, column=1, sticky="w", padx=6, pady=4)
        row_idx += 1

        ttk.Label(form, text="Caja:").grid(row=row_idx, column=0, sticky="w", pady=4)
        self.var_caja = tk.StringVar(value=str(fila.get("caja", "")))
        ttk.Combobox(
            form,
            textvariable=self.var_caja,
            values=self.catalogo.cajas,
            width=26,
        ).grid(row=row_idx, column=1, sticky="w", padx=6, pady=4)
        row_idx += 1

        comentario_inicial = str(fila.get("comentario", ""))
        self._prefijo_comentario, _ = separar_prefijo_comentario(comentario_inicial)
        arts_iniciales = list(ext.articulos) if ext and ext.articulos else []

        self.editor_articulos = EditorArticulosTicket(
            form,
            articulos=arts_iniciales,
            get_monto_ticket=lambda: _parsear_importe_ui(self.var_monto.get()),
            on_cambio=self._on_articulos_cambiados,
            on_aplicar_monto=lambda suma: self.var_monto.set(f"{suma:.2f}"),
            on_importar_comentario=lambda: extraer_articulos_de_comentario(
                self.txt_comentario.get("1.0", "end").strip(),
                monto_total=_parsear_importe_ui(self.var_monto.get()) or 0.0,
            ),
            get_sugerencias_articulos=self.memoria.listar_nombres_articulos,
        )
        self.editor_articulos.grid(row=row_idx, column=0, columnspan=2, sticky="ew", pady=(6, 4))
        row_idx += 1

        self.var_sync_comentario = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            form,
            text="Sincronizar comentario automáticamente desde los productos",
            variable=self.var_sync_comentario,
            command=self._on_toggle_sync_comentario,
        ).grid(row=row_idx, column=1, sticky="w", padx=6, pady=(2, 0))
        row_idx += 1

        ttk.Label(form, text="Comentario:").grid(row=row_idx, column=0, sticky="nw", pady=4)
        self.txt_comentario = tk.Text(form, height=3, width=38, font=("Segoe UI", 9), wrap="word")
        self.txt_comentario.insert("1.0", comentario_inicial)
        self.txt_comentario.grid(row=row_idx, column=1, sticky="ew", padx=6, pady=4)
        row_idx += 1

        if self.res.impuestos_total > 0 or self.res.resumen_impuestos:
            lbl_imp = tk.Label(
                form,
                text=(
                    f"Impuestos/Percepciones (${self.res.impuestos_total:,.2f}): "
                    f"{self.res.resumen_impuestos} (ya sumados a los ítems)"
                ),
                bg="#F8F9F9",
                fg="#1B4F72",
                font=("Segoe UI", 8, "bold"),
                wraplength=480,
                justify="left",
            )
            lbl_imp.grid(row=row_idx, column=1, sticky="w", padx=6, pady=(0, 6))
            row_idx += 1

        # D) Aprendizaje en memoria
        sep = ttk.Separator(form, orient="horizontal")
        sep.grid(row=row_idx, column=0, columnspan=2, sticky="ew", pady=6)
        row_idx += 1

        self.var_recordar = tk.BooleanVar(value=True)
        chk_rec = ttk.Checkbutton(
            form,
            text="Recordar proveedor, hábitos contables y huellas en memoria para próximos tickets",
            variable=self.var_recordar,
        )
        chk_rec.grid(row=row_idx, column=0, columnspan=2, sticky="w", pady=2)
        row_idx += 1

        lbl_sen = tk.Label(
            form,
            text=f"Señales a guardar: {_resumen_senales_preview(self.res)}",
            bg="#F8F9F9",
            fg="#7F8C8D",
            font=("Segoe UI", 8),
            wraplength=480,
            justify="left",
        )
        lbl_sen.grid(row=row_idx, column=0, columnspan=2, sticky="w", padx=4, pady=(2, 8))

        form.columnconfigure(1, weight=1)

    # ------------------------------------------------------------------ Helpers UI
    def _bind_scroll(self, widget: tk.Canvas):
        def _scroll(e):
            if getattr(e, "delta", 0):
                step = -1 if e.delta > 0 else 1
                widget.yview_scroll(step, "units")

        self.bind_all("<MouseWheel>", _scroll)

    def _unbind_scroll(self):
        self.unbind_all("<MouseWheel>")

    def _on_destroy(self, event):
        if event.widget is self:
            self._unbind_scroll()

    def _seleccionar_candidato(self, nombre: str):
        self.var_proveedor.set(nombre)
        self._on_proveedor_elegido()

    def _on_proveedor_elegido(self):
        nombre = self.var_proveedor.get().strip()
        if not nombre:
            return
        mem_prov = self.memoria.buscar_por_nombre(nombre)
        if not mem_prov:
            return
        if mem_prov.get("categoria_habitual"):
            self.var_categoria.set(mem_prov["categoria_habitual"])
        if mem_prov.get("caja_habitual"):
            self.var_caja.set(mem_prov["caja_habitual"])
        # Respetar Cta. Cte. si este ticket ya trajo saldo anterior
        if mem_prov.get("medio_pago_habitual") and not (
            self.res.es_cuenta_corriente and self.var_medio_pago.get() == "Cta. Cte."
        ):
            self.var_medio_pago.set(mem_prov["medio_pago_habitual"])
        if not self.var_cuit.get().strip() and mem_prov.get("cuit"):
            self.var_cuit.set(formatear_cuit(mem_prov["cuit"]) or "")

    def _multiplicar_monto_ui(self, factor: int):
        val = _parsear_importe_ui(self.var_monto.get())
        if val is not None and val > 0:
            self.var_monto.set(f"{round(val * factor, 2):.2f}")

    def _on_cambio_modo_monto(self):
        modo = self.var_modo_monto.get()
        fila = self.res.fila_gastos or {}
        if modo == "compra":
            val = float(fila.get("monto") or 0.0)
            self.var_monto.set(f"{val:.2f}")
        elif modo == "con_saldo" and self.res.monto_con_saldo is not None:
            self.var_monto.set(f"{self.res.monto_con_saldo:.2f}")

    def _actualizar_badge_cuit(self):
        raw = self.var_cuit.get().strip()
        if not raw:
            self.lbl_cuit_estado.config(text="Sin CUIT", fg="#7F8C8D")
            return
        if cuit_valido(solo_digitos(raw)):
            self.lbl_cuit_estado.config(text="✔ Válido", fg="#27AE60")
        else:
            self.lbl_cuit_estado.config(text="✘ CUIT inválido", fg="#C0392B")

    def _actualizar_resumen_articulos(self):
        if getattr(self, "editor_articulos", None) is not None:
            self.editor_articulos.actualizar_resumen()

    def _on_articulos_cambiados(self):
        if getattr(self, "var_sync_comentario", None) and self.var_sync_comentario.get():
            self._sincronizar_comentario()

    def _on_toggle_sync_comentario(self):
        if self.var_sync_comentario.get():
            self._sincronizar_comentario()

    def _sincronizar_comentario(self):
        ext = self.res.extraccion
        razon = self.var_proveedor.get().strip() or (ext.razon_social if ext else None)
        prefijo_actual, _ = separar_prefijo_comentario(self.txt_comentario.get("1.0", "end").strip())
        prefijo = prefijo_actual or self._prefijo_comentario
        nuevo = formatear_comentario_desde_articulos(
            self.editor_articulos.obtener_articulos(),
            razon_social=razon,
            prefijo=prefijo,
        )
        self.txt_comentario.delete("1.0", "end")
        self.txt_comentario.insert("1.0", nuevo)

    # ------------------------------------------------------------------ Acciones
    def _on_confirmar(self):
        monto = _parsear_importe_ui(self.var_monto.get())
        if monto is None or monto <= 0:
            messagebox.showwarning("Importe inválido", "Ingresá un monto válido mayor a 0.", parent=self)
            return

        prov = self.var_proveedor.get().strip()
        if not prov or prov == "Sin identificar":
            ok = messagebox.askyesno(
                "Proveedor sin identificar",
                "El proveedor sigue vacío o 'Sin identificar'.\n¿Confirmar de todos modos?",
                parent=self,
            )
            if not ok:
                return
            prov = prov or "Sin identificar"

        cuit_raw = self.var_cuit.get().strip()
        if cuit_raw and not cuit_valido(solo_digitos(cuit_raw)):
            ok_cuit = messagebox.askyesno(
                "CUIT inválido",
                f"El CUIT '{cuit_raw}' no pasa el dígito verificador.\n¿Guardar ignorando este CUIT?",
                parent=self,
            )
            if not ok_cuit:
                return
            cuit_raw = ""

        saldo_ant = _parsear_importe_ui(self.var_saldo_ant.get())
        arts_editados = self.editor_articulos.obtener_articulos()
        correcciones: Dict[str, Any] = {
            "proveedor": prov,
            "cuit": cuit_raw,
            "monto": monto,
            "fecha": self.var_fecha.get().strip(),
            "tipo_comprobante": self.var_tipo.get().strip(),
            "numero_comprobante": self.var_numero.get().strip(),
            "categoria": self.var_categoria.get().strip(),
            "medio_pago": self.var_medio_pago.get().strip(),
            "caja": self.var_caja.get().strip(),
            "comentario": self.txt_comentario.get("1.0", "end").strip(),
            "articulos": arts_editados,
        }
        if saldo_ant is not None:
            correcciones["saldo_anterior"] = saldo_ant
        if self.visor.tiene_imagen:
            correcciones["rotacion_grados"] = self.visor.angulo

        self.decision = DecisionRevision(
            accion="confirmar",
            correcciones=correcciones,
            recordar_en_memoria=bool(self.var_recordar.get()),
        )
        self.destroy()

    def _on_omitir(self):
        self.decision = DecisionRevision(accion="omitir")
        self.destroy()

    def _on_omitir_todo(self):
        self.decision = DecisionRevision(accion="omitir_todo")
        self.destroy()

    def _on_descartar(self):
        ok = messagebox.askyesno(
            "Descartar comprobante",
            f"¿Descartar '{self.ruta_archivo.name}'?\nNo se incluirá en el Excel, no se guardará en memoria ni se moverá a procesados.",
            parent=self,
        )
        if not ok:
            return
        self.decision = DecisionRevision(accion="descartar")
        self.destroy()

    def _on_descartar_duplicado(self):
        self.decision = DecisionRevision(accion="descartar")
        self.destroy()

    def _on_crear_regla(self):
        fila = self.res.fila_gastos or {}
        prov_actual = self.var_proveedor.get().strip()
        prov_orig = (fila.get("proveedor") or "").strip()
        tpl = prefill_desde_resultado(
            self.res,
            proveedor_actual=prov_actual,
            proveedor_anterior=prov_orig if prov_orig != prov_actual else None,
        )

        def _guardada(_rid: int):
            if self.on_regla_creada:
                self.on_regla_creada()
            messagebox.showinfo(
                "Regla guardada",
                "La regla ya quedó activa y se aplicará automáticamente a los próximos comprobantes del lote.",
                parent=self,
            )

        dlg = DialogoEditorRegla(
            self,
            self.catalogo,
            self.memoria,
            regla_inicial=tpl,
            on_guardada=_guardada,
        )
        self.wait_window(dlg)


def mostrar_dialogo_revision(
    parent: tk.Misc,
    res: ResultadoProcesamiento,
    ruta_archivo: Path,
    indice: int,
    total_lote: int,
    catalogo: CatalogoFudo,
    memoria: Memoria,
    on_regla_creada: Optional[Callable[[], None]] = None,
) -> DecisionRevision:
    """Abre el diálogo modal de revisión y devuelve la decisión del usuario."""
    dlg = DialogoRevisionComprobante(
        parent=parent,
        res=res,
        ruta_archivo=ruta_archivo,
        indice=indice,
        total_lote=total_lote,
        catalogo=catalogo,
        memoria=memoria,
        on_regla_creada=on_regla_creada,
    )
    parent.wait_window(dlg)
    return dlg.decision
