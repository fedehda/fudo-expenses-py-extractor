"""Pruebas unitarias para el motor declarativo de reglas y exclusión de proveedores."""
from fudo.esquema import Articulo, ExtraccionComprobante, Huella, TipoDocumento
from fudo.huella import rankear, senales_de
from fudo.reglas import (
    AccionRegla,
    CondicionRegla,
    ContextoRegla,
    ReglaNegocio,
    evaluar_regla,
    evaluar_reglas_fase_carga,
    evaluar_reglas_fase_identidad,
    resumir_regla_legible,
)


def test_regla_and_or_excepto_y_sino():
    regla = ReglaNegocio(
        nombre="Panadería por defecto salvo facturas especiales",
        prioridad=10,
        operador_si="OR",
        condiciones_si=[
            CondicionRegla("articulos_texto", "contiene", "medialunas"),
            CondicionRegla("articulos_texto", "contiene", "pan frances"),
        ],
        operador_excepto="AND",
        condiciones_excepto=[
            CondicionRegla("monto", "mayor_que", "500000"),
            CondicionRegla("tiene_qr", "igual", "si"),
        ],
        acciones_entonces=[
            AccionRegla("asignar_proveedor", "Panadería La Nueva"),
            AccionRegla("excluir_proveedor", "Distribuidora Mayorista"),
        ],
        acciones_sino=[
            AccionRegla("asignar_categoria", "Compras y proveedores"),
        ],
    )

    # Caso 1: Cumple SI, no cumple EXCEPTO -> aplica ENTONCES
    ctx1 = ContextoRegla(articulos_texto="10 kg Pan Francés", monto=15000.0, tiene_qr=False)
    ok1, acc1 = evaluar_regla(regla, ctx1)
    assert ok1 is True
    assert [a.tipo for a in acc1] == ["asignar_proveedor", "excluir_proveedor"]

    # Caso 2: Cumple SI y cumple EXCEPTO -> se anula (no dispara ENTONCES)
    ctx2 = ContextoRegla(articulos_texto="Medialunas x 500", monto=600000.0, tiene_qr=True)
    ok2, acc2 = evaluar_regla(regla, ctx2)
    assert ok2 is False
    assert acc2 == []

    # Caso 3: No cumple SI -> ejecuta SI NO (ELSE)
    ctx3 = ContextoRegla(articulos_texto="Gaseosa Cola 2.25L", monto=20000.0)
    ok3, acc3 = evaluar_regla(regla, ctx3)
    assert ok3 is True
    assert [a.tipo for a in acc3] == ["asignar_categoria"]

    resumen = resumir_regla_legible(regla)
    assert "EXCEPTO" in resumen and "SI NO" in resumen


def test_exclusion_de_proveedor_filtra_huella_y_fase_identidad():
    ext = ExtraccionComprobante(
        tipo_documento=TipoDocumento.remito,
        tiene_nombre_emisor=False,
        articulos=[Articulo(descripcion="Medialunas de manteca")],
        huella=Huella(telefonos=["1155551234"]),
    )
    regla_excl = ReglaNegocio(
        nombre="Si trae medialunas NO es Carnicería Don Pepe",
        prioridad=5,
        condiciones_si=[CondicionRegla("articulos_texto", "contiene", "medialuna")],
        acciones_entonces=[
            AccionRegla("excluir_proveedor", "Carnicería Don Pepe"),
        ],
    )

    ctx = ContextoRegla(articulos_texto="Medialunas de manteca", monto=12000.0)
    res_id = evaluar_reglas_fase_identidad([regla_excl], ctx)
    assert "Carnicería Don Pepe" in res_id.proveedores_excluidos

    # Ambos proveedores comparten un teléfono o señal en memoria; al excluir Carnicería debe quedar solo Panadería
    sen_ticket = senales_de(ext)
    memoria_sim = {
        1: ("Carnicería Don Pepe", {"telefono": {"55551234"}}),
        2: ("Panadería El Sol", {"telefono": {"55551234"}, "items": {"medialunas"}}),
    }
    ranking = rankear(sen_ticket, memoria_sim, top=3, excluir_nombres=set(res_id.proveedores_excluidos))
    assert len(ranking) == 1
    assert ranking[0].nombre == "Panadería El Sol"


def test_reglas_fase_carga_contable_y_descarte():
    regla_caja = ReglaNegocio(
        nombre="Sábados van a Caja Fin de Semana",
        prioridad=20,
        condiciones_si=[
            CondicionRegla("dia_semana", "igual", "sabado"),
            CondicionRegla("proveedor", "no_vacio", ""),
        ],
        acciones_entonces=[
            AccionRegla("asignar_caja", "Caja Fin de Semana"),
            AccionRegla("politica_fecha", "fecha_pago_vacia"),
        ],
    )
    regla_desc = ReglaNegocio(
        nombre="Descartar presupuesto interno",
        prioridad=10,
        condiciones_si=[CondicionRegla("comentario", "regex", r"no\s+valido\s+como\s+factura")],
        acciones_entonces=[AccionRegla("descartar_comprobante", "Documento interno")],
    )

    ctx_sab = ContextoRegla(proveedor="Verdulería", dia_semana="sabado", comentario="Tomate 10kg")
    res_carga = evaluar_reglas_fase_carga([regla_caja, regla_desc], ctx_sab)
    assert res_carga.descartar is False
    assert res_carga.caja == "Caja Fin de Semana"
    assert "fecha_pago_vacia" in res_carga.politicas_fecha

    ctx_pres = ContextoRegla(proveedor="X", comentario="Documento no valido como factura interna")
    res_desc = evaluar_reglas_fase_carga([regla_caja, regla_desc], ctx_pres)
    assert res_desc.descartar is True
    assert "Documento interno" in res_desc.motivo_descarte
