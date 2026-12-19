"""Vista 'Conexión Fudo API' para configurar credenciales, modo Mock/Demo y probar conexión."""
from pathlib import Path
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable, Optional

from .fudo_api import (
    ClienteFudoAPI,
    ResultadoConexionFudo,
    actualizar_env_fudo,
    enmascarar_clave,
)


class TabConfigFudo(ttk.Frame):
    """Panel seguro de configuración y diagnóstico de la API pública de Fudo POS."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        base_dir: Path,
        fudo_api: ClienteFudoAPI,
        on_config_cambiada: Optional[Callable[[], None]] = None,
        on_sincronizar_ahora: Optional[Callable[[], None]] = None,
    ):
        super().__init__(parent)
        self.base_dir = Path(base_dir)
        self.env_path = self.base_dir / ".env"
        self.fudo_api = fudo_api
        self.on_config_cambiada = on_config_cambiada
        self.on_sincronizar_ahora = on_sincronizar_ahora
        self._probando = False

        self._construir_ui()
        self.refrescar_estado()

    def _construir_ui(self):
        cont = ttk.Frame(self, padding=16)
        cont.pack(fill="both", expand=True)

        # Estado actual
        card_est = ttk.LabelFrame(cont, text=" Estado de Integración con Fudo POS ", padding=12)
        card_est.pack(fill="x", pady=(0, 12))

        self.lbl_estado = tk.Label(
            card_est,
            text="Estado: verificando...",
            font=("Segoe UI", 10, "bold"),
            fg="#1B4F72",
            bg="#F8F9F9",
            anchor="w",
        )
        self.lbl_estado.pack(fill="x", pady=(0, 4))

        self.lbl_detalle_estado = tk.Label(
            card_est,
            text="",
            font=("Segoe UI", 9),
            fg="#566573",
            bg="#F8F9F9",
            anchor="w",
            justify="left",
            wraplength=760,
        )
        self.lbl_detalle_estado.pack(fill="x")

        # Credenciales
        card_cfg = ttk.LabelFrame(cont, text=" Credenciales y Modo de Operación (.env) ", padding=14)
        card_cfg.pack(fill="x", pady=(0, 12))

        self.var_mock = tk.BooleanVar(value=self.fudo_api.mock_mode)
        ttk.Checkbutton(
            card_cfg,
            text="Activar Modo Mock / Demo offline (simula ingredientes, productos y PATCH sin tocar Fudo real)",
            variable=self.var_mock,
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))

        ttk.Label(card_cfg, text="FUDO_API_KEY:").grid(row=1, column=0, sticky="w", pady=5)
        self.var_key_nueva = tk.StringVar()
        ttk.Entry(card_cfg, textvariable=self.var_key_nueva, show="•", width=40).grid(
            row=1, column=1, sticky="ew", padx=8, pady=5
        )
        self.lbl_key_estado = ttk.Label(card_cfg, text="", foreground="#566573")
        self.lbl_key_estado.grid(row=1, column=2, sticky="w", padx=4)

        ttk.Label(card_cfg, text="FUDO_API_SECRET:").grid(row=2, column=0, sticky="w", pady=5)
        self.var_secret_nueva = tk.StringVar()
        ttk.Entry(card_cfg, textvariable=self.var_secret_nueva, show="•", width=40).grid(
            row=2, column=1, sticky="ew", padx=8, pady=5
        )
        self.lbl_secret_estado = ttk.Label(card_cfg, text="", foreground="#566573")
        self.lbl_secret_estado.grid(row=2, column=2, sticky="w", padx=4)

        ttk.Label(card_cfg, text="FUDO_AUTH_URL:").grid(row=3, column=0, sticky="w", pady=5)
        self.var_auth_url = tk.StringVar(value=self.fudo_api.auth_url)
        ttk.Entry(card_cfg, textvariable=self.var_auth_url, width=40).grid(
            row=3, column=1, sticky="ew", padx=8, pady=5
        )

        ttk.Label(card_cfg, text="FUDO_API_URL:").grid(row=4, column=0, sticky="w", pady=5)
        self.var_api_url = tk.StringVar(value=self.fudo_api.api_url)
        ttk.Entry(card_cfg, textvariable=self.var_api_url, width=40).grid(
            row=4, column=1, sticky="ew", padx=8, pady=5
        )

        ttk.Label(
            card_cfg,
            text=(
                "Seguridad: dejá API Key / Secret en blanco para conservar las ya guardadas en '.env'. "
                "Nunca se muestran ni se incluyen en reportes o actualizaciones."
            ),
            foreground="#7F8C8D",
            wraplength=760,
        ).grid(row=5, column=0, columnspan=3, sticky="w", pady=(8, 4))

        card_cfg.columnconfigure(1, weight=1)

        # Acciones
        btns = ttk.Frame(cont)
        btns.pack(fill="x", pady=(4, 12))

        ttk.Button(btns, text="💾 Guardar Configuración", style="Primary.TButton", command=self._guardar).pack(
            side="left", padx=(0, 8)
        )
        self.btn_probar = ttk.Button(
            btns, text="🔌 Probar Conexión", style="Action.TButton", command=self._probar_conexion_async
        )
        self.btn_probar.pack(side="left", padx=4)
        ttk.Button(
            btns,
            text="↻ Sincronizar Inventario Ahora",
            style="Action.TButton",
            command=self._on_sync_click,
        ).pack(side="left", padx=4)

        # Nota informativa
        info = ttk.LabelFrame(cont, text=" Requisitos en tu cuenta Fudo ", padding=10)
        info.pack(fill="x")
        ttk.Label(
            info,
            text=(
                "• En Fudo Pro: Administración → Aplicaciones Externas → API Pública General.\n"
                "• Para pruebas locales offline sin tocar datos reales, activá el Modo Mock o apuntá "
                "las URLs a tu servidor mock local (ej. http://127.0.0.1:3999/api).\n"
                "• Si tu clave solo tiene permisos de lectura, el módulo de Stock permitirá exportar "
                "automáticamente los ajustes en CSV/Excel."
            ),
            justify="left",
            foreground="#2C3E50",
        ).pack(anchor="w")

    def refrescar_estado(self):
        self.lbl_key_estado.configure(text=enmascarar_clave(self.fudo_api.api_key))
        self.lbl_secret_estado.configure(text=enmascarar_clave(self.fudo_api.api_secret))
        if self.fudo_api.mock_mode:
            self.lbl_estado.configure(text="Estado: 🧪 Modo Mock / Demo Offline activo", fg="#7D6608")
            self.lbl_detalle_estado.configure(
                text="Las lecturas y actualizaciones PATCH se simulan localmente con un catálogo de ejemplo."
            )
        elif self.fudo_api.tiene_credenciales:
            self.lbl_estado.configure(text="Estado: 🔑 Credenciales configuradas", fg="#1E8449")
            self.lbl_detalle_estado.configure(
                text=f"API: {self.fudo_api.api_url} — Usá 'Probar Conexión' para validar el token JWT."
            )
        else:
            self.lbl_estado.configure(text="Estado: ⚠ Sin credenciales de Fudo API", fg="#C0392B")
            self.lbl_detalle_estado.configure(
                text="Ingresá FUDO_API_KEY y FUDO_API_SECRET o activá el Modo Mock para probar el módulo."
            )

    def _guardar(self):
        key_in = self.var_key_nueva.get().strip()
        sec_in = self.var_secret_nueva.get().strip()
        auth_url = self.var_auth_url.get().strip() or "https://auth.fu.do/api"
        api_url = (self.var_api_url.get().strip() or "https://api.fu.do/v1alpha1").rstrip("/")
        mock_flag = bool(self.var_mock.get())

        updates = {
            "FUDO_AUTH_URL": auth_url,
            "FUDO_API_URL": api_url,
            "FUDO_MOCK_MODE": "true" if mock_flag else "false",
            "FUDO_API_KEY": key_in if key_in else None,
            "FUDO_API_SECRET": sec_in if sec_in else None,
        }
        try:
            actualizar_env_fudo(self.env_path, updates)
        except Exception as exc:
            messagebox.showerror("Error al guardar .env", str(exc), parent=self)
            return

        self.fudo_api.actualizar_config(
            api_key=key_in if key_in else None,
            api_secret=sec_in if sec_in else None,
            auth_url=auth_url,
            api_url=api_url,
            mock_mode=mock_flag,
        )
        self.var_key_nueva.set("")
        self.var_secret_nueva.set("")
        self.refrescar_estado()
        if self.on_config_cambiada:
            self.on_config_cambiada()
        messagebox.showinfo("Configuración guardada", "Los parámetros de Fudo API se guardaron en .env.", parent=self)

    def _probar_conexion_async(self):
        if self._probando:
            return
        self._probando = True
        self.btn_probar.configure(state="disabled")
        self.lbl_estado.configure(text="Estado: probando conexión...", fg="#1B4F72")

        def _worker():
            res = self.fudo_api.probar_conexion()
            self.after(0, lambda: self._on_resultado_prueba(res))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_resultado_prueba(self, res: ResultadoConexionFudo):
        self._probando = False
        self.btn_probar.configure(state="normal")
        if res.ok:
            color = "#7D6608" if res.modo == "mock" else "#1E8449"
            etiq = "🧪 Modo Mock operativo" if res.modo == "mock" else "🟢 Conectado a Fudo API"
            self.lbl_estado.configure(text=f"Estado: {etiq}", fg=color)
        else:
            self.lbl_estado.configure(text="Estado: 🔴 Error de conexión", fg="#C0392B")
        self.lbl_detalle_estado.configure(text=res.mensaje)
        if self.on_config_cambiada:
            self.on_config_cambiada()

    def _on_sync_click(self):
        if self.on_sincronizar_ahora:
            self.on_sincronizar_ahora()
