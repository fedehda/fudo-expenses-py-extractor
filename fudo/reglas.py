"""Motor declarativo de reglas y excepciones condicionales (SI / Y / O / EXCEPTO / SI NO)."""
from dataclasses import dataclass, field
from datetime import date
import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from .validaciones import normalizar_texto, parsear_fecha, solo_digitos

CAMPOS_REGLA: List[Tuple[str, str]] = [
    ("articulos_texto", "Artículos / Productos"),
    ("proveedor", "Proveedor asignado"),
    ("razon_social", "Razón social leída"),
    ("cuit", "CUIT emisor"),
    ("comentario", "Comentario completo"),
    ("texto_encabezado", "Encabezado del ticket"),
    ("huella_texto", "Huella (tel/alias/dir/talonario)"),
    ("archivo", "Nombre de archivo"),
    ("tipo_documento", "Tipo documento IA"),
    ("tipo_comprobante", "Tipo comprobante (Factura A/B/C...)"),
    ("numero_comprobante", "Número comprobante"),
    ("medio_pago", "Medio de pago"),
    ("categoria", "Categoría"),
    ("caja", "Caja"),
    ("tiene_qr", "Tiene QR ARCA (si/no)"),
    ("es_cuenta_corriente", "Es Cuenta Corriente (si/no)"),
    ("monto", "Monto ($)"),
    ("fecha", "Fecha (DD-MM-AAAA)"),
    ("dia_semana", "Día de la semana (lunes..domingo)"),
]

OPERADORES_REGLA: List[Tuple[str, str]] = [
    ("contiene", "contiene"),
    ("no_contiene", "no contiene"),
    ("igual", "es igual a"),
    ("distinto", "es distinto de"),
    ("empieza_con", "empieza con"),
    ("regex", "coincide con regex"),
    ("mayor_que", "es mayor que (>)"),
    ("menor_que", "es menor que (<)"),
    ("vacio", "está vacío"),
    ("no_vacio", "no está vacío"),
]

ACCIONES_IDENTIDAD = {"asignar_proveedor", "excluir_proveedor"}
ACCIONES_CARGA = {
    "asignar_categoria",
    "asignar_caja",
    "asignar_medio_pago",
    "asignar_tipo_comprobante",
    "politica_fecha",
    "marcar_revisar",
    "descartar_comprobante",
    "permitir_duplicado_probable",
}

ACCIONES_CATALOGO: List[Tuple[str, str]] = [
    ("asignar_proveedor", "Asignar Proveedor"),
    ("excluir_proveedor", "NO puede ser Proveedor (Excluir)"),
    ("asignar_categoria", "Asignar Categoría Fudo"),
    ("asignar_caja", "Asignar Caja"),
    ("asignar_medio_pago", "Asignar Medio de Pago"),
    ("asignar_tipo_comprobante", "Asignar Tipo de Comprobante"),
    ("politica_fecha", "Aplicar Política de Fecha"),
    ("marcar_revisar", "Enviar a REVISAR con mensaje"),
    ("descartar_comprobante", "Descartar comprobante automáticamente"),
    ("permitir_duplicado_probable", "Permitir duplicado probable (excepción)"),
]

POLITICAS_FECHA: List[Tuple[str, str]] = [
    ("convertir_mes_actual", "Convertir siempre a año y mes en curso (máx. 7 días, ignora fecha impresa)"),
    ("usar_exif_si_falta", "Usar fecha de foto/EXIF si falta fecha"),
    ("forzar_exif", "Forzar fecha de foto/EXIF siempre"),
    ("ignorar_antiguedad", "Ignorar alerta de antigüedad de días"),
    ("fecha_pago_vacia", "Dejar Fecha de pago vacía (ej. Cta. Cte.)"),
]

_DIAS_ES = ("lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo")


@dataclass
class CondicionRegla:
    campo: str
    operador: str
    valor: str = ""

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "CondicionRegla":
        return cls(
            campo=str(d.get("campo") or "articulos_texto").strip(),
            operador=str(d.get("operador") or "contiene").strip(),
            valor=str(d.get("valor") if d.get("valor") is not None else "").strip(),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {"campo": self.campo, "operador": self.operador, "valor": self.valor}


@dataclass
class AccionRegla:
    tipo: str
    valor: str = ""

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "AccionRegla":
        return cls(
            tipo=str(d.get("tipo") or "").strip(),
            valor=str(d.get("valor") if d.get("valor") is not None else "").strip(),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {"tipo": self.tipo, "valor": self.valor}


@dataclass
class ReglaNegocio:
    nombre: str
    activa: bool = True
    prioridad: int = 100
    operador_si: str = "AND"
    condiciones_si: List[CondicionRegla] = field(default_factory=list)
    operador_excepto: str = "OR"
    condiciones_excepto: List[CondicionRegla] = field(default_factory=list)
    acciones_entonces: List[AccionRegla] = field(default_factory=list)
    acciones_sino: List[AccionRegla] = field(default_factory=list)
    id: Optional[int] = None

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ReglaNegocio":
        return cls(
            id=d.get("id"),
            nombre=str(d.get("nombre") or "Regla sin nombre").strip(),
            activa=bool(d.get("activa", True)),
            prioridad=int(d.get("prioridad") if d.get("prioridad") is not None else 100),
            operador_si=str(d.get("operador_si") or "AND").upper(),
            condiciones_si=[CondicionRegla.from_dict(c) for c in (d.get("condiciones_si") or [])],
            operador_excepto=str(d.get("operador_excepto") or "OR").upper(),
            condiciones_excepto=[CondicionRegla.from_dict(c) for c in (d.get("condiciones_excepto") or [])],
            acciones_entonces=[AccionRegla.from_dict(a) for a in (d.get("acciones_entonces") or [])],
            acciones_sino=[AccionRegla.from_dict(a) for a in (d.get("acciones_sino") or [])],
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "nombre": self.nombre,
            "activa": self.activa,
            "prioridad": self.prioridad,
            "operador_si": self.operador_si,
            "condiciones_si": [c.to_dict() for c in self.condiciones_si],
            "operador_excepto": self.operador_excepto,
            "condiciones_excepto": [c.to_dict() for c in self.condiciones_excepto],
            "acciones_entonces": [a.to_dict() for a in self.acciones_entonces],
            "acciones_sino": [a.to_dict() for a in self.acciones_sino],
        }


@dataclass
class ContextoRegla:
    proveedor: str = ""
    razon_social: str = ""
    cuit: str = ""
    articulos_texto: str = ""
    comentario: str = ""
    texto_encabezado: str = ""
    huella_texto: str = ""
    archivo: str = ""
    tipo_documento: str = ""
    tipo_comprobante: str = ""
    numero_comprobante: str = ""
    medio_pago: str = ""
    categoria: str = ""
    caja: str = ""
    tiene_qr: bool = False
    es_cuenta_corriente: bool = False
    monto: float = 0.0
    fecha: Optional[str] = None
    dia_semana: str = ""


@dataclass
class ResultadoReglasIdentidad:
    proveedor_asignado: Optional[str] = None
    proveedores_excluidos: List[str] = field(default_factory=list)
    reglas_aplicadas: List[str] = field(default_factory=list)
    notas: List[str] = field(default_factory=list)


@dataclass
class ResultadoReglasCarga:
    categoria: Optional[str] = None
    caja: Optional[str] = None
    medio_pago: Optional[str] = None
    tipo_comprobante: Optional[str] = None
    politicas_fecha: Set[str] = field(default_factory=set)
    motivos_revisar: List[str] = field(default_factory=list)
    descartar: bool = False
    motivo_descarte: str = ""
    permitir_duplicado_probable: bool = False
    reglas_aplicadas: List[str] = field(default_factory=list)
    notas: List[str] = field(default_factory=list)


def contexto_desde_extraccion(
    ext: Any,
    *,
    archivo: str = "",
    proveedor: str = "",
    categoria: str = "",
    caja: str = "",
    medio_pago: str = "",
    tiene_qr: bool = False,
    fecha_str: Optional[str] = None,
    monto: Optional[float] = None,
    comentario: str = "",
) -> ContextoRegla:
    """Construye un ContextoRegla limpio a partir de ExtraccionComprobante (o dict)."""
    arts_list = getattr(ext, "articulos", None) or []
    art_partes = [str(getattr(a, "descripcion", "") or "").strip() for a in arts_list if getattr(a, "descripcion", None)]
    articulos_texto = " | ".join(art_partes)

    h = getattr(ext, "huella", None)
    enc = str(getattr(h, "texto_encabezado", "") or "") if h else ""
    huella_partes: List[str] = []
    if h:
        for attr in ("telefonos", "alias_cbu", "emails", "redes"):
            vals = getattr(h, attr, None) or []
            huella_partes.extend(str(v) for v in vals if v)
        for attr in ("direccion", "texto_encabezado", "talonario", "descripcion_visual"):
            v = getattr(h, attr, None)
            if v:
                huella_partes.append(str(v))

    f_raw = fecha_str or getattr(ext, "fecha_emision", None) or ""
    f_obj = parsear_fecha(f_raw)
    dia_sem = _DIAS_ES[f_obj.weekday()] if f_obj else ""

    tipo_doc = getattr(ext, "tipo_documento", "")
    if hasattr(tipo_doc, "value"):
        tipo_doc = tipo_doc.value

    m_val = monto if monto is not None else float(getattr(ext, "monto_total", None) or 0.0)
    razon = str(getattr(ext, "razon_social", None) or "")
    prov_eff = proveedor or str(getattr(ext, "proveedor_fudo_match", None) or razon or "")

    return ContextoRegla(
        proveedor=prov_eff,
        razon_social=razon,
        cuit=solo_digitos(getattr(ext, "cuit_emisor", None)),
        articulos_texto=articulos_texto,
        comentario=comentario or articulos_texto,
        texto_encabezado=enc,
        huella_texto=" | ".join(huella_partes),
        archivo=archivo,
        tipo_documento=str(tipo_doc or ""),
        tipo_comprobante=str(getattr(ext, "tipo_comprobante", None) or ""),
        numero_comprobante=str(getattr(ext, "numero_comprobante", None) or ""),
        medio_pago=medio_pago or str(getattr(ext, "medio_pago_impreso", None) or ""),
        categoria=categoria or str(getattr(ext, "categoria_fudo_sugerida", None) or ""),
        caja=caja,
        tiene_qr=bool(tiene_qr),
        es_cuenta_corriente=bool(getattr(ext, "es_cuenta_corriente", False)),
        monto=round(float(m_val or 0.0), 2),
        fecha=f_raw,
        dia_semana=dia_sem,
    )


def _valor_campo(ctx: ContextoRegla, campo: str) -> Any:
    if not hasattr(ctx, campo):
        return ""
    val = getattr(ctx, campo)
    if isinstance(val, bool):
        return "si" if val else "no"
    return val


def _a_numero(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).replace("$", "").strip()
    if "." in s and "," in s:
        if s.rfind(".") > s.rfind(","):
            s = s.replace(",", "")
        else:
            s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def evaluar_condicion(cond: CondicionRegla, ctx: ContextoRegla) -> bool:
    """Evalúa una condición individual contra ContextoRegla."""
    raw = _valor_campo(ctx, cond.campo)
    op = cond.operador
    esperado = cond.valor or ""

    if op == "vacio":
        return raw is None or str(raw).strip() == "" or raw == 0
    if op == "no_vacio":
        return raw is not None and str(raw).strip() != ""

    if op in ("mayor_que", "menor_que"):
        num_actual = _a_numero(raw)
        num_esp = _a_numero(esperado)
        if num_actual is None or num_esp is None:
            return False
        return num_actual > num_esp if op == "mayor_que" else num_actual < num_esp

    if op == "regex":
        try:
            return bool(re.search(esperado, str(raw or ""), re.IGNORECASE))
        except re.error:
            return False

    # Comparaciones de texto normalizadas (sin tildes ni mayúsculas)
    if cond.campo == "cuit":
        act_str = solo_digitos(str(raw or ""))
        esp_str = solo_digitos(esperado)
    else:
        act_str = normalizar_texto(str(raw or ""))
        esp_str = normalizar_texto(esperado)

    if op == "contiene":
        return bool(esp_str) and esp_str in act_str
    if op == "no_contiene":
        return bool(esp_str) and esp_str not in act_str
    if op == "igual":
        if cond.campo == "monto":
            n1, n2 = _a_numero(raw), _a_numero(esperado)
            return n1 is not None and n2 is not None and abs(n1 - n2) < 0.01
        return act_str == esp_str
    if op == "distinto":
        if cond.campo == "monto":
            n1, n2 = _a_numero(raw), _a_numero(esperado)
            return n1 is None or n2 is None or abs(n1 - n2) >= 0.01
        return act_str != esp_str
    if op == "empieza_con":
        return bool(esp_str) and act_str.startswith(esp_str)
    return False


def _combinar(conds: List[CondicionRegla], operador: str, ctx: ContextoRegla, vacio_devuelve: bool) -> bool:
    if not conds:
        return vacio_devuelve
    resultados = [evaluar_condicion(c, ctx) for c in conds]
    if operador.upper() == "OR":
        return any(resultados)
    return all(resultados)


def evaluar_regla(regla: ReglaNegocio, ctx: ContextoRegla) -> Tuple[bool, List[AccionRegla]]:
    """Evalúa SI + EXCEPTO + ENTONCES / SI NO para una regla activa."""
    if not regla.activa or not regla.condiciones_si:
        return False, []

    si_ok = _combinar(regla.condiciones_si, regla.operador_si, ctx, vacio_devuelve=False)
    exc_ok = _combinar(regla.condiciones_excepto, regla.operador_excepto, ctx, vacio_devuelve=False)

    if si_ok and not exc_ok:
        return True, list(regla.acciones_entonces)
    if (not si_ok) and regla.acciones_sino:
        return True, list(regla.acciones_sino)
    return False, []


def _normalizar_lista_reglas(reglas: Iterable[Any]) -> List[ReglaNegocio]:
    out: List[ReglaNegocio] = []
    for r in reglas or ():
        if isinstance(r, ReglaNegocio):
            out.append(r)
        elif isinstance(r, dict):
            out.append(ReglaNegocio.from_dict(r))
    out.sort(key=lambda r: (r.prioridad, r.id or 0))
    return out


def evaluar_reglas_fase_identidad(
    reglas: Iterable[Any],
    ctx: ContextoRegla,
) -> ResultadoReglasIdentidad:
    """Evalúa reglas de Fase A (asignar o excluir proveedores) antes de huella/catálogo."""
    res = ResultadoReglasIdentidad()
    vistos_excl: Set[str] = set()

    for regla in _normalizar_lista_reglas(reglas):
        aplicada, acciones = evaluar_regla(regla, ctx)
        if not aplicada:
            continue

        acciones_id = [a for a in acciones if a.tipo in ACCIONES_IDENTIDAD]
        if not acciones_id:
            continue

        res.reglas_aplicadas.append(regla.nombre)
        for acc in acciones_id:
            if acc.tipo == "asignar_proveedor" and acc.valor and not res.proveedor_asignado:
                res.proveedor_asignado = acc.valor.strip()
                res.notas.append(f"Regla '{regla.nombre}': proveedor asignado -> {res.proveedor_asignado}")
            elif acc.tipo == "excluir_proveedor" and acc.valor:
                norm_v = normalizar_texto(acc.valor)
                if norm_v and norm_v not in vistos_excl:
                    vistos_excl.add(norm_v)
                    res.proveedores_excluidos.append(acc.valor.strip())
                    res.notas.append(f"Regla '{regla.nombre}': proveedor excluido -> {acc.valor.strip()}")

    return res


def evaluar_reglas_fase_carga(
    reglas: Iterable[Any],
    ctx: ContextoRegla,
) -> ResultadoReglasCarga:
    """Evalúa reglas de Fase B (categoría, caja, medio de pago, políticas de fecha, descarte)."""
    res = ResultadoReglasCarga()

    for regla in _normalizar_lista_reglas(reglas):
        aplicada, acciones = evaluar_regla(regla, ctx)
        if not aplicada:
            continue

        acciones_carga = [a for a in acciones if a.tipo in ACCIONES_CARGA]
        if not acciones_carga:
            continue

        if regla.nombre not in res.reglas_aplicadas:
            res.reglas_aplicadas.append(regla.nombre)

        for acc in acciones_carga:
            val = acc.valor.strip()
            if acc.tipo == "asignar_categoria" and val and res.categoria is None:
                res.categoria = val
                res.notas.append(f"Regla '{regla.nombre}': categoría -> {val}")
            elif acc.tipo == "asignar_caja" and val and res.caja is None:
                res.caja = val
                res.notas.append(f"Regla '{regla.nombre}': caja -> {val}")
            elif acc.tipo == "asignar_medio_pago" and val and res.medio_pago is None:
                res.medio_pago = val
                res.notas.append(f"Regla '{regla.nombre}': medio pago -> {val}")
            elif acc.tipo == "asignar_tipo_comprobante" and val and res.tipo_comprobante is None:
                res.tipo_comprobante = val
                res.notas.append(f"Regla '{regla.nombre}': tipo -> {val}")
            elif acc.tipo == "politica_fecha" and val:
                res.politicas_fecha.add(val)
                res.notas.append(f"Regla '{regla.nombre}': política fecha -> {val}")
            elif acc.tipo == "marcar_revisar":
                msg = val or f"Regla '{regla.nombre}' marcó el comprobante para revisión"
                res.motivos_revisar.append(msg)
            elif acc.tipo == "descartar_comprobante":
                res.descartar = True
                res.motivo_descarte = val or f"Descartado automáticamente por regla '{regla.nombre}'"
                res.notas.append(res.motivo_descarte)
            elif acc.tipo == "permitir_duplicado_probable":
                res.permitir_duplicado_probable = True
                res.notas.append(f"Regla '{regla.nombre}': permite duplicado probable")

    return res


def resumir_regla_legible(regla: Any) -> str:
    """Devuelve una descripción legible en español de una regla SI / EXCEPTO / ENTONCES / SI NO."""
    r = regla if isinstance(regla, ReglaNegocio) else ReglaNegocio.from_dict(regla)
    etiq_campos = dict(CAMPOS_REGLA)
    etiq_ops = dict(OPERADORES_REGLA)
    etiq_acc = dict(ACCIONES_CATALOGO)

    def _fmt_cond(c: CondicionRegla) -> str:
        cmp_lbl = etiq_campos.get(c.campo, c.campo)
        op_lbl = etiq_ops.get(c.operador, c.operador)
        if c.operador in ("vacio", "no_vacio"):
            return f"{cmp_lbl} {op_lbl}"
        return f"{cmp_lbl} {op_lbl} '{c.valor}'"

    def _fmt_acc(a: AccionRegla) -> str:
        acc_lbl = etiq_acc.get(a.tipo, a.tipo)
        return f"{acc_lbl}: {a.valor}" if a.valor else acc_lbl

    join_si = " Y " if r.operador_si == "AND" else " O "
    txt = "SI " + (join_si.join(_fmt_cond(c) for c in r.condiciones_si) or "(sin condiciones)")
    if r.condiciones_excepto:
        join_ex = " O " if r.operador_excepto == "OR" else " Y "
        txt += " EXCEPTO (" + join_ex.join(_fmt_cond(c) for c in r.condiciones_excepto) + ")"
    txt += " -> " + (", ".join(_fmt_acc(a) for a in r.acciones_entonces) or "(sin acción)")
    if r.acciones_sino:
        txt += " | SI NO -> " + ", ".join(_fmt_acc(a) for a in r.acciones_sino)
    return txt


def simular_regla_en_historial(regla: Any, memoria: Any, limite: int = 100) -> List[Dict[str, Any]]:
    """Prueba una regla contra los comprobantes guardados en memoria.db sin modificar nada."""
    r = regla if isinstance(regla, ReglaNegocio) else ReglaNegocio.from_dict(regla)
    comp_rows = memoria.listar_comprobantes(limite=limite)
    todos_arts = memoria.consultar_todos_los_articulos(limite=limite * 10)
    arts_por_hash: Dict[str, List[str]] = {}
    for it in todos_arts:
        arts_por_hash.setdefault(it.comprobante_hash, []).append(it.producto_original)

    coincidencias: List[Dict[str, Any]] = []
    for comp in comp_rows:
        h = comp.get("hash") or ""
        arts_txt = " | ".join(arts_por_hash.get(h, []))
        f_str = comp.get("fecha") or comp.get("fecha_iso") or ""
        f_obj = parsear_fecha(f_str)
        dia_sem = _DIAS_ES[f_obj.weekday()] if f_obj else ""
        ctx = ContextoRegla(
            proveedor=comp.get("proveedor_display") or "",
            razon_social=comp.get("proveedor_display") or "",
            cuit=solo_digitos(comp.get("cuit")),
            articulos_texto=arts_txt,
            comentario=comp.get("comentario") or arts_txt,
            archivo=comp.get("archivo") or "",
            tipo_comprobante=comp.get("tipo") or "",
            numero_comprobante=comp.get("numero_norm") or "",
            medio_pago=comp.get("medio_pago") or "",
            categoria=comp.get("categoria") or "",
            caja=comp.get("caja") or "",
            monto=float(comp.get("monto") or 0.0),
            fecha=f_str,
            dia_semana=dia_sem,
        )
        # En simulación evaluamos si coincide el bloque SI (sin aplicar SI NO en todo el histórico)
        regla_sim = ReglaNegocio(
            nombre=r.nombre,
            activa=True,
            prioridad=r.prioridad,
            operador_si=r.operador_si,
            condiciones_si=r.condiciones_si,
            operador_excepto=r.operador_excepto,
            condiciones_excepto=r.condiciones_excepto,
            acciones_entonces=r.acciones_entonces,
            acciones_sino=[],
        )
        ok, acciones = evaluar_regla(regla_sim, ctx)
        if ok:
            coincidencias.append({
                "fecha": comp.get("fecha") or comp.get("fecha_iso") or "",
                "proveedor": comp.get("proveedor_display") or "",
                "monto": float(comp.get("monto") or 0.0),
                "archivo": comp.get("archivo") or "",
                "acciones": [f"{a.tipo}: {a.valor}" if a.valor else a.tipo for a in acciones],
            })
    return coincidencias
