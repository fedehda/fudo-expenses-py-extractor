"""Pruebas unitarias para detección de saldos anteriores y flujo interactivo con memoria."""
from datetime import date
from pathlib import Path
import tempfile

from PIL import Image

from fudo.catalogo import CatalogoFudo
from fudo.esquema import Articulo, ExtraccionComprobante, Huella, TipoDocumento
from fudo.extractores import ResultadoIA
from fudo.memoria import Memoria
from fudo.router import RouterTickets
from fudo.validaciones import analizar_saldo_anterior


def _crear_imagen_prueba(ruta: Path, color=(240, 240, 240)):
    img = Image.new("RGB", (200, 300), color=color)
    img.save(ruta, format="JPEG")


class _MotorIAMock:
    """Simula respuestas de IA sin realizar llamadas de red."""

    def __init__(self, respuestas):
        self.respuestas = list(respuestas)
        self.llamadas = 0
        self.disponible = True

    def extraer(self, datos: bytes, mime: str, prompt: str) -> ResultadoIA:
        ext = self.respuestas[self.llamadas]
        self.llamadas += 1
        return ResultadoIA(extraccion=ext, motor="GEMINI:mock")


def test_saldo_anterior_ya_separado_por_ia():
    ext = ExtraccionComprobante(
        tipo_documento=TipoDocumento.remito,
        tiene_nombre_emisor=True,
        razon_social="Carnes Norte",
        fecha_emision=date.today().isoformat(),
        tipo_comprobante="Remito",
        numero_comprobante="0001-00001234",
        monto_total=85000.0,
        es_cuenta_corriente=True,
        saldo_anterior=120000.0,
        saldo_actual=205000.0,
        evidencia_saldo_anterior="Saldo anterior: $120.000,00 | Saldo actual: $205.000,00",
        articulos=[
            Articulo(descripcion="Asado novillo", cantidad="5 kg", cantidad_numerica=5.0, importe=50000.0),
            Articulo(descripcion="Vacío", cantidad="3 kg", cantidad_numerica=3.0, importe=35000.0),
        ],
    )
    res = analizar_saldo_anterior(ext, tiene_qr=False)
    assert res.monto_compra_sugerido == 85000.0
    assert res.monto_con_saldo == 205000.0
    assert res.saldo_anterior == 120000.0
    assert res.fue_ajustado is False
    assert res.es_cuenta_corriente is True
    assert len(res.articulos_limpios) == 2
    assert res.alertas and "Saldo anterior en cuenta corriente" in res.alertas[0]


def test_saldo_anterior_sumado_en_monto_total_se_corrige():
    ext = ExtraccionComprobante(
        tipo_documento=TipoDocumento.remito,
        tiene_nombre_emisor=True,
        razon_social="Abuelo Francisco",
        fecha_emision=date.today().isoformat(),
        tipo_comprobante="Remito",
        numero_comprobante="0001-00002222",
        monto_total=205000.0,  # La IA confundió el saldo actual con la compra del día
        es_cuenta_corriente=True,
        saldo_anterior=120000.0,
        saldo_actual=205000.0,
        articulos=[
            Articulo(descripcion="Pan mignon", cantidad="20 kg", cantidad_numerica=20.0, importe=45000.0),
            Articulo(descripcion="Medialunas", cantidad="10 doc", cantidad_numerica=10.0, importe=40000.0),
        ],
    )
    res = analizar_saldo_anterior(ext, tiene_qr=False)
    assert res.fue_ajustado is True
    assert res.monto_compra_sugerido == 85000.0
    assert res.monto_con_saldo == 205000.0
    assert res.alertas and "se separó la compra actual" in res.alertas[0]


def test_saldo_anterior_filtrado_de_articulos():
    ext = ExtraccionComprobante(
        tipo_documento=TipoDocumento.remito,
        tiene_nombre_emisor=False,
        fecha_emision=date.today().isoformat(),
        tipo_comprobante="Remito",
        monto_total=85000.0,
        articulos=[
            Articulo(descripcion="Saldo anterior al 15/11", importe=120000.0),
            Articulo(descripcion="Tomate perita", cantidad="10 kg", cantidad_numerica=10.0, importe=45000.0),
            Articulo(descripcion="Papa negra", cantidad="20 kg", cantidad_numerica=20.0, importe=40000.0),
        ],
    )
    res = analizar_saldo_anterior(ext, tiene_qr=False)
    assert len(res.articulos_limpios) == 2
    assert len(res.articulos_filtrados) == 1
    assert all("saldo" not in a.descripcion.lower() for a in res.articulos_limpios)
    assert res.saldo_anterior == 120000.0
    assert res.es_cuenta_corriente is True
    assert res.monto_compra_sugerido == 85000.0


def test_saldo_anterior_factura_a_con_iva():
    ext = ExtraccionComprobante(
        tipo_documento=TipoDocumento.factura_electronica,
        tiene_nombre_emisor=True,
        razon_social="Distribuidora Norte SRL",
        fecha_emision=date.today().isoformat(),
        tipo_comprobante="Factura A",
        numero_comprobante="0001-00003333",
        monto_total=171000.0,  # 100.000 * 1.21 = 121.000 + 50.000 saldo anterior
        es_cuenta_corriente=True,
        saldo_anterior=50000.0,
        articulos=[
            Articulo(descripcion="Aceite girasol", cantidad="10", importe=60000.0),
            Articulo(descripcion="Harina 000", cantidad="10", importe=40000.0),
        ],
    )
    res = analizar_saldo_anterior(ext, tiene_qr=False)
    assert res.fue_ajustado is True
    assert res.monto_compra_sugerido == 121000.0
    assert res.monto_con_saldo == 171000.0


def test_saldo_anterior_con_qr_arca_no_resta_total():
    ext = ExtraccionComprobante(
        tipo_documento=TipoDocumento.factura_electronica,
        tiene_nombre_emisor=True,
        cuit_emisor="30709497401",
        fecha_emision=date.today().isoformat(),
        tipo_comprobante="Factura A",
        numero_comprobante="0004-00001284",
        monto_total=85000.0,
        es_cuenta_corriente=True,
        saldo_anterior=120000.0,
        saldo_actual=205000.0,
        articulos=[
            Articulo(descripcion="Queso barra", cantidad="10 kg", importe=85000.0),
        ],
    )
    res = analizar_saldo_anterior(ext, tiene_qr=True)
    assert res.fue_ajustado is False
    assert res.monto_compra_sugerido == 85000.0
    assert res.monto_con_saldo == 205000.0
    assert res.alertas and "total fiscal QR" in res.alertas[0]


def test_comprobante_normal_sin_saldo_anterior():
    ext = ExtraccionComprobante(
        tipo_documento=TipoDocumento.tique_fiscal,
        tiene_nombre_emisor=True,
        razon_social="Mayorista Centro",
        fecha_emision=date.today().isoformat(),
        tipo_comprobante="Factura B",
        numero_comprobante="0002-00009999",
        monto_total=25000.0,
        articulos=[
            Articulo(descripcion="Sal fina", importe=5000.0),
            Articulo(descripcion="Salsa de tomate", importe=20000.0),
        ],
    )
    res = analizar_saldo_anterior(ext, tiene_qr=False)
    assert res.es_cuenta_corriente is False
    assert res.fue_ajustado is False
    assert res.saldo_anterior is None
    assert len(res.articulos_limpios) == 2
    assert res.alertas == []


def test_router_deferir_y_aprendizaje_intra_lote():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        mem = Memoria(tmp / "test.db")
        cat = CatalogoFudo()

        img1 = tmp / "remito1.jpg"
        img2 = tmp / "remito2.jpg"
        _crear_imagen_prueba(img1, color=(240, 240, 240))
        _crear_imagen_prueba(img2, color=(200, 210, 220))  # Hash distinto

        hoy = date.today().isoformat()
        ext1 = ExtraccionComprobante(
            tipo_documento=TipoDocumento.remito,
            tiene_nombre_emisor=False,
            fecha_emision=hoy,
            tipo_comprobante="Remito",
            numero_comprobante="0001-00000101",
            monto_total=205000.0,  # IA incluyó saldo anterior por error
            es_cuenta_corriente=True,
            saldo_anterior=120000.0,
            saldo_actual=205000.0,
            articulos=[
                Articulo(descripcion="Saldo anterior", importe=120000.0),
                Articulo(descripcion="Tomate perita", cantidad="10 kg", cantidad_numerica=10.0, importe=50000.0),
                Articulo(descripcion="Lechuga criolla", cantidad="7 kg", cantidad_numerica=7.0, importe=35000.0),
            ],
            huella=Huella(telefonos=["3874123456"], alias_cbu=["verduras.norte.mp"], texto_encabezado="Feria Puesto 12"),
        )
        # Segundo comprobante del mismo lote: sin nombre, sin saldo anterior, misma huella telefónica + alias
        ext2 = ExtraccionComprobante(
            tipo_documento=TipoDocumento.remito,
            tiene_nombre_emisor=False,
            fecha_emision=hoy,
            tipo_comprobante="Remito",
            numero_comprobante="0001-00000102",
            monto_total=45000.0,
            articulos=[
                Articulo(descripcion="Tomate perita", cantidad="9 kg", cantidad_numerica=9.0, importe=45000.0),
            ],
            huella=Huella(telefonos=["3874123456"], alias_cbu=["verduras.norte.mp"], texto_encabezado="Feria Puesto 12"),
        )

        motor = _MotorIAMock([ext1, ext2])
        router = RouterTickets(catalogo=cat, memoria=mem, motor_ia=motor)

        # 1. Procesar ticket 1 en modo interactivo diferido
        res1 = router.procesar(img1, lote_id="lote_test", deferir_si_revisar=True)
        assert res1.estado == "REVISAR"
        assert res1.persistido is False
        assert res1.saldo_anterior == 120000.0
        assert res1.fila_gastos["monto"] == 85000.0
        assert res1.fila_gastos["medio_pago"] == "Cta. Cte."
        assert len(res1.extraccion.articulos) == 2  # "Saldo anterior" fue eliminado
        # Todavía NO escribió en la BD
        assert mem.hash_procesado(res1.hash_sha256) is None
        assert mem.listar_proveedores_memoria() == []
        assert mem.consultar_todos_los_articulos() == []

        # 2. Usuario confirma en el pop-up corrigiendo proveedor a "Verdulería Central"
        router.aplicar_correccion_y_persistir(
            res1,
            correcciones={
                "proveedor": "Verdulería Central",
                "categoria": "Verdulería",
                "medio_pago": "Cta. Cte.",
                "caja": "Principal",
                "monto": 85000.0,
                "fecha": res1.fila_gastos["fecha"],
                "tipo_comprobante": "Remito",
                "numero_comprobante": "0001-00000101",
                "comentario": res1.fila_gastos["comentario"],
                "saldo_anterior": 120000.0,
            },
            lote_id="lote_test",
            recordar_en_memoria=True,
        )
        assert res1.estado == "OK"
        assert res1.persistido is True
        comp_db = mem.obtener_comprobante(res1.hash_sha256)
        assert comp_db is not None
        assert comp_db["saldo_anterior"] == 120000.0
        assert comp_db["monto"] == 85000.0
        prov_db = mem.buscar_por_nombre("Verdulería Central")
        assert prov_db is not None and prov_db["confirmado"] == 1

        # 3. Segundo ticket del mismo lote ya reconoce automáticamente al proveedor y pasa OK
        res2 = router.procesar(img2, lote_id="lote_test", deferir_si_revisar=True)
        assert res2.estado == "OK"
        assert res2.fila_gastos["proveedor"] == "Verdulería Central"
        assert res2.fila_gastos["categoria"] == "Verdulería"
        assert res2.persistido is True


def test_router_descartar_no_persiste():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        mem = Memoria(tmp / "test_disc.db")
        cat = CatalogoFudo()

        img = tmp / "dudoso.jpg"
        _crear_imagen_prueba(img)

        ext = ExtraccionComprobante(
            tipo_documento=TipoDocumento.ticket_no_fiscal,
            tiene_nombre_emisor=False,
            fecha_emision=date.today().isoformat(),
            tipo_comprobante="Remito",
            monto_total=0.0,
            articulos=[],
        )
        router = RouterTickets(catalogo=cat, memoria=mem, motor_ia=_MotorIAMock([ext]))
        res = router.procesar(img, lote_id="lote_disc", deferir_si_revisar=True)

        assert res.estado == "REVISAR"
        assert res.persistido is False
        assert mem.hash_procesado(res.hash_sha256) is None
        assert mem.listar_proveedores_memoria() == []
        assert mem.consultar_todos_los_articulos() == []
