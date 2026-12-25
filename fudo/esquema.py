"""Esquemas Pydantic que se piden a los modelos de IA."""
from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, Field


class TipoDocumento(str, Enum):
    factura_electronica = "factura_electronica"   # Factura A/B/C impresa por sistema, con CAE y/o QR
    factura_manual = "factura_manual"             # Factura de talonario preimpreso completada a mano
    tique_fiscal = "tique_fiscal"                 # Ticket de controlador fiscal (supermercado, mayorista)
    remito = "remito"
    presupuesto = "presupuesto"                   # Presupuesto / nota de pedido / "documento no válido como factura"
    recibo = "recibo"
    ticket_no_fiscal = "ticket_no_fiscal"         # Papel suelto, anotación a mano, comanda
    otro = "otro"


class Articulo(BaseModel):
    descripcion: str = Field(description="Producto o servicio, legible. Ej: 'Tomate perita'.")
    cantidad: Optional[str] = Field(None, description="Cantidad con unidad si figura. Ej: '10 kg', '2 cajones'.")
    cantidad_numerica: Optional[float] = Field(None, description="Valor numérico de la cantidad si es deducible. Ej: 10.0.")
    unidad_medida: Optional[str] = Field(None, description="Unidad de medida: kg, g, lts, ml, un, cajon, bolsa, pack, etc.")
    precio_unitario: Optional[float] = Field(None, description="Precio unitario de la línea si figura o si se puede deducir.")
    importe: Optional[float] = Field(None, description="Importe total de la línea (cantidad x precio), si figura.")
    impuestos: Optional[float] = Field(None, description="Impuestos y percepciones atribuibles a esta línea, si se discriminan.")


class DesgloseImpuestos(BaseModel):
    """Desglose tributario al pie del comprobante (IVA, internos, percepciones y descuentos)."""
    subtotal_neto: Optional[float] = Field(None, description="Subtotal neto gravado antes de IVA/impuestos si figura.")
    iva_total: Optional[float] = Field(None, description="Suma total de IVA discriminado (21%, 10.5%, 27%, etc.).")
    impuestos_internos: Optional[float] = Field(None, description="Impuestos internos nacionales (bebidas, azúcar, tabaco, etc.) si figuran al pie.")
    percepcion_iva: Optional[float] = Field(None, description="Percepciones de IVA (RG AFIP/ARCA) al pie.")
    percepcion_iibb: Optional[float] = Field(None, description="Percepciones de Ingresos Brutos / DGR / Rentas provinciales al pie.")
    percepcion_municipal: Optional[float] = Field(None, description="Percepciones o tasas municipales al pie (ej. Percepc. Mun).")
    otros_impuestos: Optional[float] = Field(None, description="Otros impuestos, tasas o sellados discriminados al pie.")
    descuentos: Optional[float] = Field(None, description="Descuentos o bonificaciones globales (valor positivo) restados del total.")
    importes_articulos_incluyen_iva: Optional[bool] = Field(
        None,
        description="True si el importe de cada artículo en 'articulos' YA incluye IVA/imp. interno (ej. facturas donde la suma de líneas iguala un SUBTOTAL mayor al Subtotal Neto); False si son importes netos sin IVA."
    )


class Huella(BaseModel):
    """Señales que identifican al emisor aunque el comprobante no tenga nombre."""
    telefonos: List[str] = Field(default_factory=list, description="Teléfonos o WhatsApp impresos, sellados o escritos.")
    alias_cbu: List[str] = Field(default_factory=list, description="Alias, CBU o CVU para transferencias.")
    emails: List[str] = Field(default_factory=list)
    redes: List[str] = Field(default_factory=list, description="Usuarios de Instagram/Facebook/web.")
    direccion: Optional[str] = Field(None, description="Dirección del emisor (no la del cliente).")
    texto_encabezado: Optional[str] = Field(
        None, description="Texto preimpreso o sello del encabezado que identifique al emisor, aunque no sea un nombre (ej. 'Frutas y verduras - Puesto 45 Mercado Central')."
    )
    talonario: Optional[str] = Field(
        None, description="Tipo de talonario y numeración (ej. 'Remito X N° 0001-00000452', 'talonario duplicado azul')."
    )
    descripcion_visual: Optional[str] = Field(
        None, description="Descripción breve del formato: manuscrito/impreso, color del papel, logo."
    )


class ExtraccionComprobante(BaseModel):
    tipo_documento: TipoDocumento = Field(description="Clasificación del documento.")
    evidencia_tipo: Optional[str] = Field(None, description="Qué texto o rasgo justificó la clasificación.")
    tiene_nombre_emisor: bool = Field(description="True si el emisor está identificado con nombre o razón social impresa.")
    cuit_emisor: Optional[str] = Field(None, description="CUIT del EMISOR (no del cliente). Solo dígitos o con guiones. Null si no figura.")
    razon_social: Optional[str] = Field(None, description="Razón social o nombre de fantasía del emisor.")
    proveedor_fudo_match: Optional[str] = Field(None, description="Nombre EXACTO de la lista de proveedores de Fudo si es claramente el mismo; si no, null.")
    fecha_emision: Optional[str] = Field(None, description="Fecha de emisión YYYY-MM-DD.")
    tipo_comprobante: Optional[str] = Field(None, description="Uno de: Factura A, Factura B, Factura C, Recibo, Remito.")
    numero_comprobante: Optional[str] = Field(None, description="Número tal como figura, ej. 00003-00012345.")
    monto_total: Optional[float] = Field(
        None,
        description="Importe TOTAL únicamente de ESTA compra/comprobante (con IVA, percepciones y descuentos, EXCLUYENDO saldos anteriores o deuda previa)."
    )
    articulos: List[Articulo] = Field(
        default_factory=list,
        description="Cada línea de producto/servicio comprado hoy. NO incluir líneas de 'Saldo anterior', 'Deuda previa', 'Entrega', 'Pago a cuenta' ni 'Saldo actual'."
    )
    categoria_fudo_sugerida: Optional[str] = Field(None, description="Categoría exacta de la lista de Fudo.")
    medio_pago_impreso: Optional[str] = Field(None, description="Medio de pago SOLO si está impreso o escrito.")
    es_cuenta_corriente: bool = Field(
        False,
        description="True si el comprobante indica cuenta corriente (Cta. Cte., a cuenta, saldo anterior/actual)."
    )
    saldo_anterior: Optional[float] = Field(
        None,
        description="Importe del saldo o deuda anterior arrastrado de facturas previas (NO es parte de la compra actual). Null si no figura."
    )
    saldo_actual: Optional[float] = Field(
        None,
        description="Saldo total acumulado impreso al pie (compra actual + saldo anterior - entregas), si figura."
    )
    evidencia_saldo_anterior: Optional[str] = Field(
        None,
        description="Texto literal del comprobante donde aparece el saldo anterior o el resumen de cuenta corriente."
    )
    impuestos: DesgloseImpuestos = Field(default_factory=DesgloseImpuestos)
    huella: Huella = Field(default_factory=Huella)
    legibilidad: Optional[str] = Field(None, description="'buena', 'regular' o 'mala'.")
    rotacion_grados: Optional[int] = Field(
        None,
        description="Ángulo de rotación EN SENTIDO HORARIO (0, 90, 180 o 270) necesario para enderezar la imagen y leerla derecha (90 si el encabezado está a la izquierda, 180 si está cabeza abajo, 270 si está a la derecha; 0 si ya está derecha).",
    )
