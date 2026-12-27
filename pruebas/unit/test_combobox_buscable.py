"""Pruebas unitarias para ComboboxBuscable (búsqueda en proveedores y artículos)."""
from pathlib import Path
import tkinter as tk
from types import SimpleNamespace

import pytest

from fudo.combobox_buscable import ComboboxBuscable, filtrar_opciones, normalizar_busqueda
from fudo.esquema import Articulo
from fudo.memoria import Memoria


def test_normalizar_y_filtrar_opciones():
    opciones = [
        "Todos",
        "Panadería San José",
        "Coca-Cola FEMSA",
        "Abuelo Francisco",
        "Lácteos del Norte",
        "Aceite de girasol 5L",
        "Harina 0000 25kg",
    ]
    assert normalizar_busqueda("  Panadería  SAN José ") == "panaderia san jose"
    assert filtrar_opciones(opciones, "") == opciones
    # Sin tildes / mayúsculas
    assert filtrar_opciones(opciones, "panaderia") == ["Panadería San José"]
    assert filtrar_opciones(opciones, "lacteos") == ["Lácteos del Norte"]
    # Múltiples palabras en cualquier orden
    assert filtrar_opciones(opciones, "harina 25") == ["Harina 0000 25kg"]
    assert filtrar_opciones(opciones, "girasol aceite") == ["Aceite de girasol 5L"]
    # Ranking: exacta primero, luego prefijo, luego subcadena
    assert filtrar_opciones(["Abuelo Francisco", "Pan Abuelo", "Abuelo"], "abuelo") == [
        "Abuelo",
        "Abuelo Francisco",
        "Pan Abuelo",
    ]
    assert filtrar_opciones(opciones, "zzzzzz") == []


def test_memoria_listar_nombres_articulos(tmp_path: Path):
    mem = Memoria(tmp_path / "memoria.db")
    mem.guardar_articulos(
        comprobante_hash="h1",
        fecha="10-12-2026",
        proveedor_id=None,
        proveedor_nombre="Distribuidora A",
        articulos=[
            Articulo(descripcion="Coca-Cola 2.25L", cantidad="6 un", importe=12000.0),
            Articulo(descripcion="Aceite girasol 5L", cantidad="2 bidon", importe=22000.0),
            Articulo(descripcion="  Coca-Cola 2.25L  ", cantidad="2 un", importe=4000.0),
            Articulo(descripcion="   ", cantidad="1 un", importe=0.0),
        ],
    )
    nombres = mem.listar_nombres_articulos()
    assert nombres == ["Aceite girasol 5L", "Coca-Cola 2.25L"]


def test_combobox_buscable_headless_tk():
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tkinter no disponible en este entorno")
    root.geometry("500x400")
    root.withdraw()

    seleccionados = []
    try:
        var = tk.StringVar(value="Todos")
        cb = ComboboxBuscable(
            root,
            textvariable=var,
            values=["Todos", "Panadería San José", "Coca-Cola FEMSA", "Abuelo Francisco"],
            permitir_nuevo=False,
            valor_vacio_default="Todos",
            width=30,
        )
        cb.pack(padx=10, pady=10)
        cb.bind("<<ComboboxSelected>>", lambda _e: seleccionados.append(cb.get()))
        root.update_idletasks()

        # Reemplazar values via __setitem__ actualiza la lista maestra
        cb["values"] = ["Todos", "Panadería San José", "Coca-Cola FEMSA", "Lácteos La Serenísima"]
        assert "Lácteos La Serenísima" in cb.get_opciones()

        # Simular escritura sin tildes -> filtra values y muestra popup
        cb.set("panaderia")
        cb._on_key_release(SimpleNamespace(keysym="a"))
        assert list(cb.cget("values")) == ["Panadería San José"]
        assert cb._popup_frame is not None and cb._listbox is not None
        assert cb._listbox.size() == 1

        # Enter elige la coincidencia única, dispara <<ComboboxSelected>> y restaura lista completa
        ret = cb._on_return()
        assert ret == "break"
        assert cb.get() == "Panadería San José"
        assert var.get() == "Panadería San José"
        assert seleccionados == ["Panadería San José"]
        assert len(cb.cget("values")) == 4

        # Modo permitiendo texto libre (permitir_nuevo=True) conserva un nombre nuevo
        cb_libre = ComboboxBuscable(
            root,
            values=["Coca-Cola FEMSA", "Panadería San José"],
            permitir_nuevo=True,
            width=30,
        )
        cb_libre.pack(padx=10, pady=10)
        cb_libre.set("Nuevo Proveedor SRL")
        cb_libre._finalizar_focus_out()
        assert cb_libre.get() == "Nuevo Proveedor SRL"

        # En modo cerrado, texto inválido al perder foco restaura la última selección válida
        cb.set("texto_inexistente")
        cb._validar_seleccion_cerrada()
        assert cb.get() == "Panadería San José"

        # En modo cerrado, vacío restaura valor_vacio_default ("Todos")
        cb.set("")
        cb._validar_seleccion_cerrada()
        assert cb.get() == "Todos"
    finally:
        root.destroy()
