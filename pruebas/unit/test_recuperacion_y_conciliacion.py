from pathlib import Path
from unittest.mock import patch

from fudo.fudo_api import (
    ClienteFudoAPI,
    GastoFudo,
    _normalizar_gasto_jsonapi,
    conciliar_comprobantes_con_fudo,
)
from fudo.memoria import Memoria


def test_lote_incompleto_tracking_y_recuperacion(tmp_path: Path):
    mem = Memoria(tmp_path / "memoria.db")

    assert mem.obtener_ultimo_lote_incompleto() is None

    mem.iniciar_lote(
        "gui_20261223_120000",
        origen="gui",
        dir_in="/tmp/in",
        dir_out="/tmp/out",
        archivos_total=5,
    )
    mem.actualizar_progreso_lote("gui_20261223_120000", archivos_procesados=2)

    mem.registrar_comprobante(
        h="hash1",
        cuit="20111111112",
        tipo="Factura B",
        numero_norm="0001-00001234",
        fecha="23-12-2026",
        monto=45000.0,
        archivo="t1.jpg",
        lote="gui_20261223_120000",
        proveedor_id=None,
        proveedor_nombre="Abuelo Francisco",
    )

    inc = mem.obtener_ultimo_lote_incompleto()
    assert inc is not None
    assert inc["lote_id"] == "gui_20261223_120000"
    assert inc["archivos_total"] == 5
    assert inc["archivos_procesados"] == 2
    assert inc["comprobantes_guardados"] == 1

    comps = mem.listar_comprobantes_lote("gui_20261223_120000")
    assert len(comps) == 1
    assert comps[0]["archivo"] == "t1.jpg"
    assert comps[0]["proveedor_display"] == "Abuelo Francisco"

    mem.finalizar_lote("gui_20261223_120000", ruta_excel="/tmp/out/rec.xlsx", estado="EXCEL_RECUPERADO")
    assert mem.obtener_ultimo_lote_incompleto() is None


def test_lote_descartado_no_aparece_incompleto(tmp_path: Path):
    mem = Memoria(tmp_path / "memoria.db")
    mem.iniciar_lote("cli_1", origen="cli", archivos_total=3)
    mem.descartar_lote_incompleto("cli_1")
    assert mem.obtener_ultimo_lote_incompleto() is None


def test_normalizar_gasto_jsonapi_con_included():
    item = {
        "id": "99",
        "type": "expense",
        "attributes": {
            "date": "2026-12-23",
            "amount": 12500.5,
            "receiptNumber": "0001-00004321",
            "description": "Compra diaria",
            "status": "PAID",
        },
        "relationships": {
            "provider": {"data": {"type": "provider", "id": "p1"}},
            "expenseCategory": {"data": {"type": "expense-category", "id": "c1"}},
        },
    }
    incl = {
        ("provider", "p1"): {"id": "p1", "type": "provider", "attributes": {"name": "Verdulería Central"}},
        ("expense-category", "c1"): {"id": "c1", "type": "expense-category", "attributes": {"name": "Verdulería"}},
    }
    g = _normalizar_gasto_jsonapi(item, incl)
    assert g is not None
    assert g.fudo_id == "99"
    assert g.fecha_iso == "2026-12-23"
    assert g.monto == 12500.5
    assert g.numero_comprobante == "0001-00004321"
    assert g.proveedor_nombre == "Verdulería Central"
    assert g.categoria == "Verdulería"
    assert g.estado == "PAID"


def test_listar_gastos_mock_y_real():
    cli_mock = ClienteFudoAPI(mock_mode=True)
    mock_gastos = cli_mock.listar_gastos()
    assert len(mock_gastos) >= 1

    cli = ClienteFudoAPI(api_key="k", api_secret="s", mock_mode=False)
    fake_data = [
        {
            "id": "1",
            "type": "expense",
            "attributes": {"date": "2026-12-20", "amount": 5000, "receiptNumber": "0001-111"},
            "relationships": {"provider": {"data": {"type": "provider", "id": "p1"}}},
        },
        {
            "id": "2",
            "type": "expense",
            "attributes": {"date": "2026-11-15", "amount": 9000, "receiptNumber": "0001-222"},
        },
    ]
    fake_incl = [{"id": "p1", "type": "provider", "attributes": {"name": "Proveedor Uno"}}]
    with patch.object(cli, "_get_paginado", return_value=(fake_data, fake_incl)):
        gastos = cli.listar_gastos(desde_iso="2026-12-01", hasta_iso="2026-12-31")
    assert len(gastos) == 1
    assert gastos[0].fudo_id == "1"
    assert gastos[0].proveedor_nombre == "Proveedor Uno"


def test_conciliar_comprobantes_con_fudo():
    locales = [
        {
            "hash": "a",
            "fecha_iso": "2026-12-20",
            "monto": 10000.0,
            "numero_norm": "0001-00001234",
            "proveedor_display": "Abuelo Francisco",
            "archivo": "t1.jpg",
        },
        {
            "hash": "b",
            "fecha_iso": "2026-12-21",
            "monto": 5500.0,
            "numero_norm": "",
            "proveedor_display": "Verdulería Central",
            "archivo": "t2.jpg",
        },
        {
            "hash": "c",
            "fecha_iso": "2026-12-23",
            "monto": 32000.0,
            "numero_norm": "0003-00009999",
            "proveedor_display": "Lácteos del Norte",
            "archivo": "t3.jpg",
        },
    ]
    fudo_gastos = [
        GastoFudo("e1", "2026-12-20", 10000.0, "p1", "Abuelo Francisco", "1234"),
        GastoFudo("e2", "2026-12-21", 5500.0, "p2", "Verduleria Central", ""),
        GastoFudo("e3", "2026-12-19", 7777.0, "p3", "Otro Proveedor", "555"),
    ]

    res = conciliar_comprobantes_con_fudo(locales, fudo_gastos)
    assert len(res["coincidentes"]) == 2
    assert len(res["faltantes"]) == 1
    assert res["faltantes"][0]["archivo"] == "t3.jpg"
    assert len(res["solo_en_fudo"]) == 1
    assert res["solo_en_fudo"][0].fudo_id == "e3"


def test_normalizar_gasto_montos_variados():
    g1 = _normalizar_gasto_jsonapi(
        {"id": "10", "type": "expense", "attributes": {"date": "2026-12-23", "amount": -12000.0}}
    )
    assert g1 is not None and g1.monto == 12000.0

    g2 = _normalizar_gasto_jsonapi(
        {"id": "11", "type": "expense", "attributes": {"dueDate": "2026-12-23T00:00:00Z", "total": "1.758.260,00"}}
    )
    assert g2 is not None and g2.monto == 1758260.0 and g2.fecha_iso == "2026-12-23"


def test_listar_gastos_reintenta_si_solo_ids_y_completa_proveedor():
    from fudo.fudo_api import ProveedorFudo

    cli = ClienteFudoAPI(api_key="k", api_secret="s", mock_mode=False)
    solo_ids = [{"id": "1", "type": "expense"}]
    con_attrs = [
        {
            "id": "1",
            "type": "expense",
            "attributes": {"date": "2026-12-23", "amount": 12000.0, "receiptNumber": "112077"},
            "relationships": {"provider": {"data": {"type": "provider", "id": "p9"}}},
        }
    ]
    llamadas = []

    def fake_get(ruta, page_size=250, max_paginas=10):
        llamadas.append(ruta)
        if len(llamadas) == 1:
            return solo_ids, []
        return con_attrs, []

    with (
        patch.object(cli, "_get_paginado", side_effect=fake_get),
        patch.object(cli, "listar_proveedores", return_value=[ProveedorFudo("p9", "Abuelo Francisco")]),
    ):
        gastos = cli.listar_gastos(desde_iso="2026-12-01", hasta_iso="2026-12-31")

    assert len(llamadas) == 2
    assert len(gastos) == 1
    assert gastos[0].monto == 12000.0
    assert gastos[0].proveedor_nombre == "Abuelo Francisco"
    assert cli.ultimo_diag_gastos["con_fecha"] == 1
    assert cli.ultimo_diag_gastos["con_monto"] == 1
    assert cli.ultimo_diag_gastos["con_proveedor"] == 1
    assert len(cli.ultimo_diag_gastos["intentos"]) == 2


def test_conciliar_detecta_posibles_diferencias_de_escala():
    locales = [
        {
            "hash": "g1",
            "fecha_iso": "2026-12-06",
            "monto": 1968.0,
            "numero_norm": "",
            "proveedor_display": "Giron (LECHE)",
            "archivo": "20261206_giron_leche.jpeg",
        },
        {
            "hash": "g2",
            "fecha_iso": "2026-12-02",
            "monto": 3843.9,
            "numero_norm": "",
            "proveedor_display": "Argentina Carnes",
            "archivo": "20261202_argentina_carnes.jpeg",
        },
        {
            "hash": "g3",
            "fecha_iso": "2026-12-10",
            "monto": 10000.0,
            "numero_norm": "",
            "proveedor_display": "Otro Prov",
            "archivo": "otro.jpeg",
        },
        {
            "hash": "g4",
            "fecha_iso": "2026-12-11",
            "monto": 50000.0,
            "numero_norm": "",
            "proveedor_display": "Prov Grande",
            "archivo": "grande.jpeg",
        },
    ]
    fudo_gastos = [
        GastoFudo("e1", "2026-12-06", 196800.0, "p1", "Giron (LECHE)", ""),
        GastoFudo("e2", "2026-12-02", 38439.0, "p2", "Argentina Carnes", ""),
        GastoFudo("e3", "2026-12-10", 999999.0, "p3", "Distinto", ""),
        GastoFudo("e4", "2026-12-11", 500.0, "p4", "Prov Grande", ""),
    ]

    res = conciliar_comprobantes_con_fudo(locales, fudo_gastos)
    assert len(res["coincidentes"]) == 0
    assert len(res["posibles_escala"]) == 3
    por_hash = {x["local"]["hash"]: x for x in res["posibles_escala"]}
    assert por_hash["g1"]["factor"] == 100.0
    assert por_hash["g1"]["motivo"] == "posible escala ×100"
    assert por_hash["g2"]["factor"] == 10.0
    assert por_hash["g2"]["motivo"] == "posible escala ×10"
    assert por_hash["g4"]["factor"] == 0.01
    assert por_hash["g4"]["motivo"] == "posible escala ÷100"
    assert len(res["faltantes"]) == 1
    assert res["faltantes"][0]["hash"] == "g3"
    assert len(res["solo_en_fudo"]) == 1
    assert res["solo_en_fudo"][0].fudo_id == "e3"


