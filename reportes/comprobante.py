"""
Comprobante de Recepción Digital en PDF (ERS-RF-06, ERS-IS-03).

Incluye el código de seguimiento ciudadano, la fecha y hora de recepción formal
y un código QR que apunta a la verificación del comprobante (manteniendo el
folio municipal en reserva exclusiva del personal interno). Usa solo
`reportlab` para generar el PDF y el QR.
"""

from io import BytesIO

from django.utils import timezone
from reportlab.graphics import renderPDF
from reportlab.graphics.barcode import qr
from reportlab.graphics.shapes import Drawing
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import cm
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen import canvas


def _texto(valor):
    """Deja el texto compatible con las fuentes estándar del PDF (Latin-1)."""
    return str(valor or '').encode('latin-1', 'replace').decode('latin-1')


def _fecha_hora(valor):
    """Formatea una fecha/hora en zona horaria local para mostrarla en el PDF."""
    return timezone.localtime(valor).strftime('%d/%m/%Y %H:%M') + ' hrs.'


def generar_comprobante_pdf(
    registro,
    analisis,
    url_verificacion,
    codigo_hash='',
    timestamp_emision=None,
):
    """Devuelve los bytes del PDF del comprobante de un reporte aceptado."""
    buffer = BytesIO()
    c = canvas.Canvas(buffer, pagesize=A4)
    ancho, alto = A4
    margen = 2 * cm
    ancho_texto = ancho - 2 * margen

    # ── Encabezado ──
    c.setFillColorRGB(0.13, 0.15, 0.17)
    c.rect(0, alto - 3.2 * cm, ancho, 3.2 * cm, stroke=0, fill=1)
    c.setFillColorRGB(1, 1, 1)
    c.setFont('Helvetica-Bold', 11)
    c.drawString(margen, alto - 1.5 * cm, 'ILUSTRE MUNICIPALIDAD DE CURICÓ')
    c.setFont('Helvetica-Bold', 18)
    c.drawString(margen, alto - 2.5 * cm, 'Comprobante de Recepción Digital')
    c.setFillColorRGB(0, 0, 0)

    y = alto - 4.6 * cm

    # ── Código de seguimiento destacado (el folio interno queda solo para staff) ──
    c.setFont('Helvetica', 10)
    c.setFillColorRGB(0.4, 0.4, 0.4)
    c.drawString(margen, y, 'CÓDIGO DE SEGUIMIENTO')
    c.setFillColorRGB(0, 0, 0)
    c.setFont('Helvetica-Bold', 24)
    c.drawString(margen, y - 0.9 * cm, _texto(registro.codigo_seguimiento))
    y -= 2.4 * cm

    # ── Datos del reporte ──
    area = ''
    if analisis.departamento_asignado:
        area = analisis.departamento_asignado.nombre
    elif getattr(analisis, 'departamento_sugerido', None):
        area = analisis.departamento_sugerido.nombre

    filas = [
        ('Fecha de ingreso del reporte', _fecha_hora(registro.fecha)),
        ('Fecha de recepción formal', _fecha_hora(analisis.fecha_recepcion)),
        ('Dirección', registro.direccion or 'No especificada'),
        ('Coordenadas GPS', f'{registro.latitud}, {registro.longitud}'),
        ('Área responsable', area or 'Por asignar'),
        ('Descripción del vecino', (registro.descripcion or 'Sin descripción')[:600]),
    ]
    if timestamp_emision:
        filas.append(('Fecha y hora de emisión del comprobante', _fecha_hora(timestamp_emision)))
    if codigo_hash:
        filas.append(('Hash de verificación (SHA-256)', codigo_hash))
    for etiqueta, valor in filas:
        c.setFont('Helvetica-Bold', 10)
        c.drawString(margen, y, _texto(etiqueta))
        y -= 0.5 * cm
        c.setFont('Helvetica', 10)
        for linea in simpleSplit(_texto(valor), 'Helvetica', 10, ancho_texto):
            c.drawString(margen, y, linea)
            y -= 0.45 * cm
        y -= 0.3 * cm

    # ── Código QR con la URL de verificación ──
    tamano = 3.6 * cm
    widget = qr.QrCodeWidget(url_verificacion)
    x1, y1, x2, y2 = widget.getBounds()
    dibujo = Drawing(
        tamano, tamano,
        transform=[tamano / (x2 - x1), 0, 0, tamano / (y2 - y1), 0, 0],
    )
    dibujo.add(widget)
    y_qr = 5.2 * cm
    renderPDF.draw(dibujo, c, ancho - margen - tamano, y_qr)
    c.setFont('Helvetica', 8)
    c.drawRightString(ancho - margen, y_qr - 0.4 * cm, 'Escanea para ver el estado de tu reporte')

    # ── Texto legal ──
    c.setFont('Helvetica', 8)
    c.setFillColorRGB(0.35, 0.35, 0.35)
    legal = (
        'Este comprobante acredita la recepción formal del reporte por parte de la '
        'Municipalidad. Conforme a la Ley 19.880, el plazo de respuesta se cuenta en '
        'días hábiles (se excluyen sábados, domingos y festivos) desde el día siguiente '
        'a la recepción. El comprobante digital es inmutable y verificable mediante código QR (Ley 21.180).'
    )
    yl = 3.2 * cm
    for linea in simpleSplit(_texto(legal), 'Helvetica', 8, ancho_texto):
        c.drawString(margen, yl, linea)
        yl -= 0.38 * cm

    c.showPage()
    c.save()
    return buffer.getvalue()
