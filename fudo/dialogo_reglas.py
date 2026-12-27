"""Diálogo visual para crear, editar y probar reglas condicionales (SI / EXCEPTO / ENTONCES / SI NO)."""
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable, Dict, List, Optional

from .catalogo import CatalogoFudo
from .combobox_buscable import ComboboxBuscable
from .memoria import Memoria
from .reglas import (
    ACCIONES_CATALOGO,
    CAMPOS_REGLA,
    OPERADORES_REGLA,
    POLITICAS_FECHA,
    AccionRegla,
    CondicionRegla,
    ReglaNegocio,
    simular_regla_en_historial,
)


def prefill_desde_resultado(
    res: Any,
    proveedor_actual: Optional[str] = None,
    proveedor_anterior: Optional[str] = None,
) -> Dict[str, Any]:
    """Arma una plantilla de regla prellenada a partir de un comprobante revisado en vivo."""
    ext = getattr(res, "extraccion", None)
    fila = getattr(res, "fila_gastos", None) or {}
    prov_nuevo = (proveedor_actual or fila.get("proveedor") or "").strip()
    prov_prev = (proveedor_anterior or "").strip()

    condiciones_si: List[Dict[str, str]] = []
    if ext and getattr(ext, "articulos", None):
        desc0 = next((a.descripcion.strip() for a in ext.articulos if getattr(a, "descripcion", None)), "")
        if desc0:
            palabra = desc0.split()[0] if len(desc0.split()[0]) >= 4 else desc0[:25]
            condiciones_si.append({"campo": "articulos_texto", "operador": "contiene", "valor": palabra})
    if not condiciones_si and ext and getattr(ext, "razon_social", None):
        condiciones_si.append({"campo": "razon_social", "operador": "contiene", "valor": str(ext.razon_social)[:30]})
    if not condiciones_si and prov_nuevo and prov_nuevo != "Sin identificar":
        condiciones_si.append({"campo": "proveedor", "operador": "igual", "valor": prov_nuevo})
    if not condiciones_si:
        condiciones_si.append({"campo": "articulos_texto", "operador": "contiene", "valor": ""})

    acciones_entonces: List[Dict[str, str]] = []
    if prov_nuevo and prov_nuevo != "Sin identificar":
        acciones_entonces.append({"tipo": "asignar_proveedor", "valor": prov_nuevo})
    if prov_prev and prov_prev != "Sin identificar" and prov_prev.lower() != prov_nuevo.lower():
        acciones_entonces.append({"tipo": "excluir_proveedor", "valor": prov_prev})
    if not acciones_entonces:
        acciones_entonces.append({"tipo": "asignar_categoria", "valor": fila.get("categoria") or "Compras y proveedores"})

    nombre = f"Regla para {prov_nuevo}" if prov_nuevo and prov_nuevo != "Sin identificar" else "Nueva regla desde revisión"
    return {
        "nombre": nombre,
        "activa": True,
        "prioridad": 50,
        "operador_si": "AND",
        "condiciones_si": condiciones_si,
        "operador_excepto": "OR",
        "condiciones_excepto": [],
        "acciones_entonces": acciones_entonces,
        "acciones_sino": [],
    }


class DialogoEditorRegla(tk.Toplevel):
    """Editor modal visual para reglas SI / Y / O / EXCEPTO / ENTONCES / SI NO."""

    def __init__(
        self,
        parent: tk.Misc,
        catalogo: CatalogoFudo,
        memoria: Memoria,
        regla_inicial: Optional[Dict[str, Any]] = None,
        on_guardada: Optional[Callable[[int], None]] = None,
    ):
        super().__init__(parent)
        self.catalogo = catalogo
        self.memoria = memoria
        self.on_guardada = on_guardada
        self.regla_guardada_id: Optional[int] = None

        self._regla_dict = dict(regla_inicial) if regla_inicial else {
            "nombre": "",
            "activa": True,
            "prioridad": 100,
            "operador_si": "AND",
            "condiciones_si": [{"campo": "articulos_texto", "operador": "contiene", "valor": ""}],
            "operador_excepto": "OR",
            "condiciones_excepto": [],
            "acciones_entonces": [{"tipo": "asignar_proveedor", "valor": ""}],
            "acciones_sino": [],
        }

        self._campos_lbl_a_key = {lbl: k for k, lbl in CAMPOS_REGLA}
        self._campos_key_a_lbl = dict(CAMPOS_REGLA)
        self._ops_lbl_a_key = {lbl: k for k, lbl in OPERADORES_REGLA}
        self._ops_key_a_lbl = dict(OPERADORES_REGLA)
        self._acc_lbl_a_key = {lbl: k for k, lbl in ACCIONES_CATALOGO}
        self._acc_key_a_lbl = dict(ACCIONES_CATALOGO)
        self._pol_lbl_a_key = {lbl: k for k, lbl in POLITICAS_FECHA}
        self._pol_key_a_lbl = dict(POLITICAS_FECHA)

        self._provs_disponibles = sorted(
            set(self.catalogo.proveedores) | set(self.memoria.listar_nombres_proveedores()),
            key=str.lower,
        )

        self._filas_si: List[Dict[str, Any]] = []
        self._filas_exc: List[Dict[str, Any]] = []
        self._filas_ent: List[Dict[str, Any]] = []
        self._filas_sino: List[Dict[str, Any]] = []

        self.title("Editor de Reglas y Excepciones")
        self.geometry("920x700")
        self.minsize(780, 560)
        self.configure(bg="#F8F9F9")
        self.transient(parent)
        self.grab_set()

        self._construir_ui()
        self._cargar_desde_dict(self._regla_dict)
        self.focus_set()

    def _construir_ui(self):
        # 1. Cabecera: nombre, prioridad, activa + plantillas rápidas
        top = ttk.LabelFrame(self, text=" Identificación y Plantillas Rápidas ", padding=8)
        top.pack(fill="x", padx=10, pady=(8, 4))

        ttk.Label(top, text="Nombre de la regla:", font=("Segoe UI", 9, "bold")).grid(row=0, column=0, sticky="w", pady=3)
        self.var_nombre = tk.StringVar()
        ttk.Entry(top, textvariable=self.var_nombre, width=42).grid(row=0, column=1, sticky="ew", padx=6, pady=3)

        ttk.Label(top, text="Prioridad (menor = antes):").grid(row=0, column=2, sticky="w", padx=(10, 2))
        self.var_prioridad = tk.IntVar(value=100)
        ttk.Spinbox(top, from_=1, to=999, textvariable=self.var_prioridad, width=6).grid(row=0, column=3, padx=4)

        self.var_activa = tk.BooleanVar(value=True)
        ttk.Checkbutton(top, text="Regla activa", variable=self.var_activa).grid(row=0, column=4, padx=10)

        f_tpl = ttk.Frame(top)
        f_tpl.grid(row=1, column=0, columnspan=5, sticky="w", pady=(6, 2))
        ttk.Label(f_tpl, text="Plantillas 1 clic:", foreground="#566573").pack(side="left", padx=(0, 6))
        ttk.Button(f_tpl, text="Excluir otro proveedor", command=lambda: self._aplicar_plantilla("excluir")).pack(side="left", padx=2)
        ttk.Button(f_tpl, text="Fecha EXIF si falta", command=lambda: self._aplicar_plantilla("exif")).pack(side="left", padx=2)
        ttk.Button(f_tpl, text="Caja/Cat. fija", command=lambda: self._aplicar_plantilla("contable")).pack(side="left", padx=2)
        ttk.Button(f_tpl, text="Descartar tickets", command=lambda: self._aplicar_plantilla("descartar")).pack(side="left", padx=2)

        top.columnconfigure(1, weight=1)

        # 2. Área scrollable con los 4 bloques (SI, EXCEPTO, ENTONCES, SI NO)
        cont = ttk.Frame(self)
        cont.pack(fill="both", expand=True, padx=10, pady=4)

        canvas = tk.Canvas(cont, bg="#F8F9F9", highlightthickness=0)
        scroll_y = ttk.Scrollbar(cont, orient="vertical", command=canvas.yview)
        body = ttk.Frame(canvas, padding=4)
        body.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        win_id = canvas.create_window((0, 0), window=body, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win_id, width=e.width))
        canvas.configure(yscrollcommand=scroll_y.set)
        canvas.pack(side="left", fill="both", expand=True)
        scroll_y.pack(side="right", fill="y")

        # Bloque SI
        self.var_op_si = tk.StringVar(value="AND")
        self.frame_si = self._crear_bloque_condiciones(
            body,
            titulo=" 1. SI se cumple... ",
            var_op=self.var_op_si,
            on_add=lambda: self._agregar_fila_condicion(self.frame_si_rows, self._filas_si),
        )
        self.frame_si_rows = ttk.Frame(self.frame_si)
        self.frame_si_rows.pack(fill="x", pady=4)

        # Bloque EXCEPTO
        self.var_op_exc = tk.StringVar(value="OR")
        self.frame_exc = self._crear_bloque_condiciones(
            body,
            titulo=" 2. EXCEPTO si... (opcional — anula la regla si coincide) ",
            var_op=self.var_op_exc,
            on_add=lambda: self._agregar_fila_condicion(self.frame_exc_rows, self._filas_exc),
        )
        self.frame_exc_rows = ttk.Frame(self.frame_exc)
        self.frame_exc_rows.pack(fill="x", pady=4)

        # Bloque ENTONCES
        self.frame_ent = ttk.LabelFrame(body, text=" 3. ENTONCES hacer... ", padding=8)
        self.frame_ent.pack(fill="x", pady=5)
        ttk.Button(
            self.frame_ent,
            text="➕ Agregar acción ENTONCES",
            command=lambda: self._agregar_fila_accion(self.frame_ent_rows, self._filas_ent),
        ).pack(anchor="w")
        self.frame_ent_rows = ttk.Frame(self.frame_ent)
        self.frame_ent_rows.pack(fill="x", pady=4)

        # Bloque SI NO (ELSE)
        self.frame_sino = ttk.LabelFrame(body, text=" 4. SI NO se cumple el SI -> hacer... (ELSE opcional) ", padding=8)
        self.frame_sino.pack(fill="x", pady=5)
        ttk.Button(
            self.frame_sino,
            text="➕ Agregar acción SI NO",
            command=lambda: self._agregar_fila_accion(self.frame_sino_rows, self._filas_sino),
        ).pack(anchor="w")
        self.frame_sino_rows = ttk.Frame(self.frame_sino)
        self.frame_sino_rows.pack(fill="x", pady=4)

        # 3. Barra inferior
        footer = tk.Frame(self, bg="#EAEDED", pady=8)
        footer.pack(fill="x", side="bottom", padx=10, pady=(4, 8))

        ttk.Button(footer, text="🧪 Probar contra historial", command=self._on_probar).pack(side="left", padx=8)
        ttk.Button(footer, text="Cancelar", command=self.destroy).pack(side="right", padx=6)
        ttk.Button(footer, text="💾 Guardar Regla", style="Primary.TButton", command=self._on_guardar).pack(side="right", padx=6)

    def _crear_bloque_condiciones(self, parent, titulo: str, var_op: tk.StringVar, on_add: Callable[[], None]):
        lf = ttk.LabelFrame(parent, text=titulo, padding=8)
        lf.pack(fill="x", pady=5)
        bar = ttk.Frame(lf)
        bar.pack(fill="x")
        ttk.Label(bar, text="Combinación:").pack(side="left", padx=(0, 6))
        ttk.Radiobutton(bar, text="Todas (Y / AND)", variable=var_op, value="AND").pack(side="left", padx=4)
        ttk.Radiobutton(bar, text="Cualquiera (O / OR)", variable=var_op, value="OR").pack(side="left", padx=4)
        ttk.Button(bar, text="➕ Agregar condición", command=on_add).pack(side="right")
        return lf

    def _agregar_fila_condicion(
        self,
        contenedor: ttk.Frame,
        lista_refs: List[Dict[str, Any]],
        cond: Optional[Dict[str, str]] = None,
    ):
        row = ttk.Frame(contenedor)
        row.pack(fill="x", pady=2)

        c_init = cond or {"campo": "articulos_texto", "operador": "contiene", "valor": ""}
        var_campo = tk.StringVar(value=self._campos_key_a_lbl.get(c_init["campo"], CAMPOS_REGLA[0][1]))
        var_op = tk.StringVar(value=self._ops_key_a_lbl.get(c_init["operador"], OPERADORES_REGLA[0][1]))
        var_val = tk.StringVar(value=c_init.get("valor", ""))

        cb_campo = ttk.Combobox(row, textvariable=var_campo, values=[lbl for _k, lbl in CAMPOS_REGLA], state="readonly", width=28)
        cb_campo.pack(side="left", padx=(0, 4))

        cb_op = ttk.Combobox(row, textvariable=var_op, values=[lbl for _k, lbl in OPERADORES_REGLA], state="readonly", width=20)
        cb_op.pack(side="left", padx=4)

        ent_val = ttk.Entry(row, textvariable=var_val, width=30)
        ent_val.pack(side="left", fill="x", expand=True, padx=4)

        ref = {"row": row, "campo": var_campo, "op": var_op, "val": var_val}
        lista_refs.append(ref)

        def _quitar():
            if ref in lista_refs:
                lista_refs.remove(ref)
            row.destroy()

        ttk.Button(row, text="✖", width=3, command=_quitar).pack(side="right", padx=2)

    def _opciones_para_accion(self, tipo_key: str) -> List[str]:
        if tipo_key in ("asignar_proveedor", "excluir_proveedor"):
            return self._provs_disponibles
        if tipo_key == "asignar_categoria":
            return self.catalogo.categorias
        if tipo_key == "asignar_caja":
            return self.catalogo.cajas
        if tipo_key == "asignar_medio_pago":
            return self.catalogo.medios_pago
        if tipo_key == "asignar_tipo_comprobante":
            return self.catalogo.tipos_comprobante
        if tipo_key == "politica_fecha":
            return [lbl for _k, lbl in POLITICAS_FECHA]
        return []

    def _agregar_fila_accion(
        self,
        contenedor: ttk.Frame,
        lista_refs: List[Dict[str, Any]],
        acc: Optional[Dict[str, str]] = None,
    ):
        row = ttk.Frame(contenedor)
        row.pack(fill="x", pady=2)

        a_init = acc or {"tipo": "asignar_proveedor", "valor": ""}
        tipo_key = a_init.get("tipo", "asignar_proveedor")
        val_inicial = a_init.get("valor", "")
        if tipo_key == "politica_fecha" and val_inicial in self._pol_key_a_lbl:
            val_inicial = self._pol_key_a_lbl[val_inicial]

        var_tipo = tk.StringVar(value=self._acc_key_a_lbl.get(tipo_key, ACCIONES_CATALOGO[0][1]))
        var_val = tk.StringVar(value=val_inicial)

        cb_tipo = ttk.Combobox(row, textvariable=var_tipo, values=[lbl for _k, lbl in ACCIONES_CATALOGO], state="readonly", width=36)
        cb_tipo.pack(side="left", padx=(0, 4))

        cb_val = ComboboxBuscable(
            row,
            textvariable=var_val,
            values=self._opciones_para_accion(tipo_key),
            permitir_nuevo=True,
            width=34,
        )
        cb_val.pack(side="left", fill="x", expand=True, padx=4)

        def _on_tipo_cambio(_e=None):
            t_k = self._acc_lbl_a_key.get(var_tipo.get(), "")
            opts = self._opciones_para_accion(t_k)
            cb_val["values"] = opts
            if t_k == "politica_fecha" and opts and var_val.get() not in opts:
                var_val.set(opts[0])
            elif t_k in ("descartar_comprobante", "permitir_duplicado_probable") and not var_val.get():
                var_val.set("")

        cb_tipo.bind("<<ComboboxSelected>>", _on_tipo_cambio)

        ref = {"row": row, "tipo": var_tipo, "val": var_val}
        lista_refs.append(ref)

        def _quitar():
            if ref in lista_refs:
                lista_refs.remove(ref)
            row.destroy()

        ttk.Button(row, text="✖", width=3, command=_quitar).pack(side="right", padx=2)

    def _limpiar_filas(self, contenedor: ttk.Frame, lista_refs: List[Dict[str, Any]]):
        for ref in list(lista_refs):
            ref["row"].destroy()
        lista_refs.clear()

    def _cargar_desde_dict(self, d: Dict[str, Any]):
        self.var_nombre.set(d.get("nombre", ""))
        self.var_prioridad.set(int(d.get("prioridad") if d.get("prioridad") is not None else 100))
        self.var_activa.set(bool(d.get("activa", True)))
        self.var_op_si.set(d.get("operador_si", "AND"))
        self.var_op_exc.set(d.get("operador_excepto", "OR"))

        self._limpiar_filas(self.frame_si_rows, self._filas_si)
        for c in d.get("condiciones_si") or []:
            self._agregar_fila_condicion(self.frame_si_rows, self._filas_si, c)

        self._limpiar_filas(self.frame_exc_rows, self._filas_exc)
        for c in d.get("condiciones_excepto") or []:
            self._agregar_fila_condicion(self.frame_exc_rows, self._filas_exc, c)

        self._limpiar_filas(self.frame_ent_rows, self._filas_ent)
        for a in d.get("acciones_entonces") or []:
            self._agregar_fila_accion(self.frame_ent_rows, self._filas_ent, a)

        self._limpiar_filas(self.frame_sino_rows, self._filas_sino)
        for a in d.get("acciones_sino") or []:
            self._agregar_fila_accion(self.frame_sino_rows, self._filas_sino, a)

    def _aplicar_plantilla(self, tipo: str):
        if tipo == "excluir":
            d = {
                "nombre": "Desambiguar proveedor por artículo",
                "activa": True,
                "prioridad": 40,
                "operador_si": "AND",
                "condiciones_si": [{"campo": "articulos_texto", "operador": "contiene", "valor": "producto_clave"}],
                "operador_excepto": "OR",
                "condiciones_excepto": [],
                "acciones_entonces": [
                    {"tipo": "asignar_proveedor", "valor": self._provs_disponibles[0] if self._provs_disponibles else ""},
                    {"tipo": "excluir_proveedor", "valor": ""},
                ],
                "acciones_sino": [],
            }
        elif tipo == "exif":
            d = {
                "nombre": "Usar fecha de foto/WhatsApp si falta",
                "activa": True,
                "prioridad": 60,
                "operador_si": "AND",
                "condiciones_si": [{"campo": "proveedor", "operador": "igual", "valor": ""}],
                "operador_excepto": "OR",
                "condiciones_excepto": [],
                "acciones_entonces": [{"tipo": "politica_fecha", "valor": "usar_exif_si_falta"}],
                "acciones_sino": [],
            }
        elif tipo == "contable":
            d = {
                "nombre": "Asignar Categoría/Caja fija a proveedor",
                "activa": True,
                "prioridad": 70,
                "operador_si": "AND",
                "condiciones_si": [{"campo": "proveedor", "operador": "igual", "valor": ""}],
                "operador_excepto": "OR",
                "condiciones_excepto": [],
                "acciones_entonces": [
                    {"tipo": "asignar_categoria", "valor": self.catalogo.categorias[0] if self.catalogo.categorias else ""},
                    {"tipo": "asignar_caja", "valor": self.catalogo.cajas[0] if self.catalogo.cajas else "Principal"},
                ],
                "acciones_sino": [],
            }
        else:
            d = {
                "nombre": "Descartar comandas / presupuestos internos",
                "activa": True,
                "prioridad": 20,
                "operador_si": "OR",
                "condiciones_si": [{"campo": "articulos_texto", "operador": "contiene", "valor": "presupuesto"}],
                "operador_excepto": "OR",
                "condiciones_excepto": [],
                "acciones_entonces": [{"tipo": "descartar_comprobante", "valor": "Comprobante interno no imputable"}],
                "acciones_sino": [],
            }
        d["id"] = self._regla_dict.get("id")
        self._cargar_desde_dict(d)

    def _construir_regla_dict(self) -> Optional[Dict[str, Any]]:
        nombre = self.var_nombre.get().strip()
        if not nombre:
            messagebox.showwarning("Falta nombre", "Ingresá un nombre descriptivo para la regla.", parent=self)
            return None

        def _leer_conds(refs):
            out = []
            for r in refs:
                campo = self._campos_lbl_a_key.get(r["campo"].get(), "articulos_texto")
                op = self._ops_lbl_a_key.get(r["op"].get(), "contiene")
                val = r["val"].get().strip()
                if op not in ("vacio", "no_vacio") and not val:
                    continue
                out.append(CondicionRegla(campo=campo, operador=op, valor=val).to_dict())
            return out

        def _leer_accs(refs):
            out = []
            for r in refs:
                tipo = self._acc_lbl_a_key.get(r["tipo"].get(), "")
                if not tipo:
                    continue
                val = r["val"].get().strip()
                if tipo == "politica_fecha":
                    val = self._pol_lbl_a_key.get(val, val)
                if tipo not in ("descartar_comprobante", "marcar_revisar", "permitir_duplicado_probable") and not val:
                    continue
                out.append(AccionRegla(tipo=tipo, valor=val).to_dict())
            return out

        cond_si = _leer_conds(self._filas_si)
        if not cond_si:
            messagebox.showwarning("Faltan condiciones", "Agregá al menos una condición válida en el bloque SI.", parent=self)
            return None

        acc_ent = _leer_accs(self._filas_ent)
        if not acc_ent:
            messagebox.showwarning("Faltan acciones", "Agregá al menos una acción en el bloque ENTONCES.", parent=self)
            return None

        return {
            "id": self._regla_dict.get("id"),
            "nombre": nombre,
            "activa": bool(self.var_activa.get()),
            "prioridad": int(self.var_prioridad.get()),
            "operador_si": self.var_op_si.get(),
            "condiciones_si": cond_si,
            "operador_excepto": self.var_op_exc.get(),
            "condiciones_excepto": _leer_conds(self._filas_exc),
            "acciones_entonces": acc_ent,
            "acciones_sino": _leer_accs(self._filas_sino),
        }

    def _on_probar(self):
        d = self._construir_regla_dict()
        if not d:
            return
        hits = simular_regla_en_historial(ReglaNegocio.from_dict(d), self.memoria, limite=200)
        diag = tk.Toplevel(self)
        diag.title(f"Simulación en Historial — {d['nombre']}")
        diag.geometry("680x400")
        diag.transient(self)

        ttk.Label(
            diag,
            text=f"Coincidencias encontradas en el historial (máx. 200 recientes): {len(hits)}",
            font=("Segoe UI", 10, "bold"),
            padding=8,
        ).pack(anchor="w")

        cols = ("fecha", "proveedor", "monto", "archivo", "acciones")
        tree = ttk.Treeview(diag, columns=cols, show="headings")
        for c, tit, w in (
            ("fecha", "Fecha", 90),
            ("proveedor", "Proveedor", 150),
            ("monto", "Monto", 90),
            ("archivo", "Archivo", 150),
            ("acciones", "Acciones que aplicaría", 180),
        ):
            tree.heading(c, text=tit)
            tree.column(c, width=w)
        for h in hits:
            tree.insert("", "end", values=(
                h["fecha"],
                h["proveedor"],
                f"${h['monto']:,.2f}",
                h["archivo"],
                "; ".join(h["acciones"]),
            ))
        tree.pack(fill="both", expand=True, padx=8, pady=(0, 8))

    def _on_guardar(self):
        d = self._construir_regla_dict()
        if not d:
            return
        self.regla_guardada_id = self.memoria.guardar_regla(d)
        if self.on_guardada:
            self.on_guardada(self.regla_guardada_id)
        self.destroy()
