"""Memoria persistente (SQLite): proveedores, señales de huella, comprobantes, reglas, excepciones y pendientes."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import Config
from .huella import Senales
from .precios import (
    ItemHistorico,
    ResumenProducto,
    calcular_resumen_producto,
    inferir_precio_unitario,
    normalizar_dict_articulo,
    normalizar_producto,
)
from .validaciones import (
    cuit_valido,
    formatear_fecha_fudo,
    formatear_fecha_iso,
    normalizar_texto,
    parsear_fecha,
    solo_digitos,
)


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
            if "frecuencia_esperada" not in columnas:
                c.execute("ALTER TABLE proveedores_memoria ADD COLUMN frecuencia_esperada TEXT DEFAULT 'ninguna'")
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
            for col_def in (
                ("saldo_anterior", "REAL"),
                ("saldo_actual", "REAL"),
                ("subtotal_neto", "REAL"),
                ("impuestos_total", "REAL"),
                ("impuestos_detalle", "TEXT"),
                ("fecha_iso", "TEXT"),
                ("fecha_original", "TEXT"),
                ("fecha_origen", "TEXT"),
                ("reglas_aplicadas", "TEXT"),
                ("categoria", "TEXT"),
                ("medio_pago", "TEXT"),
                ("caja", "TEXT"),
                ("comentario", "TEXT"),
                ("proveedor_nombre", "TEXT"),
            ):
                if col_def[0] not in cols_comp:
                    c.execute(f"ALTER TABLE comprobantes ADD COLUMN {col_def[0]} {col_def[1]}")
            c.execute("CREATE INDEX IF NOT EXISTS idx_comp_fiscal ON comprobantes(cuit, tipo, numero_norm)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_comp_fecha_iso ON comprobantes(fecha_iso)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_comp_prov_fecha ON comprobantes(proveedor_id, fecha_iso)")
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
            if "fecha_iso" not in cols_art:
                c.execute("ALTER TABLE articulos_historico ADD COLUMN fecha_iso TEXT")
            c.execute("CREATE INDEX IF NOT EXISTS idx_art_prod_norm ON articulos_historico(producto_normalizado)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_art_prov ON articulos_historico(proveedor_nombre)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_art_fecha ON articulos_historico(fecha)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_art_fecha_iso ON articulos_historico(fecha_iso)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_art_hash ON articulos_historico(comprobante_hash)")

            # Nuevas tablas: excepciones de calendario, reglas de negocio y configuración operativa
            c.execute("""
                CREATE TABLE IF NOT EXISTS dias_excepcion (
                    fecha_iso TEXT PRIMARY KEY,
                    tipo TEXT NOT NULL,
                    nota TEXT,
                    creado TIMESTAMP
                )""")
            c.execute("""
                CREATE TABLE IF NOT EXISTS reglas_negocio (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    nombre TEXT NOT NULL,
                    activa INTEGER DEFAULT 1,
                    prioridad INTEGER DEFAULT 100,
                    operador_si TEXT DEFAULT 'AND',
                    condiciones_si TEXT NOT NULL,
                    operador_excepto TEXT DEFAULT 'OR',
                    condiciones_excepto TEXT DEFAULT '[]',
                    acciones_entonces TEXT NOT NULL,
                    acciones_sino TEXT DEFAULT '[]',
                    creado TIMESTAMP,
                    actualizado TIMESTAMP
                )""")
            c.execute("""
                CREATE TABLE IF NOT EXISTS configuracion_app (
                    clave TEXT PRIMARY KEY,
                    valor TEXT,
                    actualizado TIMESTAMP
                )""")
            c.execute("""
                CREATE TABLE IF NOT EXISTS productos_alias (
                    producto_normalizado TEXT PRIMARY KEY,
                    nombre_canonico TEXT NOT NULL,
                    creado TIMESTAMP
                )""")

            # Backfill idempotente de fecha_iso para registros históricos existentes
            rows_c = c.execute(
                "SELECT hash, fecha FROM comprobantes WHERE fecha_iso IS NULL AND fecha IS NOT NULL"
            ).fetchall()
            for r in rows_c:
                iso = formatear_fecha_iso(r["fecha"])
                if iso:
                    c.execute("UPDATE comprobantes SET fecha_iso = ? WHERE hash = ?", (iso, r["hash"]))

            rows_a = c.execute(
                "SELECT id, fecha FROM articulos_historico WHERE fecha_iso IS NULL AND fecha IS NOT NULL"
            ).fetchall()
            for r in rows_a:
                iso = formatear_fecha_iso(r["fecha"])
                if iso:
                    c.execute("UPDATE articulos_historico SET fecha_iso = ? WHERE id = ?", (iso, r["id"]))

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

    @staticmethod
    def _distancia_cuit(a: str, b: str) -> int:
        if len(a) == len(b):
            return sum(1 for x, y in zip(a, b) if x != y)
        # Levenshtein corto para 10..12 dígitos
        la, lb = len(a), len(b)
        dp = list(range(lb + 1))
        for i in range(1, la + 1):
            prev, dp[0] = dp[0], i
            for j in range(1, lb + 1):
                cur = dp[j]
                cost = 0 if a[i - 1] == b[j - 1] else 1
                dp[j] = min(dp[j] + 1, dp[j - 1] + 1, prev + cost)
                prev = cur
        return dp[lb]

    def buscar_por_cuit_aproximado(
        self,
        cuit: Optional[str],
        max_distancia: int = 2,
    ) -> Optional[Tuple[Dict[str, Any], int]]:
        """Busca un proveedor cuyo CUIT válido difiera en <= `max_distancia` dígitos (sin ambigüedad)."""
        d = solo_digitos(cuit)
        if len(d) < 9 or len(d) > 13:
            return None
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM proveedores_memoria WHERE cuit IS NOT NULL AND cuit != ''"
            ).fetchall()
        candidatos: List[Tuple[Dict[str, Any], int]] = []
        for r in rows:
            c_mem = solo_digitos(r["cuit"])
            if len(c_mem) != 11:
                continue
            dist = self._distancia_cuit(d, c_mem)
            if dist <= max_distancia:
                candidatos.append((dict(r), dist))
        if not candidatos:
            return None
        candidatos.sort(key=lambda x: (x[1], -int(x[0].get("confirmado") or 0)))
        mejor_dist = candidatos[0][1]
        empatados = [c for c in candidatos if c[1] == mejor_dist]
        if len(empatados) > 1:
            return None
        return candidatos[0]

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
                          confirmado: bool = False, pid: Optional[int] = None,
                          frecuencia_esperada: Optional[str] = None) -> Optional[int]:
        """Crea o actualiza un proveedor. Si confirmado=True (viene de --aprender) pisa los habituales."""
        d = solo_digitos(cuit)
        d = d if cuit_valido(d) else None
        ahora = datetime.now().isoformat(timespec="seconds")
        frec = frecuencia_esperada.strip().lower() if frecuencia_esperada else None
        existente = (self.obtener(pid) if pid else None) or (self.buscar_por_cuit(d) if d else None) \
            or self.buscar_por_nombre(proveedor_fudo) or self.buscar_por_nombre(razon_social)
        with self._conn() as c:
            if existente:
                if confirmado:
                    c.execute("""UPDATE proveedores_memoria SET
                        cuit = COALESCE(?, cuit), razon_social = COALESCE(?, razon_social),
                        proveedor_fudo = COALESCE(?, proveedor_fudo), categoria_habitual = COALESCE(?, categoria_habitual),
                        caja_habitual = COALESCE(?, caja_habitual), medio_pago_habitual = COALESCE(?, medio_pago_habitual),
                        frecuencia_esperada = COALESCE(?, frecuencia_esperada),
                        confirmado = 1, ultima_actualizacion = ? WHERE id = ?""",
                              (d, razon_social, proveedor_fudo, categoria, caja, medio_pago, frec, ahora, existente["id"]))
                else:
                    c.execute("""UPDATE proveedores_memoria SET
                        cuit = COALESCE(cuit, ?), razon_social = COALESCE(razon_social, ?),
                        proveedor_fudo = COALESCE(proveedor_fudo, ?), categoria_habitual = COALESCE(categoria_habitual, ?),
                        caja_habitual = COALESCE(caja_habitual, ?), medio_pago_habitual = COALESCE(medio_pago_habitual, ?),
                        frecuencia_esperada = COALESCE(frecuencia_esperada, ?),
                        ultima_actualizacion = ? WHERE id = ?""",
                              (d, razon_social, proveedor_fudo, categoria, caja, medio_pago, frec, ahora, existente["id"]))
                return existente["id"]
            if not (d or proveedor_fudo or razon_social):
                return None
            cur = c.execute("""INSERT INTO proveedores_memoria
                (cuit, razon_social, proveedor_fudo, categoria_habitual, caja_habitual, medio_pago_habitual,
                 frecuencia_esperada, confirmado, ultima_actualizacion)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (d, razon_social, proveedor_fudo, categoria, caja, medio_pago,
                             frec or "ninguna", int(confirmado), ahora))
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
        if len(d) != 11 or not numero_norm:
            return None
        if "-" not in numero_norm and len(solo_digitos(numero_norm)) < 4:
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
                              impuestos_detalle: Optional[str] = None,
                              fecha_original: Optional[str] = None,
                              fecha_origen: Optional[str] = None,
                              reglas_aplicadas: Optional[str] = None,
                              categoria: Optional[str] = None,
                              medio_pago: Optional[str] = None,
                              caja: Optional[str] = None,
                              comentario: Optional[str] = None,
                              proveedor_nombre: Optional[str] = None):
        d = solo_digitos(cuit)
        fecha_iso = formatear_fecha_iso(fecha)
        with self._conn() as c:
            c.execute("""INSERT OR REPLACE INTO comprobantes
                (hash, cuit, tipo, numero_norm, fecha, fecha_iso, monto, archivo, lote, proveedor_id, creado,
                 saldo_anterior, saldo_actual, subtotal_neto, impuestos_total, impuestos_detalle,
                 fecha_original, fecha_origen, reglas_aplicadas, categoria, medio_pago, caja, comentario, proveedor_nombre)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                      (h, d if len(d) == 11 else None, tipo, numero_norm, fecha, fecha_iso, monto, archivo, lote,
                       proveedor_id, datetime.now().isoformat(timespec="seconds"),
                       saldo_anterior, saldo_actual, subtotal_neto, impuestos_total, impuestos_detalle,
                       fecha_original, fecha_origen, reglas_aplicadas, categoria, medio_pago, caja, comentario, proveedor_nombre))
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
    def _insertar_articulos_en_cursor(
        self,
        c,
        *,
        comprobante_hash: str,
        fecha: str,
        proveedor_id: Optional[int],
        proveedor_nombre: str,
        articulos: List[Any],
        tipo_comprobante: Optional[str] = None,
        numero_comprobante: Optional[str] = None,
        archivo: Optional[str] = None,
    ) -> int:
        fecha_fudo = formatear_fecha_fudo(fecha) if fecha else ""
        fecha_iso = formatear_fecha_iso(fecha_fudo or fecha)
        guardados = 0
        ahora = datetime.now().isoformat(timespec="seconds")
        for raw in articulos:
            art = normalizar_dict_articulo(raw)
            desc = art["descripcion"]
            if not desc:
                continue
            prod_norm_raw = normalizar_producto(desc)
            alias_row = c.execute(
                "SELECT nombre_canonico FROM productos_alias WHERE producto_normalizado = ?",
                (prod_norm_raw,),
            ).fetchone()
            prod_norm = normalizar_producto(alias_row["nombre_canonico"]) if alias_row else prod_norm_raw
            p_unit_final = inferir_precio_unitario(
                art["importe"], art["cantidad_numerica"], art["precio_unitario"]
            )
            imp_trib_val = round(float(art["impuestos"] or 0.0), 2)

            c.execute("""
                INSERT INTO articulos_historico (
                    comprobante_hash, fecha, fecha_iso, proveedor_id, proveedor_nombre,
                    producto_original, producto_normalizado, cantidad_texto,
                    cantidad_numerica, unidad_medida, precio_unitario,
                    importe_total, impuestos, tipo_comprobante, numero_comprobante,
                    archivo, creado
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                comprobante_hash, fecha_fudo or fecha, fecha_iso, proveedor_id,
                proveedor_nombre or "Sin identificar",
                desc, prod_norm, art["cantidad"], art["cantidad_numerica"], art["unidad_medida"],
                p_unit_final, art["importe"], imp_trib_val, tipo_comprobante, numero_comprobante,
                archivo, ahora
            ))
            guardados += 1
        return guardados

    def guardar_articulos(self, *, comprobante_hash: str, fecha: str, proveedor_id: Optional[int],
                          proveedor_nombre: str, articulos: List[Any],
                          tipo_comprobante: Optional[str] = None,
                          numero_comprobante: Optional[str] = None,
                          archivo: Optional[str] = None) -> int:
        if not articulos or not comprobante_hash:
            return 0
        with self._conn() as c:
            c.execute("DELETE FROM articulos_historico WHERE comprobante_hash = ?", (comprobante_hash,))
            return self._insertar_articulos_en_cursor(
                c,
                comprobante_hash=comprobante_hash,
                fecha=fecha,
                proveedor_id=proveedor_id,
                proveedor_nombre=proveedor_nombre,
                articulos=articulos,
                tipo_comprobante=tipo_comprobante,
                numero_comprobante=numero_comprobante,
                archivo=archivo,
            )

    def listar_articulos_comprobante(
        self,
        comprobante_hash: str,
        *,
        numero_comprobante: Optional[str] = None,
        archivo: Optional[str] = None,
        proveedor_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Lista los artículos asociados a un comprobante por hash, con fallback acotado."""
        def _row_to_dict(r) -> Dict[str, Any]:
            keys = r.keys()
            return {
                "id": r["id"],
                "descripcion": r["producto_original"] or "",
                "cantidad": r["cantidad_texto"],
                "cantidad_numerica": r["cantidad_numerica"],
                "unidad_medida": r["unidad_medida"],
                "precio_unitario": r["precio_unitario"],
                "importe": r["importe_total"],
                "impuestos": round(float(r["impuestos"] or 0.0), 2) if "impuestos" in keys else 0.0,
            }

        with self._conn() as c:
            if comprobante_hash and str(comprobante_hash).strip():
                rows = c.execute(
                    "SELECT * FROM articulos_historico WHERE comprobante_hash = ? ORDER BY id ASC",
                    (str(comprobante_hash).strip(),),
                ).fetchall()
                if rows:
                    return [_row_to_dict(r) for r in rows]

            arch_clean = str(archivo).strip() if archivo and str(archivo).strip() else ""
            nro_clean = str(numero_comprobante).strip() if numero_comprobante and str(numero_comprobante).strip() else ""

            if arch_clean and nro_clean:
                rows = c.execute(
                    "SELECT * FROM articulos_historico WHERE archivo = ? AND numero_comprobante = ? ORDER BY id ASC",
                    (arch_clean, nro_clean),
                ).fetchall()
                if rows:
                    return [_row_to_dict(r) for r in rows]

            if arch_clean:
                rows = c.execute(
                    "SELECT * FROM articulos_historico WHERE archivo = ? ORDER BY id ASC",
                    (arch_clean,),
                ).fetchall()
                if rows:
                    return [_row_to_dict(r) for r in rows]

            if nro_clean:
                if proveedor_id is not None:
                    rows = c.execute(
                        "SELECT * FROM articulos_historico WHERE numero_comprobante = ? AND proveedor_id = ? ORDER BY id ASC",
                        (nro_clean, proveedor_id),
                    ).fetchall()
                else:
                    rows = c.execute(
                        "SELECT * FROM articulos_historico WHERE numero_comprobante = ? ORDER BY id ASC",
                        (nro_clean,),
                    ).fetchall()
                if rows:
                    return [_row_to_dict(r) for r in rows]

            return []

    def reemplazar_articulos_de_comprobante(
        self,
        comprobante_hash: str,
        *,
        fecha: str,
        proveedor_id: Optional[int],
        proveedor_nombre: str,
        articulos: List[Any],
        tipo_comprobante: Optional[str] = None,
        numero_comprobante: Optional[str] = None,
        archivo: Optional[str] = None,
    ) -> int:
        """Reemplaza todos los artículos de un comprobante, borrando los previos aunque la lista quede vacía."""
        h = str(comprobante_hash or "").strip()
        if not h:
            return 0
        arch_clean = str(archivo).strip() if archivo and str(archivo).strip() else ""
        nro_clean = str(numero_comprobante).strip() if numero_comprobante and str(numero_comprobante).strip() else ""

        with self._conn() as c:
            c.execute("DELETE FROM articulos_historico WHERE comprobante_hash = ?", (h,))
            # Normalizar también posibles filas huérfanas previas vinculadas desde Excel/edición manual
            if arch_clean:
                c.execute(
                    """DELETE FROM articulos_historico
                       WHERE archivo = ?
                         AND (comprobante_hash LIKE 'excel_%' OR comprobante_hash LIKE 'manual_%')""",
                    (arch_clean,),
                )
            elif nro_clean:
                c.execute(
                    """DELETE FROM articulos_historico
                       WHERE numero_comprobante = ?
                         AND (proveedor_id = ? OR ? IS NULL)
                         AND (comprobante_hash LIKE 'excel_%' OR comprobante_hash LIKE 'manual_%')""",
                    (nro_clean, proveedor_id, proveedor_id),
                )

            if not articulos:
                return 0
            return self._insertar_articulos_en_cursor(
                c,
                comprobante_hash=h,
                fecha=fecha,
                proveedor_id=proveedor_id,
                proveedor_nombre=proveedor_nombre,
                articulos=articulos,
                tipo_comprobante=tipo_comprobante,
                numero_comprobante=numero_comprobante,
                archivo=archivo,
            )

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
            prod_norm_raw = normalizar_producto(orig)
            alias_row = c.execute(
                "SELECT nombre_canonico FROM productos_alias WHERE producto_normalizado = ?",
                (prod_norm_raw,),
            ).fetchone()
            prod_norm = normalizar_producto(alias_row["nombre_canonico"]) if alias_row else prod_norm_raw
            cant_t = cantidad_texto if cantidad_texto is not None else row["cantidad_texto"]
            cant_n = cantidad_numerica if cantidad_numerica is not None else row["cantidad_numerica"]
            unid = unidad_medida if unidad_medida is not None else row["unidad_medida"]
            imp = importe_total if importe_total is not None else row["importe_total"]
            imp_trib = impuestos if impuestos is not None else (row["impuestos"] if "impuestos" in row.keys() else 0.0)
            p_unit = precio_unitario if precio_unitario is not None else row["precio_unitario"]
            p_unit_final = inferir_precio_unitario(imp, cant_n, p_unit)
            prov = proveedor_nombre if proveedor_nombre is not None else row["proveedor_nombre"]
            fec = fecha if fecha is not None else row["fecha"]
            fec_iso = formatear_fecha_iso(fec)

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
                    fecha = ?,
                    fecha_iso = ?
                WHERE id = ?
            """, (orig, prod_norm, cant_t, cant_n, unid, p_unit_final, imp, imp_trib, prov, fec, fec_iso, articulo_id))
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
                                      desde_iso: Optional[str] = None,
                                      hasta_iso: Optional[str] = None,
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
        if desde_iso:
            query += " AND COALESCE(fecha_iso, '') >= ?"
            params.append(desde_iso)
        if hasta_iso:
            query += " AND COALESCE(fecha_iso, '') <= ?"
            params.append(hasta_iso)
        query += " ORDER BY COALESCE(fecha_iso, fecha) DESC, id DESC LIMIT ?"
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
                                    filtro_proveedor: Optional[str] = None,
                                    desde_iso: Optional[str] = None,
                                    hasta_iso: Optional[str] = None) -> List[ResumenProducto]:
        items = self.consultar_todos_los_articulos(filtro_texto=filtro_texto,
                                                   filtro_proveedor=filtro_proveedor,
                                                   desde_iso=desde_iso,
                                                   hasta_iso=hasta_iso,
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
                ORDER BY COALESCE(fecha_iso, fecha) DESC, id DESC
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

    # ------------------------------------------------------------------ historial, calendario y excepciones
    def listar_comprobantes(
        self,
        desde_iso: Optional[str] = None,
        hasta_iso: Optional[str] = None,
        proveedor_id: Optional[int] = None,
        proveedor_nombre: Optional[str] = None,
        limite: int = 500,
    ) -> List[Dict[str, Any]]:
        """Lista comprobantes ordenados cronológicamente (incluyendo nombre de proveedor)."""
        query = """
            SELECT c.*,
                   COALESCE(
                       NULLIF(c.proveedor_nombre, ''),
                       NULLIF(p.proveedor_fudo, ''),
                       NULLIF(p.razon_social, ''),
                       'Sin identificar'
                   ) AS proveedor_display,
                   COALESCE(p.frecuencia_esperada, 'ninguna') AS frecuencia_esperada
            FROM comprobantes c
            LEFT JOIN proveedores_memoria p ON p.id = c.proveedor_id
            WHERE 1=1
        """
        params: List[Any] = []
        if desde_iso:
            query += " AND COALESCE(c.fecha_iso, '') >= ?"
            params.append(desde_iso)
        if hasta_iso:
            query += " AND COALESCE(c.fecha_iso, '') <= ?"
            params.append(hasta_iso)
        if proveedor_id is not None:
            query += " AND c.proveedor_id = ?"
            params.append(proveedor_id)

        query += " ORDER BY COALESCE(c.fecha_iso, c.fecha) DESC, c.creado DESC LIMIT ?"
        params.append(limite)

        with self._conn() as c:
            rows = [dict(r) for r in c.execute(query, params).fetchall()]

        if proveedor_nombre and proveedor_nombre.strip() and proveedor_nombre != "Todos":
            obj = normalizar_texto(proveedor_nombre)
            rows = [
                r for r in rows
                if normalizar_texto(r.get("proveedor_display")) == obj
                or normalizar_texto(r.get("proveedor_nombre")) == obj
            ]
        for r in rows:
            if not r.get("fecha_iso") and r.get("fecha"):
                r["fecha_iso"] = formatear_fecha_iso(r["fecha"])
        return rows

    def actualizar_comprobante(
        self,
        h: str,
        *,
        fecha: Optional[str] = None,
        monto: Optional[float] = None,
        proveedor_nombre: Optional[str] = None,
        proveedor_id: Optional[int] = None,
        tipo: Optional[str] = None,
        numero_norm: Optional[str] = None,
        categoria: Optional[str] = None,
        medio_pago: Optional[str] = None,
        caja: Optional[str] = None,
        comentario: Optional[str] = None,
        fecha_origen: str = "manual",
    ) -> bool:
        """Actualiza un comprobante en historial y sincroniza fecha/proveedor en articulos_historico."""
        with self._conn() as c:
            row = c.execute("SELECT * FROM comprobantes WHERE hash = ?", (h,)).fetchone()
            if not row:
                return False

            nuevo_fecha = formatear_fecha_fudo(fecha) if fecha else row["fecha"]
            nuevo_fecha_iso = formatear_fecha_iso(nuevo_fecha) if nuevo_fecha else row["fecha_iso"]
            nuevo_monto = round(float(monto), 2) if monto is not None else row["monto"]
            nuevo_tipo = tipo if tipo is not None else row["tipo"]
            nuevo_nro = numero_norm if numero_norm is not None else row["numero_norm"]
            nuevo_prov_id = proveedor_id if proveedor_id is not None else row["proveedor_id"]
            nuevo_prov_nom = proveedor_nombre if proveedor_nombre is not None else (
                row["proveedor_nombre"] if "proveedor_nombre" in row.keys() else None
            )
            nuevo_cat = categoria if categoria is not None else (
                row["categoria"] if "categoria" in row.keys() else None
            )
            nuevo_mp = medio_pago if medio_pago is not None else (
                row["medio_pago"] if "medio_pago" in row.keys() else None
            )
            nuevo_caja = caja if caja is not None else (
                row["caja"] if "caja" in row.keys() else None
            )
            nuevo_com = comentario if comentario is not None else (
                row["comentario"] if "comentario" in row.keys() else None
            )
            fecha_orig_prev = (
                row["fecha_original"] if "fecha_original" in row.keys() and row["fecha_original"] else row["fecha_iso"]
            )

            c.execute("""
                UPDATE comprobantes
                SET fecha = ?, fecha_iso = ?, monto = ?, tipo = ?, numero_norm = ?,
                    proveedor_id = ?, proveedor_nombre = ?, categoria = ?, medio_pago = ?,
                    caja = ?, comentario = ?, fecha_original = ?, fecha_origen = ?
                WHERE hash = ?
            """, (
                nuevo_fecha, nuevo_fecha_iso, nuevo_monto, nuevo_tipo, nuevo_nro,
                nuevo_prov_id, nuevo_prov_nom, nuevo_cat, nuevo_mp, nuevo_caja, nuevo_com,
                fecha_orig_prev, fecha_origen, h,
            ))

            # Sincronizar articulos_historico vinculados a este comprobante
            c.execute("""
                UPDATE articulos_historico
                SET fecha = COALESCE(?, fecha),
                    fecha_iso = COALESCE(?, fecha_iso),
                    proveedor_id = COALESCE(?, proveedor_id),
                    proveedor_nombre = COALESCE(?, proveedor_nombre),
                    tipo_comprobante = COALESCE(?, tipo_comprobante),
                    numero_comprobante = COALESCE(?, numero_comprobante)
                WHERE comprobante_hash = ?
            """, (nuevo_fecha, nuevo_fecha_iso, nuevo_prov_id, nuevo_prov_nom, nuevo_tipo, nuevo_nro, h))
            return True

    def eliminar_comprobante(self, h: str) -> bool:
        """Elimina un comprobante y sus artículos asociados del historial."""
        if not h:
            return False
        with self._conn() as c:
            c.execute("DELETE FROM articulos_historico WHERE comprobante_hash = ?", (h,))
            cur = c.execute("DELETE FROM comprobantes WHERE hash = ?", (h,))
            return cur.rowcount > 0

    def fechas_cubiertas(
        self,
        desde_iso: Optional[str] = None,
        hasta_iso: Optional[str] = None,
        proveedor_id: Optional[int] = None,
        proveedor_nombre: Optional[str] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """Devuelve un diccionario por fecha_iso ('YYYY-MM-DD') con conteo, monto total y comprobantes."""
        comps = self.listar_comprobantes(
            desde_iso=desde_iso,
            hasta_iso=hasta_iso,
            proveedor_id=proveedor_id,
            proveedor_nombre=proveedor_nombre,
            limite=5000,
        )
        res: Dict[str, Dict[str, Any]] = {}
        for comp in comps:
            f_iso = comp.get("fecha_iso") or formatear_fecha_iso(comp.get("fecha"))
            if not f_iso:
                continue
            bucket = res.setdefault(f_iso, {"cantidad": 0, "monto_total": 0.0, "comprobantes": []})
            bucket["cantidad"] += 1
            bucket["monto_total"] = round(bucket["monto_total"] + float(comp.get("monto") or 0.0), 2)
            bucket["comprobantes"].append(comp)
        return res

    # ------------------------------------------------------------------ días de excepción (francos)
    def marcar_dia_excepcion(self, fecha_iso: str, tipo: str = "franco", nota: str = "") -> bool:
        f_iso = formatear_fecha_iso(fecha_iso) or str(fecha_iso).strip()[:10]
        if not f_iso or len(f_iso) != 10:
            return False
        ahora = datetime.now().isoformat(timespec="seconds")
        with self._conn() as c:
            c.execute("""
                INSERT INTO dias_excepcion (fecha_iso, tipo, nota, creado)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(fecha_iso) DO UPDATE SET
                    tipo = excluded.tipo,
                    nota = excluded.nota,
                    creado = excluded.creado
            """, (f_iso, (tipo or "franco").strip().lower(), (nota or "").strip(), ahora))
            return True

    def quitar_dia_excepcion(self, fecha_iso: str) -> bool:
        f_iso = formatear_fecha_iso(fecha_iso) or str(fecha_iso).strip()[:10]
        if not f_iso:
            return False
        with self._conn() as c:
            cur = c.execute("DELETE FROM dias_excepcion WHERE fecha_iso = ?", (f_iso,))
            return cur.rowcount > 0

    def listar_dias_excepcion(
        self,
        desde_iso: Optional[str] = None,
        hasta_iso: Optional[str] = None,
    ) -> Dict[str, Dict[str, Any]]:
        query = "SELECT * FROM dias_excepcion WHERE 1=1"
        params: List[Any] = []
        if desde_iso:
            query += " AND fecha_iso >= ?"
            params.append(desde_iso)
        if hasta_iso:
            query += " AND fecha_iso <= ?"
            params.append(hasta_iso)
        query += " ORDER BY fecha_iso ASC"
        with self._conn() as c:
            rows = c.execute(query, params).fetchall()
            return {r["fecha_iso"]: dict(r) for r in rows}

    # ------------------------------------------------------------------ recurrencia de proveedores
    def actualizar_frecuencia_proveedor(self, pid: int, frecuencia: str) -> bool:
        frec = (frecuencia or "ninguna").strip().lower()
        if frec not in {"ninguna", "diario", "semanal", "quincenal", "mensual"}:
            frec = "ninguna"
        with self._conn() as c:
            cur = c.execute(
                "UPDATE proveedores_memoria SET frecuencia_esperada = ?, ultima_actualizacion = ? WHERE id = ?",
                (frec, datetime.now().isoformat(timespec="seconds"), pid),
            )
            return cur.rowcount > 0

    def listar_proveedores_recurrentes(self) -> List[Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("""
                SELECT * FROM proveedores_memoria
                WHERE frecuencia_esperada IS NOT NULL AND frecuencia_esperada != 'ninguna'
                ORDER BY proveedor_fudo ASC, razon_social ASC
            """).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------ duplicados probables
    def buscar_duplicados_probables(
        self,
        *,
        proveedor_id: Optional[int] = None,
        proveedor_nombre: Optional[str] = None,
        fecha_iso: Optional[str] = None,
        monto: float = 0.0,
        numero_norm: str = "",
        tol_abs: float = 10.0,
        tol_pct: float = 1.0,
        ventana_dias: int = 1,
        excluir_hash: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Busca comprobantes con mismo proveedor, fecha cercana (±ventana) y monto similar."""
        f_obj = parsear_fecha(fecha_iso)
        if not f_obj or monto <= 0:
            return []
        if not proveedor_id and (not proveedor_nombre or proveedor_nombre.strip() in ("", "Sin identificar")):
            return []

        desde = (f_obj - timedelta(days=max(0, int(ventana_dias)))).isoformat()
        hasta = (f_obj + timedelta(days=max(0, int(ventana_dias)))).isoformat()
        tol_monto = max(float(tol_abs), abs(float(monto)) * float(tol_pct) / 100.0)

        candidatos = self.listar_comprobantes(desde_iso=desde, hasta_iso=hasta, limite=500)
        obj_nombre = normalizar_texto(proveedor_nombre) if proveedor_nombre else ""
        encontrados: List[Dict[str, Any]] = []

        for comp in candidatos:
            if excluir_hash and comp.get("hash") == excluir_hash:
                continue
            c_monto = float(comp.get("monto") or 0.0)
            if abs(c_monto - float(monto)) > tol_monto:
                continue

            coincide_prov = False
            if proveedor_id is not None and comp.get("proveedor_id") == proveedor_id:
                coincide_prov = True
            elif obj_nombre:
                if obj_nombre in (
                    normalizar_texto(comp.get("proveedor_display")),
                    normalizar_texto(comp.get("proveedor_nombre")),
                ):
                    coincide_prov = True
            if not coincide_prov:
                continue

            # Excepción inteligente: si ambos tienen número de comprobante válido y son distintos, NO es duplicado
            c_num = (comp.get("numero_norm") or "").strip()
            n_act = (numero_norm or "").strip()
            if c_num and n_act and c_num != n_act:
                continue

            encontrados.append(comp)
        return encontrados

    # ------------------------------------------------------------------ reglas de negocio y configuración app
    def listar_reglas(self, solo_activas: bool = False) -> List[Dict[str, Any]]:
        query = "SELECT * FROM reglas_negocio"
        if solo_activas:
            query += " WHERE activa = 1"
        query += " ORDER BY prioridad ASC, id ASC"
        with self._conn() as c:
            rows = c.execute(query).fetchall()
            res = []
            for r in rows:
                d = dict(r)
                for k in ("condiciones_si", "condiciones_excepto", "acciones_entonces", "acciones_sino"):
                    raw = d.get(k) or "[]"
                    try:
                        d[k] = json.loads(raw) if isinstance(raw, str) else raw
                    except Exception:
                        d[k] = []
                d["activa"] = bool(d.get("activa", 1))
                res.append(d)
            return res

    def guardar_regla(self, datos: Dict[str, Any]) -> int:
        ahora = datetime.now().isoformat(timespec="seconds")
        regla_id = datos.get("id")
        nombre = str(datos.get("nombre") or "Regla sin nombre").strip()
        activa = 1 if datos.get("activa", True) else 0
        prioridad = int(datos.get("prioridad") if datos.get("prioridad") is not None else 100)
        op_si = str(datos.get("operador_si") or "AND").upper()
        op_exc = str(datos.get("operador_excepto") or "OR").upper()

        def _dump(v):
            return v if isinstance(v, str) else json.dumps(v or [], ensure_ascii=False)

        c_si = _dump(datos.get("condiciones_si", []))
        c_exc = _dump(datos.get("condiciones_excepto", []))
        a_ent = _dump(datos.get("acciones_entonces", []))
        a_sino = _dump(datos.get("acciones_sino", []))

        with self._conn() as c:
            if regla_id:
                c.execute("""
                    UPDATE reglas_negocio
                    SET nombre = ?, activa = ?, prioridad = ?,
                        operador_si = ?, condiciones_si = ?,
                        operador_excepto = ?, condiciones_excepto = ?,
                        acciones_entonces = ?, acciones_sino = ?,
                        actualizado = ?
                    WHERE id = ?
                """, (nombre, activa, prioridad, op_si, c_si, op_exc, c_exc, a_ent, a_sino, ahora, int(regla_id)))
                return int(regla_id)
            cur = c.execute("""
                INSERT INTO reglas_negocio (
                    nombre, activa, prioridad, operador_si, condiciones_si,
                    operador_excepto, condiciones_excepto, acciones_entonces, acciones_sino,
                    creado, actualizado
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (nombre, activa, prioridad, op_si, c_si, op_exc, c_exc, a_ent, a_sino, ahora, ahora))
            return int(cur.lastrowid)

    def eliminar_regla(self, regla_id: int) -> bool:
        with self._conn() as c:
            cur = c.execute("DELETE FROM reglas_negocio WHERE id = ?", (int(regla_id),))
            return cur.rowcount > 0

    def toggle_regla(self, regla_id: int, activa: bool) -> bool:
        with self._conn() as c:
            cur = c.execute(
                "UPDATE reglas_negocio SET activa = ?, actualizado = ? WHERE id = ?",
                (1 if activa else 0, datetime.now().isoformat(timespec="seconds"), int(regla_id)),
            )
            return cur.rowcount > 0

    def reordenar_prioridad_regla(self, regla_id: int, nueva_prioridad: int) -> bool:
        with self._conn() as c:
            cur = c.execute(
                "UPDATE reglas_negocio SET prioridad = ?, actualizado = ? WHERE id = ?",
                (int(nueva_prioridad), datetime.now().isoformat(timespec="seconds"), int(regla_id)),
            )
            return cur.rowcount > 0

    def obtener_config_app(self, clave: str, defecto: Optional[str] = None) -> Optional[str]:
        with self._conn() as c:
            r = c.execute("SELECT valor FROM configuracion_app WHERE clave = ?", (clave,)).fetchone()
            return r["valor"] if r and r["valor"] is not None else defecto

    def guardar_config_app(self, clave: str, valor: Any) -> None:
        ahora = datetime.now().isoformat(timespec="seconds")
        with self._conn() as c:
            c.execute("""
                INSERT INTO configuracion_app (clave, valor, actualizado)
                VALUES (?, ?, ?)
                ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor, actualizado = excluded.actualizado
            """, (str(clave), str(valor), ahora))

    def cargar_parametros_operativos(self, cfg: type[Config] = Config) -> Dict[str, Any]:
        """Devuelve parámetros globales combinando defaults de Config (.env) con overrides en BD."""
        def _get_int(clave: str, default: int) -> int:
            v = self.obtener_config_app(clave)
            if v is None:
                return default
            try:
                return int(float(v))
            except ValueError:
                return default

        def _get_float(clave: str, default: float) -> float:
            v = self.obtener_config_app(clave)
            if v is None:
                return default
            try:
                return float(v)
            except ValueError:
                return default

        def _get_bool(clave: str, default: bool) -> bool:
            v = self.obtener_config_app(clave)
            if v is None:
                return default
            return str(v).strip().lower() in {"1", "true", "si", "sí", "yes"}

        return {
            "max_dias_antiguedad": _get_int("max_dias_antiguedad", cfg.max_dias_antiguedad),
            "max_dias_sin_fecha": _get_int("max_dias_sin_fecha", getattr(cfg, "max_dias_sin_fecha", 7)),
            "conversor_mes_actual_sin_fecha": _get_bool(
                "conversor_mes_actual_sin_fecha",
                getattr(cfg, "conversor_mes_actual_sin_fecha", True),
            ),
            "autocorregir_ddmm": _get_bool("autocorregir_ddmm", cfg.autocorregir_ddmm),
            "duplicado_tol_monto_pct": _get_float("duplicado_tol_monto_pct", cfg.duplicado_tol_monto_pct),
            "duplicado_tol_monto_abs": _get_float("duplicado_tol_monto_abs", cfg.duplicado_tol_monto_abs),
            "duplicado_ventana_dias": _get_int("duplicado_ventana_dias", cfg.duplicado_ventana_dias),
        }

    # ------------------------------------------------------------------ unificación de productos y corrección de escala
    def listar_alias_productos(self) -> Dict[str, str]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT producto_normalizado, nombre_canonico FROM productos_alias ORDER BY producto_normalizado"
            ).fetchall()
            return {r["producto_normalizado"]: r["nombre_canonico"] for r in rows}

    def unificar_productos(self, productos_normalizados: List[str], nombre_canonico: str) -> int:
        """Agrupa múltiples nombres normalizados bajo un único nombre canónico y actualiza artículos históricos."""
        canon_clean = str(nombre_canonico or "").strip()
        canon_norm = normalizar_producto(canon_clean)
        if not canon_norm or not productos_normalizados:
            return 0
        ahora = datetime.now().isoformat(timespec="seconds")
        afectados = 0
        with self._conn() as c:
            for p_norm in productos_normalizados:
                pn = normalizar_producto(p_norm) or str(p_norm).strip().lower()
                if not pn:
                    continue
                if pn != canon_norm:
                    c.execute("""
                        INSERT INTO productos_alias (producto_normalizado, nombre_canonico, creado)
                        VALUES (?, ?, ?)
                        ON CONFLICT(producto_normalizado) DO UPDATE SET
                            nombre_canonico = excluded.nombre_canonico,
                            creado = excluded.creado
                    """, (pn, canon_clean, ahora))
                cur = c.execute(
                    "UPDATE articulos_historico SET producto_normalizado = ? WHERE producto_normalizado = ?",
                    (canon_norm, pn),
                )
                afectados += cur.rowcount
        return afectados

    def eliminar_alias_producto(self, producto_normalizado: str) -> bool:
        with self._conn() as c:
            cur = c.execute("DELETE FROM productos_alias WHERE producto_normalizado = ?", (producto_normalizado,))
            return cur.rowcount > 0

    def obtener_medianas_productos(self) -> Dict[str, float]:
        """Devuelve la mediana histórica robusta de precio_unitario por producto normalizado."""
        from statistics import median
        grupos: Dict[str, List[float]] = {}
        with self._conn() as c:
            rows = c.execute(
                "SELECT producto_normalizado, precio_unitario FROM articulos_historico WHERE precio_unitario > 0"
            ).fetchall()
        for r in rows:
            grupos.setdefault(r["producto_normalizado"], []).append(float(r["precio_unitario"]))

        res: Dict[str, float] = {}
        for k, vals in grupos.items():
            mayores = [v for v in vals if v >= 100.0]
            base = mayores if mayores else vals
            res[k] = round(float(median(base)), 2)
        return res

    def obtener_mediana_proveedor(
        self,
        proveedor_id: Optional[int] = None,
        proveedor_nombre: Optional[str] = None,
    ) -> Optional[float]:
        """Devuelve la mediana histórica de montos totales para un proveedor (ignorando outliers < 100 si hay mayores)."""
        from statistics import median
        comps = self.listar_comprobantes(
            proveedor_id=proveedor_id,
            proveedor_nombre=proveedor_nombre if proveedor_id is None else None,
            limite=500,
        )
        montos = [float(c.get("monto") or 0.0) for c in comps if float(c.get("monto") or 0.0) > 0]
        if not montos:
            return None
        mayores = [m for m in montos if m >= 200.0]
        base = mayores if mayores else montos
        return round(float(median(base)), 2)

    def escalar_articulo_historico(self, articulo_id: int, factor: float) -> bool:
        """Multiplica precio_unitario, importe_total e impuestos de un artículo histórico por `factor`."""
        if factor <= 0:
            return False
        with self._conn() as c:
            row = c.execute("SELECT * FROM articulos_historico WHERE id = ?", (int(articulo_id),)).fetchone()
            if not row:
                return False
            pu = round(float(row["precio_unitario"]) * factor, 2) if row["precio_unitario"] is not None else None
            imp = round(float(row["importe_total"]) * factor, 2) if row["importe_total"] is not None else None
            trib = round(float(row["impuestos"]) * factor, 2) if ("impuestos" in row.keys() and row["impuestos"] is not None) else 0.0
            c.execute(
                "UPDATE articulos_historico SET precio_unitario = ?, importe_total = ?, impuestos = ? WHERE id = ?",
                (pu, imp, trib, int(articulo_id)),
            )
            return True

    def escalar_comprobante(self, h: str, factor: float, escalar_articulos: bool = True) -> bool:
        """Multiplica el monto de un comprobante (y opcionalmente sus artículos) por `factor`."""
        if not h or factor <= 0:
            return False
        with self._conn() as c:
            row = c.execute("SELECT * FROM comprobantes WHERE hash = ?", (h,)).fetchone()
            if not row:
                return False
            nuevo_m = round(float(row["monto"] or 0.0) * factor, 2)
            c.execute("UPDATE comprobantes SET monto = ? WHERE hash = ?", (nuevo_m, h))
            if escalar_articulos:
                arts = c.execute("SELECT id, precio_unitario, importe_total, impuestos FROM articulos_historico WHERE comprobante_hash = ?", (h,)).fetchall()
                for a in arts:
                    pu = round(float(a["precio_unitario"]) * factor, 2) if a["precio_unitario"] is not None else None
                    imp = round(float(a["importe_total"]) * factor, 2) if a["importe_total"] is not None else None
                    trib = round(float(a["impuestos"]) * factor, 2) if a["impuestos"] is not None else 0.0
                    c.execute(
                        "UPDATE articulos_historico SET precio_unitario = ?, importe_total = ?, impuestos = ? WHERE id = ?",
                        (pu, imp, trib, a["id"]),
                    )
            return True
