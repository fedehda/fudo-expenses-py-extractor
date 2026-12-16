"""Pruebas unitarias para memoria, autocorrección aproximada y verificación de CUIT."""
from datetime import date
from pathlib import Path
import tempfile

from PIL import Image

from fudo.catalogo import CatalogoFudo
from fudo.esquema import Articulo, ExtraccionComprobante, TipoDocumento
from fudo.extractores import ResultadoIA
from fudo.memoria import Memoria
from fudo.router import RouterTickets
from fudo.validaciones import cuit_valido


class _MotorMock:
    disponible = True

    def __init__(self, extracciones):
        self._extracciones = list(extracciones)
        self._idx = 0

    def extraer(self, datos, mime, prompt):
        ext = self._extracciones[min(self._idx, len(self._extracciones) - 1)]
        self._idx += 1
        return ResultadoIA(extraccion=ext, motor="GEMINI:mock")


def _crear_img(ruta: Path, color=(235, 235, 235)):
    Image.new("RGB", (60, 60), color=color).save(ruta, format="JPEG")


def test_buscar_por_cuit_aproximado_y_desempate():
    # CUITs válidos módulo 11: 20111111112 y 30500001735
    c1 = "20111111112"
    c2 = "30500001735"
    assert cuit_valido(c1) and cuit_valido(c2)

    with tempfile.TemporaryDirectory() as tmpdir:
        mem = Memoria(Path(tmpdir) / "cuit.db")
        mem.guardar_proveedor(
            cuit=c1,
            razon_social="Distribuidora Uno",
            proveedor_fudo="Distribuidora Uno",
            categoria="Insumos",
            caja="Principal",
            medio_pago="Efectivo",
            confirmado=True,
        )
        mem.guardar_proveedor(
            cuit=c2,
            razon_social="Distribuidora Dos",
            proveedor_fudo="Distribuidora Dos",
            categoria="Insumos",
            caja="Principal",
            medio_pago="Efectivo",
            confirmado=True,
        )

        # 1 dígito mal leído por OCR (último dígito 2 -> 9)
        hit = mem.buscar_por_cuit_aproximado("20-11111111-9", max_distancia=2)
        assert hit is not None
        prov, dist = hit
        assert prov["proveedor_fudo"] == "Distribuidora Uno"
        assert dist == 1

        # 2 dígitos mal leídos
        hit2 = mem.buscar_por_cuit_aproximado("30500009739", max_distancia=2)
        assert hit2 is not None
        assert hit2[0]["proveedor_fudo"] == "Distribuidora Dos"
        assert hit2[1] == 2

        # Demasiado distinto -> None
        assert mem.buscar_por_cuit_aproximado("27999999991", max_distancia=2) is None


def test_router_autocorrige_y_autocompleta_cuit_y_detecta_discrepancia():
    cuit_real = "20111111112"
    cuit_otro_valido = "30500001735"
    assert cuit_valido(cuit_real) and cuit_valido(cuit_otro_valido)

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        mem = Memoria(tmp / "router_cuit.db")
        cat = CatalogoFudo()
        mem.guardar_proveedor(
            cuit=cuit_real,
            razon_social="Proveedor Fiel",
            proveedor_fudo="Proveedor Fiel",
            categoria="Mercadería",
            caja="Principal",
            medio_pago="Efectivo",
            confirmado=True,
        )

        hoy = date.today().isoformat()
        img1 = tmp / "f1.jpg"
        img2 = tmp / "f2.jpg"
        img3 = tmp / "f3.jpg"
        _crear_img(img1, (200, 200, 200))
        _crear_img(img2, (210, 210, 210))
        _crear_img(img3, (220, 220, 220))

        # 1. Factura sin nombre pero con CUIT mal leído (1 dígito) -> identifica y autocorrige
        ext1 = ExtraccionComprobante(
            tipo_documento=TipoDocumento.factura_electronica,
            tiene_nombre_emisor=False,
            cuit_emisor="20-11111111-9",
            fecha_emision=hoy,
            tipo_comprobante="Factura B",
            numero_comprobante="0001-00000001",
            monto_total=12000.0,
            articulos=[Articulo(descripcion="Aceite", importe=12000.0)],
        )
        # 2. Factura con nombre conocido pero sin CUIT legible -> autocompleta desde memoria
        ext2 = ExtraccionComprobante(
            tipo_documento=TipoDocumento.factura_electronica,
            tiene_nombre_emisor=True,
            razon_social="Proveedor Fiel",
            cuit_emisor=None,
            fecha_emision=hoy,
            tipo_comprobante="Factura B",
            numero_comprobante="0001-00000002",
            monto_total=15000.0,
            articulos=[Articulo(descripcion="Harina", importe=15000.0)],
        )
        # 3. Factura con nombre conocido pero CUIT válido distinto -> alerta discrepancia
        ext3 = ExtraccionComprobante(
            tipo_documento=TipoDocumento.factura_electronica,
            tiene_nombre_emisor=True,
            razon_social="Proveedor Fiel",
            cuit_emisor=cuit_otro_valido,
            fecha_emision=hoy,
            tipo_comprobante="Factura B",
            numero_comprobante="0001-00000003",
            monto_total=18000.0,
            articulos=[Articulo(descripcion="Azúcar", importe=18000.0)],
        )

        router = RouterTickets(catalogo=cat, memoria=mem, motor_ia=_MotorMock([ext1, ext2, ext3]))

        r1 = router.procesar(img1, lote_id="l_cuit")
        assert r1.estado == "OK"
        assert r1.fila_gastos["proveedor"] == "Proveedor Fiel"
        assert r1.extraccion.cuit_emisor == cuit_real

        r2 = router.procesar(img2, lote_id="l_cuit")
        assert r2.estado == "OK"
        assert r2.extraccion.cuit_emisor == cuit_real

        r3 = router.procesar(img3, lote_id="l_cuit")
        assert r3.estado == "REVISAR"
        assert any("difiere del guardado" in m for m in r3.motivos)
