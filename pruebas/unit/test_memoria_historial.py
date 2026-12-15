"""Pruebas unitarias para migración fecha_iso, historial editable, francos y reglas en Memoria."""
import sqlite3
import tempfile
from pathlib import Path

from fudo.memoria import Memoria


def test_migracion_idempotente_fecha_iso_y_ordenamiento():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "legacy.db"
        # Simular base antigua SIN fecha_iso ni nuevas tablas y con formatos de fecha mezclados
        conn = sqlite3.connect(db_path)
        conn.execute("""
            CREATE TABLE proveedores_memoria (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cuit TEXT UNIQUE,
                razon_social TEXT,
                proveedor_fudo TEXT,
                categoria_habitual TEXT,
                caja_habitual TEXT,
                medio_pago_habitual TEXT,
                ultima_actualizacion TIMESTAMP
            )""")
        conn.execute("""
            CREATE TABLE comprobantes (
                hash TEXT PRIMARY KEY, cuit TEXT, tipo TEXT, numero_norm TEXT,
                fecha TEXT, monto REAL, archivo TEXT, lote TEXT, proveedor_id INTEGER, creado TIMESTAMP
            )""")
        conn.execute("""
            CREATE TABLE articulos_historico (
                id INTEGER PRIMARY KEY AUTOINCREMENT, comprobante_hash TEXT NOT NULL,
                fecha TEXT NOT NULL, proveedor_id INTEGER, proveedor_nombre TEXT NOT NULL,
                producto_original TEXT NOT NULL, producto_normalizado TEXT NOT NULL,
                cantidad_texto TEXT, cantidad_numerica REAL, unidad_medida TEXT,
                precio_unitario REAL, importe_total REAL, tipo_comprobante TEXT,
                numero_comprobante TEXT, archivo TEXT, creado TIMESTAMP
            )""")
        conn.execute("INSERT INTO comprobantes VALUES ('h1', NULL, 'Factura B', '1-1', '05-12-2026', 1000.0, 'a.jpg', 'l1', NULL, NULL)")
        conn.execute("INSERT INTO comprobantes VALUES ('h2', NULL, 'Factura B', '1-2', '2026-12-10', 2000.0, 'b.jpg', 'l1', NULL, NULL)")
        conn.execute("""
            INSERT INTO articulos_historico (comprobante_hash, fecha, proveedor_nombre, producto_original, producto_normalizado, importe_total)
            VALUES ('h1', '05-12-2026', 'Prov A', 'Queso', 'queso', 1000.0)
        """)
        conn.execute("""
            INSERT INTO articulos_historico (comprobante_hash, fecha, proveedor_nombre, producto_original, producto_normalizado, importe_total)
            VALUES ('h2', '2026-12-10', 'Prov A', 'Queso', 'queso', 2000.0)
        """)
        conn.commit()
        conn.close()

        # Al abrir Memoria, debe migrar e indexar fecha_iso automáticamente (y ser idempotente)
        mem = Memoria(db_path)
        mem2 = Memoria(db_path)
        assert mem2.obtener_comprobante("h1")["fecha_iso"] == "2026-12-05"
        assert mem2.obtener_comprobante("h2")["fecha_iso"] == "2026-12-10"

        # Orden cronológico correcto DESC ('2026-12-10' antes que '2026-12-05', cosa que antes fallaba por '05-' < '2026')
        arts = mem.consultar_historico_producto("queso")
        assert [a.comprobante_hash for a in arts] == ["h2", "h1"]


def test_crud_calendario_excepciones_reglas_y_edicion_comprobante():
    with tempfile.TemporaryDirectory() as tmpdir:
        mem = Memoria(Path(tmpdir) / "hist.db")
        pid = mem.guardar_proveedor(
            cuit=None,
            razon_social="Panadería Diario",
            proveedor_fudo="Panadería Diario",
            categoria="Panadería",
            caja="Principal",
            medio_pago="Efectivo",
            confirmado=True,
            frecuencia_esperada="diario",
        )
        assert mem.listar_proveedores_recurrentes()[0]["id"] == pid

        mem.registrar_comprobante(
            h="h_pan_1",
            cuit=None,
            tipo="Remito",
            numero_norm="1",
            fecha="10-12-2026",
            monto=5000.0,
            archivo="pan1.jpg",
            lote="l1",
            proveedor_id=pid,
            proveedor_nombre="Panadería Diario",
        )
        mem.guardar_articulos(
            comprobante_hash="h_pan_1",
            fecha="10-12-2026",
            proveedor_id=pid,
            proveedor_nombre="Panadería Diario",
            articulos=[{"descripcion": "Pan francés", "cantidad_numerica": 5.0, "importe": 5000.0}],
        )

        # Fechas cubiertas
        cub = mem.fechas_cubiertas(desde_iso="2026-12-01", hasta_iso="2026-12-31", proveedor_id=pid)
        assert "2026-12-10" in cub
        assert cub["2026-12-10"]["monto_total"] == 5000.0

        # Editar fecha del comprobante -> debe sincronizar fecha y fecha_iso en articulos_historico
        assert mem.actualizar_comprobante("h_pan_1", fecha="11-12-2026", monto=5500.0) is True
        assert mem.obtener_comprobante("h_pan_1")["fecha_iso"] == "2026-12-11"
        arts = mem.consultar_todos_los_articulos(filtro_proveedor="Panadería Diario")
        assert arts[0].fecha == "11-12-2026"

        # Francos rotativos
        assert mem.marcar_dia_excepcion("2026-12-12", tipo="franco", nota="Lo cargó Marcos") is True
        excs = mem.listar_dias_excepcion("2026-12-01", "2026-12-31")
        assert excs["2026-12-12"]["tipo"] == "franco"
        assert mem.quitar_dia_excepcion("2026-12-12") is True
        assert mem.listar_dias_excepcion("2026-12-01", "2026-12-31") == {}

        # Reglas y configuración app
        rid = mem.guardar_regla({
            "nombre": "Test regla",
            "activa": True,
            "prioridad": 30,
            "operador_si": "AND",
            "condiciones_si": [{"campo": "articulos_texto", "operador": "contiene", "valor": "pan"}],
            "acciones_entonces": [{"tipo": "asignar_proveedor", "valor": "Panadería Diario"}],
        })
        assert len(mem.listar_reglas(solo_activas=True)) == 1
        assert mem.toggle_regla(rid, False) is True
        assert mem.listar_reglas(solo_activas=True) == []
        mem.guardar_config_app("max_dias_antiguedad", 15)
        assert mem.cargar_parametros_operativos()["max_dias_antiguedad"] == 15

        # Eliminar comprobante también borra sus artículos
        assert mem.eliminar_comprobante("h_pan_1") is True
        assert mem.consultar_todos_los_articulos(filtro_proveedor="Panadería Diario") == []
