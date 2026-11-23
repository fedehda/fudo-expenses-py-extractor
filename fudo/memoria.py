"""Memoria persistente (SQLite): proveedores, señales de huella, comprobantes y pendientes."""
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .huella import Senales
from .precios import (
    ItemHistorico,
    ResumenProducto,
    calcular_resumen_producto,
    inferir_precio_unitario,
    normalizar_producto,
)
from .validaciones import cuit_valido, normalizar_texto, solo_digitos


class Memoria:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self._init()

    @contextmanager
    def _conn(self):
        c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        try:
            with c:
                yield c
        finally:
            c.close()

    def _init(self):
        with self._conn() as c:
            # Tabla original (v1): se conserva tal cual para no perder datos
            c.execute("""
                CREATE TABLE IF NOT EXISTS proveedores_memoria (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    cuit TEXT UNIQUE,
                    razon_social TEXT,
                    proveedor_fudo TEXT,
                    categoria_habitual TEXT,
                    caja_habitual TEXT,
                    medio_pago_habitual TEXT,
                    ultima_actualizacion TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )""")
            columnas = {r["name"] for r in c.execute("PRAGMA table_info(proveedores_memoria)")}
            if "confirmado" not in columnas:
                c.execute("ALTER TABLE proveedores_memoria ADD COLUMN confirmado INTEGER DEFAULT 0")
            c.execute("""
                CREATE TABLE IF NOT EXISTS senales_proveedor (
                    proveedor_id INTEGER NOT NULL,
                    tipo TEXT NOT NULL,
                    valor TEXT NOT NULL,
                    veces INTEGER DEFAULT 1,
                    ultima TIMESTAMP,
                    UNIQUE(proveedor_id, tipo, valor)
                )""")
            c.execute("""
                CREATE TABLE IF NOT EXISTS comprobantes (
                    hash TEXT PRIMARY KEY,
                    cuit TEXT,
                    tipo TEXT,
                    numero_norm TEXT,
                    fecha TEXT,
                    monto REAL,
                    archivo TEXT,
                    lote TEXT,
                    proveedor_id INTEGER,
                    creado TIMESTAMP
                )""")
            cols_comp = {r["name"] for r in c.execute("PRAGMA table_info(comprobantes)")}
            if "saldo_anterior" not in cols_comp:
                c.execute("ALTER TABLE comprobantes ADD COLUMN saldo_anterior REAL")
            if "saldo_actual" not in cols_comp:
                c.execute("ALTER TABLE comprobantes ADD COLUMN saldo_actual REAL")
            if "subtotal_neto" not in cols_comp:
                c.execute("ALTER TABLE comprobantes ADD COLUMN subtotal_neto REAL")
            if "impuestos_total" not in cols_comp:
                c.execute("ALTER TABLE comprobantes ADD COLUMN impuestos_total REAL")
            if "impuestos_detalle" not in cols_comp:
                c.execute("ALTER TABLE comprobantes ADD COLUMN impuestos_detalle TEXT")
            c.execute("CREATE INDEX IF NOT EXISTS idx_comp_fiscal ON comprobantes(cuit, tipo, numero_norm)")
            c.execute("""
                CREATE TABLE IF NOT EXISTS pendientes (
                    hash TEXT PRIMARY KEY,
                    archivo TEXT,
                    intentos INTEGER DEFAULT 0,
                    ultimo_error TEXT,
                    actualizado TIMESTAMP
                )""")
            c.execute("""
                CREATE TABLE IF NOT EXISTS articulos_historico (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    comprobante_hash TEXT NOT NULL,
                    fecha TEXT NOT NULL,
                    proveedor_id INTEGER,
                    proveedor_nombre TEXT NOT NULL,
                    producto_original TEXT NOT NULL,
                    producto_normalizado TEXT NOT NULL,
                    cantidad_texto TEXT,
                    cantidad_numerica REAL,
                    unidad_medida TEXT,
                    precio_unitario REAL,
                    importe_total REAL,
                    tipo_comprobante TEXT,
                    numero_comprobante TEXT,
                    archivo TEXT,
                    creado TIMESTAMP
                )""")
            cols_art = {r["name"] for r in c.execute("PRAGMA table_info(articulos_historico)")}
            if "impuestos" not in cols_art:
                c.execute("ALTER TABLE articulos_historico ADD COLUMN impuestos REAL DEFAULT 0")
            c.execute("CREATE INDEX IF NOT EXISTS idx_art_prod_norm ON articulos_historico(producto_normalizado)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_art_prov ON articulos_historico(proveedor_nombre)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_art_fecha ON articulos_historico(fecha)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_art_hash ON articulos_historico(comprobante_hash)")

    # ------------------------------------------------------------------ proveedores
    def obtener(self, pid: int) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            r = c.execute("SELECT * FROM proveedores_memoria WHERE id = ?", (pid,)).fetchone()
            return dict(r) if r else None

    def buscar_por_cuit(self, cuit: Optional[str]) -> Optional[Dict[str, Any]]:
        d = solo_digitos(cuit)
        if len(d) != 11:
            return None
        with self._conn() as c:
            r = c.execute("SELECT * FROM proveedores_memoria WHERE cuit = ?", (d,)).fetchone()
            return dict(r) if r else None

    def buscar_por_nombre(self, nombre: Optional[str]) -> Optional[Dict[str, Any]]:
        objetivo = normalizar_texto(nombre)
        if len(objetivo) < 3:
            return None
        with self._conn() as c:
            for r in c.execute("SELECT * FROM proveedores_memoria ORDER BY confirmado DESC, id"):
                if objetivo in (normalizar_texto(r["proveedor_fudo"]), normalizar_texto(r["razon_social"])):
                    return dict(r)
        return None

    def guardar_proveedor(self, *, cuit: Optional[str], razon_social: Optional[str], proveedor_fudo: Optional[str],
                          categoria: Optional[str], caja: Optional[str], medio_pago: Optional[str],
                          confirmado: bool = False, pid: Optional[int] = None) -> Optional[int]:
        """Crea o actualiza un proveedor. Si confirmado=True (viene de --aprender) pisa los habituales."""
        d = solo_digitos(cuit)
        d = d if cuit_valido(d) else None
        ahora = datetime.now().isoformat(timespec="seconds")
        existente = (self.obtener(pid) if pid else None) or (self.buscar_por_cuit(d) if d else None) \
            or self.buscar_por_nombre(proveedor_fudo) or self.buscar_por_nombre(razon_social)
        with self._conn() as c:
            if existente:
                if confirmado:
                    c.execute("""UPDATE proveedores_memoria SET
                        cuit = COALESCE(?, cuit), razon_social = COALESCE(?, razon_social),
                        proveedor_fudo = COALESCE(?, proveedor_fudo), categoria_habitual = COALESCE(?, categoria_habitual),
                        caja_habitual = COALESCE(?, caja_habitual), medio_pago_habitual = COALESCE(?, medio_pago_habitual),
                        confirmado = 1, ultima_actualizacion = ? WHERE id = ?""",
                              (d, razon_social, proveedor_fudo, categoria, caja, medio_pago, ahora, existente["id"]))
                else:
                    c.execute("""UPDATE proveedores_memoria SET
                        cuit = COALESCE(cuit, ?), razon_social = COALESCE(razon_social, ?),
                        proveedor_fudo = COALESCE(proveedor_fudo, ?), categoria_habitual = COALESCE(categoria_habitual, ?),
                        caja_habitual = COALESCE(caja_habitual, ?), medio_pago_habitual = COALESCE(medio_pago_habitual, ?),
                        ultima_actualizacion = ? WHERE id = ?""",
                              (d, razon_social, proveedor_fudo, categoria, caja, medio_pago, ahora, existente["id"]))
                return existente["id"]
            if not (d or proveedor_fudo or razon_social):
                return None
            cur = c.execute("""INSERT INTO proveedores_memoria
                (cuit, razon_social, proveedor_fudo, categoria_habitual, caja_habitual, medio_pago_habitual, confirmado, ultima_actualizacion)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                            (d, razon_social, proveedor_fudo, categoria, caja, medio_pago, int(confirmado), ahora))
            return cur.lastrowid

    # ------------------------------------------------------------------ señales
    def agregar_senales(self, pid: int, senales: Senales):
        if not pid or not senales:
            return
        ahora = datetime.now().isoformat(timespec="seconds")
        with self._conn() as c:
            for tipo, valores in senales.items():
                for v in valores:
                    c.execute("""INSERT INTO senales_proveedor (proveedor_id, tipo, valor, veces, ultima)
                                 VALUES (?, ?, ?, 1, ?)
                                 ON CONFLICT(proveedor_id, tipo, valor) DO UPDATE SET veces = veces + 1, ultima = excluded.ultima""",
                              (pid, tipo, v, ahora))

    def todas_las_senales(self) -> Dict[int, Tuple[str, Senales]]:
        res: Dict[int, Tuple[str, Senales]] = {}
        with self._conn() as c:
            nombres = {r["id"]: (r["proveedor_fudo"] or r["razon_social"] or f"Proveedor #{r['id']}", r["cuit"])
                       for r in c.execute("SELECT id, proveedor_fudo, razon_social, cuit FROM proveedores_memoria")}
            for pid, (nombre, cuit) in nombres.items():
                res[pid] = (nombre, {"cuit": {cuit}} if cuit else {})
            for r in c.execute("SELECT proveedor_id, tipo, valor FROM senales_proveedor"):
                if r["proveedor_id"] in res:
                    res[r["proveedor_id"]][1].setdefault(r["tipo"], set()).add(r["valor"])
        return {pid: v for pid, v in res.items() if v[1]}

    def listar_proveedores_memoria(self) -> List[Dict[str, Any]]:
        """Lista todos los proveedores registrados en la memoria SQLite con conteo de señales."""
        with self._conn() as c:
            rows = c.execute("""
                SELECT p.*,
                       (SELECT COUNT(*) FROM senales_proveedor s WHERE s.proveedor_id = p.id) as cant_senales,
                       (SELECT COUNT(*) FROM comprobantes comp WHERE comp.proveedor_id = p.id) as cant_comprobantes
                FROM proveedores_memoria p
                ORDER BY p.confirmado DESC, p.proveedor_fudo ASC, p.razon_social ASC
            """).fetchall()
            return [dict(r) for r in rows]

    def listar_nombres_proveedores(self) -> List[str]:
        """Devuelve todos los nombres de proveedores conocidos en memoria SQLite."""
        nombres = set()
        with self._conn() as c:
            rows = c.execute("SELECT proveedor_fudo, razon_social FROM proveedores_memoria").fetchall()
            for r in rows:
                for col in ("proveedor_fudo", "razon_social"):
                    val = (r[col] or "").strip()
                    if val and val not in ("Sin identificar", "Proveedor No Identificado"):
                        nombres.add(val)
        return sorted(nombres, key=str.lower)

    def consultar_senales_proveedor(self, pid: int) -> List[Dict[str, Any]]:
        """Devuelve la lista detallada de señales aprendidas para un proveedor."""
        with self._conn() as c:
            rows = c.execute("""
                SELECT tipo, valor, veces, ultima
                FROM senales_proveedor
                WHERE proveedor_id = ?
                ORDER BY tipo ASC, veces DESC, valor ASC
            """, (pid,)).fetchall()
            return [dict(r) for r in rows]

    def guardar_senal_manual(self, pid: int, tipo: str, valor: str) -> bool:
        """Agrega o refuerza manualmente una señal clave para un proveedor."""
        tipo_clean = tipo.strip().lower()
        val_clean = valor.strip().lower()
        if not pid or not tipo_clean or not val_clean:
            return False
        ahora = datetime.now().isoformat(timespec="seconds")
        with self._conn() as c:
            c.execute("""INSERT INTO senales_proveedor (proveedor_id, tipo, valor, veces, ultima)
                         VALUES (?, ?, ?, 5, ?)
                         ON CONFLICT(proveedor_id, tipo, valor) DO UPDATE SET veces = veces + 3, ultima = excluded.ultima""",
                      (pid, tipo_clean, val_clean, ahora))
            return True

    def eliminar_senal(self, pid: int, tipo: str, valor: str) -> bool:
        """Elimina una señal incorrecta o ruidosa de un proveedor."""
        with self._conn() as c:
            c.execute("DELETE FROM senales_proveedor WHERE proveedor_id = ? AND tipo = ? AND valor = ?",
                      (pid, tipo, valor))
            return True

    # ------------------------------------------------------------------ comprobantes / duplicados
    def hash_procesado(self, h: str) -> Optional[str]:
        with self._conn() as c:
            r = c.execute("SELECT archivo FROM comprobantes WHERE hash = ?", (h,)).fetchone()
            return r["archivo"] if r else None

    def duplicado_fiscal(self, cuit: Optional[str], tipo: Optional[str], numero_norm: str) -> Optional[str]:
        d = solo_digitos(cuit)
        if len(d) != 11 or not numero_norm or "-" not in numero_norm:
            return None
        with self._conn() as c:
            r = c.execute("SELECT archivo FROM comprobantes WHERE cuit = ? AND tipo = ? AND numero_norm = ?",
                          (d, tipo, numero_norm)).fetchone()
            return r["archivo"] if r else None

    def actualizar_archivo_comprobante(self, h: str, nuevo_archivo: str) -> bool:
        """Actualiza el nombre de archivo cuando el comprobante es archivado o renombrado."""
        if not h or not nuevo_archivo:
            return False
        with self._conn() as c:
            res = c.execute("UPDATE comprobantes SET archivo = ? WHERE hash = ?", (nuevo_archivo, h))
            return res.rowcount > 0

    def obtener_comprobante(self, h: str) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            r = c.execute("SELECT * FROM comprobantes WHERE hash = ?", (h,)).fetchone()
            return dict(r) if r else None

    def registrar_comprobante(self, *, h: str, cuit: Optional[str], tipo: Optional[str], numero_norm: str,
                              fecha: Optional[str], monto: Optional[float], archivo: str, lote: str,
                              proveedor_id: Optional[int],
                              saldo_anterior: Optional[float] = None,
                              saldo_actual: Optional[float] = None,
                              subtotal_neto: Optional[float] = None,
                              impuestos_total: Optional[float] = None,
                              impuestos_detalle: Optional[str] = None):
        d = solo_digitos(cuit)
        with self._conn() as c:
            c.execute("""INSERT OR REPLACE INTO comprobantes
                (hash, cuit, tipo, numero_norm, fecha, monto, archivo, lote, proveedor_id, creado,
                 saldo_anterior, saldo_actual, subtotal_neto, impuestos_total, impuestos_detalle)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                      (h, d if len(d) == 11 else None, tipo, numero_norm, fecha, monto, archivo, lote,
                       proveedor_id, datetime.now().isoformat(timespec="seconds"),
                       saldo_anterior, saldo_actual, subtotal_neto, impuestos_total, impuestos_detalle))
            c.execute("DELETE FROM pendientes WHERE hash = ?", (h,))

    # ------------------------------------------------------------------ cola de pendientes
    def marcar_pendiente(self, h: str, archivo: str, error: str) -> int:
        with self._conn() as c:
            c.execute("""INSERT INTO pendientes (hash, archivo, intentos, ultimo_error, actualizado)
                         VALUES (?, ?, 1, ?, ?)
                         ON CONFLICT(hash) DO UPDATE SET intentos = intentos + 1, ultimo_error = excluded.ultimo_error,
                         archivo = excluded.archivo, actualizado = excluded.actualizado""",
                      (h, archivo, error[:300], datetime.now().isoformat(timespec="seconds")))
            return c.execute("SELECT intentos FROM pendientes WHERE hash = ?", (h,)).fetchone()["intentos"]

    def es_pendiente(self, h: str) -> bool:
        with self._conn() as c:
            return c.execute("SELECT 1 FROM pendientes WHERE hash = ?", (h,)).fetchone() is not None

    # ------------------------------------------------------------------ articulos y precios
    def guardar_articulos(self, *, comprobante_hash: str, fecha: str, proveedor_id: Optional[int],
                          proveedor_nombre: str, articulos: List[Any],
                          tipo_comprobante: Optional[str] = None,
                          numero_comprobante: Optional[str] = None,
                          archivo: Optional[str] = None) -> int:
        if not articulos or not comprobante_hash:
            return 0
        with self._conn() as c:
            c.execute("DELETE FROM articulos_historico WHERE comprobante_hash = ?", (comprobante_hash,))
            guardados = 0
            ahora = datetime.now().isoformat(timespec="seconds")
            for art in articulos:
                if isinstance(art, dict):
                    desc = art.get("descripcion", "") or ""
                    cant_txt = art.get("cantidad")
                    cant_num = art.get("cantidad_numerica")
                    unidad = art.get("unidad_medida")
                    p_unit = art.get("precio_unitario")
                    imp = art.get("importe")
                    imp_trib = art.get("impuestos")
                else:
                    desc = getattr(art, "descripcion", "") or ""
                    cant_txt = getattr(art, "cantidad", None)
                    cant_num = getattr(art, "cantidad_numerica", None)
                    unidad = getattr(art, "unidad_medida", None)
                    p_unit = getattr(art, "precio_unitario", None)
                    imp = getattr(art, "importe", None)
                    imp_trib = getattr(art, "impuestos", None)

                if not desc.strip():
                    continue
                prod_norm = normalizar_producto(desc)
                p_unit_final = inferir_precio_unitario(imp, cant_num, p_unit)
                imp_trib_val = round(float(imp_trib or 0.0), 2)

                c.execute("""
                    INSERT INTO articulos_historico (
                        comprobante_hash, fecha, proveedor_id, proveedor_nombre,
                        producto_original, producto_normalizado, cantidad_texto,
                        cantidad_numerica, unidad_medida, precio_unitario,
                        importe_total, impuestos, tipo_comprobante, numero_comprobante,
                        archivo, creado
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    comprobante_hash, fecha, proveedor_id, proveedor_nombre or "Sin identificar",
                    desc.strip(), prod_norm, cant_txt, cant_num, unidad,
                    p_unit_final, imp, imp_trib_val, tipo_comprobante, numero_comprobante,
                    archivo, ahora
                ))
                guardados += 1
            return guardados

    def actualizar_proveedor_en_articulos(self, *,
                                          archivo: Optional[str] = None,
                                          numero_comprobante: Optional[str] = None,
                                          comprobante_hash: Optional[str] = None,
                                          proveedor_nombre: str,
                                          proveedor_id: Optional[int] = None) -> int:
        """Actualiza el nombre y/o ID de proveedor en las compras históricas asociadas a un archivo o factura."""
        if not proveedor_nombre or proveedor_nombre.strip() in ("", "Sin identificar", "Proveedor No Identificado"):
            return 0
        condiciones = []
        vals = []
        if archivo and str(archivo).strip():
            condiciones.append("archivo = ?")
            vals.append(str(archivo).strip())
        if numero_comprobante and str(numero_comprobante).strip():
            condiciones.append("numero_comprobante = ?")
            vals.append(str(numero_comprobante).strip())
        if comprobante_hash and str(comprobante_hash).strip():
            condiciones.append("comprobante_hash = ?")
            vals.append(str(comprobante_hash).strip())

        if not condiciones:
            return 0

        where_clause = " OR ".join(condiciones)
        params = [proveedor_nombre.strip(), proveedor_id] + vals
        with self._conn() as c:
            cur = c.execute(f"""
                UPDATE articulos_historico
                SET proveedor_nombre = ?, proveedor_id = coalesce(?, proveedor_id)
                WHERE {where_clause}
            """, params)
            return cur.rowcount

    def existen_articulos_para_comprobante(self, *, archivo: Optional[str] = None,
                                           numero_comprobante: Optional[str] = None) -> bool:
        """Verifica si ya existen líneas registradas en el histórico para este comprobante."""
        condiciones = []
        params = []
        if archivo and str(archivo).strip():
            condiciones.append("archivo = ?")
            params.append(str(archivo).strip())
        if numero_comprobante and str(numero_comprobante).strip():
            condiciones.append("numero_comprobante = ?")
            params.append(str(numero_comprobante).strip())
        if not condiciones:
            return False
        with self._conn() as c:
            r = c.execute(f"SELECT 1 FROM articulos_historico WHERE {' OR '.join(condiciones)} LIMIT 1", params).fetchone()
            return r is not None

    def actualizar_articulo_historico(self, articulo_id: int, *,
                                      producto_original: Optional[str] = None,
                                      cantidad_texto: Optional[str] = None,
                                      cantidad_numerica: Optional[float] = None,
                                      unidad_medida: Optional[str] = None,
                                      precio_unitario: Optional[float] = None,
                                      importe_total: Optional[float] = None,
                                      impuestos: Optional[float] = None,
                                      proveedor_nombre: Optional[str] = None,
                                      fecha: Optional[str] = None) -> bool:
        """Actualiza puntualmente los datos de una compra histórica ya indexada."""
        from .precios import inferir_precio_unitario, normalizar_producto
        with self._conn() as c:
            row = c.execute("SELECT * FROM articulos_historico WHERE id = ?", (articulo_id,)).fetchone()
            if not row:
                return False

            orig = producto_original if producto_original is not None else row["producto_original"]
            prod_norm = normalizar_producto(orig)
            cant_t = cantidad_texto if cantidad_texto is not None else row["cantidad_texto"]
            cant_n = cantidad_numerica if cantidad_numerica is not None else row["cantidad_numerica"]
            unid = unidad_medida if unidad_medida is not None else row["unidad_medida"]
            imp = importe_total if importe_total is not None else row["importe_total"]
            imp_trib = impuestos if impuestos is not None else (row["impuestos"] if "impuestos" in row.keys() else 0.0)
            p_unit = precio_unitario if precio_unitario is not None else row["precio_unitario"]
            p_unit_final = inferir_precio_unitario(imp, cant_n, p_unit)
            prov = proveedor_nombre if proveedor_nombre is not None else row["proveedor_nombre"]
            fec = fecha if fecha is not None else row["fecha"]

            c.execute("""
                UPDATE articulos_historico
                SET producto_original = ?,
                    producto_normalizado = ?,
                    cantidad_texto = ?,
                    cantidad_numerica = ?,
                    unidad_medida = ?,
                    precio_unitario = ?,
                    importe_total = ?,
                    impuestos = ?,
                    proveedor_nombre = ?,
                    fecha = ?
                WHERE id = ?
            """, (orig, prod_norm, cant_t, cant_n, unid, p_unit_final, imp, imp_trib, prov, fec, articulo_id))
            return True

    def eliminar_articulo_historico(self, articulo_id: int) -> bool:
        """Elimina una compra o ítem histórico por su ID."""
        with self._conn() as c:
            cur = c.execute("DELETE FROM articulos_historico WHERE id = ?", (articulo_id,))
            return cur.rowcount > 0

    def reemplazar_articulos_comprobante(self, *,
                                         numero_comprobante: Optional[str] = None,
                                         archivo: Optional[str] = None,
                                         comprobante_hash: Optional[str] = None,
                                         fecha: str,
                                         proveedor_id: Optional[int],
                                         proveedor_nombre: str,
                                         articulos: List[Any],
                                         tipo_comprobante: Optional[str] = None) -> int:
        """Elimina los artículos anteriores de un comprobante y guarda la nueva lista corregida."""
        if not articulos:
            return 0
        condiciones = []
        params = []
        if comprobante_hash and str(comprobante_hash).strip():
            condiciones.append("comprobante_hash = ?")
            params.append(str(comprobante_hash).strip())
        if numero_comprobante and str(numero_comprobante).strip():
            condiciones.append("numero_comprobante = ?")
            params.append(str(numero_comprobante).strip())
        if archivo and str(archivo).strip():
            condiciones.append("archivo = ?")
            params.append(str(archivo).strip())

        if not condiciones:
            return 0

        with self._conn() as c:
            c.execute(f"DELETE FROM articulos_historico WHERE {' OR '.join(condiciones)}", params)

        h_destino = comprobante_hash or (f"manual_{datetime.now().strftime('%Y%m%d%H%M%S')}")
        return self.guardar_articulos(
            comprobante_hash=h_destino,
            fecha=fecha,
            proveedor_id=proveedor_id,
            proveedor_nombre=proveedor_nombre,
            articulos=articulos,
            tipo_comprobante=tipo_comprobante,
            numero_comprobante=numero_comprobante,
            archivo=archivo
        )

    def consultar_todos_los_articulos(self, filtro_texto: Optional[str] = None,
                                      filtro_proveedor: Optional[str] = None,
                                      limite: int = 5000) -> List[ItemHistorico]:
        query = "SELECT * FROM articulos_historico WHERE 1=1"
        params = []
        if filtro_texto and filtro_texto.strip():
            query += " AND (producto_normalizado LIKE ? OR producto_original LIKE ?)"
            patron = f"%{normalizar_producto(filtro_texto)}%"
            params.extend([patron, f"%{filtro_texto.strip()}%"])
        if filtro_proveedor and filtro_proveedor.strip() and filtro_proveedor != "Todos":
            query += " AND proveedor_nombre = ?"
            params.append(filtro_proveedor.strip())
        query += " ORDER BY fecha DESC, id DESC LIMIT ?"
        params.append(limite)

        with self._conn() as c:
            rows = c.execute(query, params).fetchall()
            return [
                ItemHistorico(
                    id=r["id"],
                    comprobante_hash=r["comprobante_hash"],
                    fecha=r["fecha"],
                    proveedor_id=r["proveedor_id"],
                    proveedor_nombre=r["proveedor_nombre"],
                    producto_original=r["producto_original"],
                    producto_normalizado=r["producto_normalizado"],
                    cantidad_texto=r["cantidad_texto"],
                    cantidad_numerica=r["cantidad_numerica"],
                    unidad_medida=r["unidad_medida"],
                    precio_unitario=r["precio_unitario"],
                    importe_total=r["importe_total"],
                    tipo_comprobante=r["tipo_comprobante"],
                    numero_comprobante=r["numero_comprobante"],
                    archivo=r["archivo"],
                    impuestos=r["impuestos"] if "impuestos" in r.keys() else 0.0,
                ) for r in rows
            ]

    def consultar_resumen_productos(self, filtro_texto: Optional[str] = None,
                                    filtro_proveedor: Optional[str] = None) -> List[ResumenProducto]:
        items = self.consultar_todos_los_articulos(filtro_texto=filtro_texto,
                                                   filtro_proveedor=filtro_proveedor,
                                                   limite=10000)
        grupos: Dict[str, List[ItemHistorico]] = {}
        for it in items:
            grupos.setdefault(it.producto_normalizado, []).append(it)

        resumenes: List[ResumenProducto] = []
        for prod_norm, lista in grupos.items():
            res = calcular_resumen_producto(lista)
            if res:
                resumenes.append(res)

        resumenes.sort(key=lambda x: x.nombre_mostrar.lower())
        return resumenes

    def consultar_historico_producto(self, producto_normalizado: str) -> List[ItemHistorico]:
        with self._conn() as c:
            rows = c.execute("""
                SELECT * FROM articulos_historico
                WHERE producto_normalizado = ?
                ORDER BY fecha DESC, id DESC
            """, (producto_normalizado,)).fetchall()
            return [
                ItemHistorico(
                    id=r["id"],
                    comprobante_hash=r["comprobante_hash"],
                    fecha=r["fecha"],
                    proveedor_id=r["proveedor_id"],
                    proveedor_nombre=r["proveedor_nombre"],
                    producto_original=r["producto_original"],
                    producto_normalizado=r["producto_normalizado"],
                    cantidad_texto=r["cantidad_texto"],
                    cantidad_numerica=r["cantidad_numerica"],
                    unidad_medida=r["unidad_medida"],
                    precio_unitario=r["precio_unitario"],
                    importe_total=r["importe_total"],
                    tipo_comprobante=r["tipo_comprobante"],
                    numero_comprobante=r["numero_comprobante"],
                    archivo=r["archivo"],
                    impuestos=r["impuestos"] if "impuestos" in r.keys() else 0.0,
                ) for r in rows
            ]

    def consultar_alertas_aumento(self, umbral_pct: float = 10.0) -> List[ResumenProducto]:
        resumenes = self.consultar_resumen_productos()
        return [r for r in resumenes if r.variacion_pct >= umbral_pct and r.precio_anterior is not None]

    def listar_proveedores_con_articulos(self) -> List[str]:
        with self._conn() as c:
            rows = c.execute("""
                SELECT DISTINCT proveedor_nombre FROM articulos_historico
                WHERE proveedor_nombre IS NOT NULL AND proveedor_nombre != ''
                ORDER BY proveedor_nombre ASC
            """).fetchall()
            return [r["proveedor_nombre"] for r in rows]
