"""Notificaciones por correo: recepción (RF-06), asignación (RF-07), cierre (RF-09) y moderación (RF-03)."""

import logging
import mimetypes
import os

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils import timezone

logger = logging.getLogger(__name__)


def _adjuntar_campo_archivo(correo, campo_archivo, nombre_override=''):
    """Adjunta un FieldFile leyendo desde storage (compatible con disco local y S3/R2)."""
    if not campo_archivo:
        return
    nombre = nombre_override or os.path.basename(getattr(campo_archivo, 'name', '') or 'adjunto.jpg')
    mimetype = mimetypes.guess_type(nombre)[0] or 'application/octet-stream'
    with campo_archivo.open('rb') as fh:
        contenido = fh.read()
    correo.attach(nombre, contenido, mimetype)


def _renderizar_html(contexto):
    """Renderiza la plantilla HTML institucional del correo municipal."""
    return render_to_string('reportes/emails/notificacion_curico.html', contexto)


def _area_responsable(analisis):
    """Obtiene el nombre del área municipal asignada o sugerida para el reporte."""
    if getattr(analisis, 'departamento_asignado', None):
        return analisis.departamento_asignado.nombre
    if getattr(analisis, 'departamento_sugerido', None):
        return analisis.departamento_sugerido.nombre
    return 'Por asignar'


def enviar_correo_recepcion(registro, analisis, url_seguimiento, pdf_bytes=None):
    """
    Avisa al ciudadano que su reporte fue aceptado formalmente (ERS-RF-06),
    adjuntando su Comprobante de Recepción Digital en PDF. Devuelve True si se envió.
    """
    if not registro.email_contacto:
        return False

    area = _area_responsable(analisis)
    fecha_txt = (
        timezone.localtime(analisis.fecha_recepcion).strftime('%d/%m/%Y %H:%M hrs.')
        if getattr(analisis, 'fecha_recepcion', None)
        else timezone.localtime(timezone.now()).strftime('%d/%m/%Y %H:%M hrs.')
    )
    cuerpo = (
        'Hola,\n\n'
        'Tu reporte fue aceptado formalmente por la Municipalidad de Curicó '
        'e inició el cómputo de días hábiles administrativos.\n\n'
        f'Código de seguimiento: {registro.codigo_seguimiento}\n'
        f'Área responsable: {area}\n'
        f'Dirección: {registro.direccion or "No especificada"}\n'
        f'Fecha de recepción formal: {fecha_txt}\n\n'
        'Adjuntamos tu Comprobante de Recepción Digital en formato PDF con código QR de verificación.\n\n'
        f'Puedes consultar el avance en tiempo real en: {url_seguimiento}\n\n'
        'Gracias por colaborar con la comunidad de Curicó.\n'
    )
    contexto_html = {
        'etiqueta_estado': 'REPORTE ACEPTADO',
        'color_estado': '#0d6efd',
        'titulo': 'Tu reporte fue aceptado formalmente',
        'intro': (
            'La Ilustre Municipalidad de Curicó ha recepcionado formalmente tu reporte. '
            'A partir de este momento comienza el cómputo de días hábiles conforme a la Ley N.° 19.880.'
        ),
        'filas': [
            ('Código de seguimiento', registro.codigo_seguimiento),
            ('Área responsable', area),
            ('Dirección', registro.direccion or 'No especificada'),
            ('Recepción formal', fecha_txt),
        ],
        'nota_adjunto': (
            'Adjuntamos tu Comprobante de Recepción Digital en PDF con código QR verificable.'
        ),
        'cta_texto': 'Consultar seguimiento en línea',
        'cta_url': url_seguimiento,
    }
    nombre_pdf = f'comprobante_{registro.codigo_seguimiento}.pdf'
    try:
        correo = EmailMultiAlternatives(
            subject='Tu reporte fue aceptado formalmente',
            body=cuerpo,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[registro.email_contacto],
        )
        correo.attach_alternative(_renderizar_html(contexto_html), 'text/html')
        if pdf_bytes:
            correo.attach(nombre_pdf, pdf_bytes, 'application/pdf')
        else:
            comprobante = getattr(registro, 'comprobante', None)
            if comprobante and comprobante.archivo_pdf:
                _adjuntar_campo_archivo(correo, comprobante.archivo_pdf, nombre_override=nombre_pdf)
        correo.send(fail_silently=False)
        return True
    except Exception:
        logger.exception('No se pudo enviar el correo de recepción del reporte %s', registro.pk)
        return False


def enviar_correo_cierre(registro, analisis, url_seguimiento):
    """
    Avisa al ciudadano que su reporte fue resuelto, adjuntando la fotografía
    de evidencia. Devuelve True si el correo se envió.
    """
    if not registro.email_contacto:
        return False

    observaciones = (
        f'\nObservaciones del equipo municipal:\n{analisis.observaciones_cierre}\n'
        if analisis.observaciones_cierre else ''
    )
    cuerpo = (
        'Hola,\n\n'
        'Tu reporte fue resuelto por la Municipalidad de Curicó.\n'
        f'Código de seguimiento: {registro.codigo_seguimiento}\n'
        f'{observaciones}\n'
        'Adjuntamos una fotografía del trabajo realizado.\n\n'
        f'Puedes revisar el detalle en: {url_seguimiento}\n\n'
        'Gracias por ayudarnos a mejorar la comuna.\n'
    )
    contexto_html = {
        'etiqueta_estado': 'CASO RESUELTO',
        'color_estado': '#198754',
        'titulo': 'Tu reporte fue resuelto',
        'intro': 'El equipo operativo de la Municipalidad de Curicó finalizó los trabajos asociados a tu solicitud.',
        'filas': [
            ('Código de seguimiento', registro.codigo_seguimiento),
            ('Área responsable', _area_responsable(analisis)),
            ('Dirección', registro.direccion or 'No especificada'),
        ],
        'bloque_titulo': 'Observaciones del equipo municipal',
        'bloque_texto': analisis.observaciones_cierre or 'Trabajo ejecutado y verificado en terreno.',
        'nota_adjunto': 'Se adjunta fotografía de respaldo del trabajo realizado.',
        'cta_texto': 'Ver detalle y evidencia de cierre',
        'cta_url': url_seguimiento,
    }
    try:
        correo = EmailMultiAlternatives(
            subject='Tu reporte fue resuelto',
            body=cuerpo,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[registro.email_contacto],
        )
        correo.attach_alternative(_renderizar_html(contexto_html), 'text/html')
        if analisis.foto_cierre:
            _adjuntar_campo_archivo(correo, analisis.foto_cierre)
        correo.send(fail_silently=False)
        return True
    except Exception:
        logger.exception('No se pudo enviar el correo de cierre del reporte %s', registro.pk)
        return False


def enviar_correo_asignacion(registro, analisis, departamento, url_detalle):
    """
    Avisa a la dirección municipal que se le asignó un reporte (ERS-RF-07),
    con los datos para preparar la visita y la foto como referencia visual.
    Devuelve True si el correo se envió.
    """
    if not departamento.email_notificaciones:
        return False

    inspeccion = (
        analisis.fecha_inspeccion.strftime('%d/%m/%Y') if analisis.fecha_inspeccion else 'Por definir'
    )
    cuerpo = (
        f'Se asignó un reporte a {departamento.nombre}.\n\n'
        f'Prioridad: {analisis.prioridad or "Sin definir"}\n'
        f'Dirección: {registro.direccion or "No especificada"}\n'
        f'Coordenadas GPS: {registro.latitud}, {registro.longitud}\n'
        f'Inspección programada: {inspeccion}\n\n'
        f'Diagnóstico preliminar (IA):\n{analisis.diagnostico_ia or "Sin diagnóstico."}\n\n'
        f'Ver el expediente: {url_detalle}\n\n'
        'Se adjunta la fotografía enviada por el vecino como referencia.\n'
    )
    contexto_html = {
        'etiqueta_estado': f'PRIORIDAD {(analisis.prioridad or "SIN DEFINIR").upper()}',
        'color_estado': '#7a1632',
        'titulo': 'Nueva asignación municipal',
        'intro': f'Se ha derivado un expediente ciudadano a la unidad {departamento.nombre}.',
        'filas': [
            ('Dirección asignada', departamento.nombre),
            ('Prioridad', analisis.prioridad or 'Sin definir'),
            ('Ubicación', registro.direccion or 'No especificada'),
            ('Coordenadas GPS', f'{registro.latitud}, {registro.longitud}'),
            ('Inspección programada', inspeccion),
        ],
        'bloque_titulo': 'Diagnóstico preliminar',
        'bloque_texto': analisis.diagnostico_ia or 'Sin diagnóstico registrado.',
        'nota_adjunto': 'Se adjunta la fotografía del reporte ciudadano como referencia visual para la cuadrilla.',
        'cta_texto': 'Abrir expediente en el Panel',
        'cta_url': url_detalle,
    }
    try:
        correo = EmailMultiAlternatives(
            subject=f'Nuevo reporte asignado a {departamento.nombre} ({analisis.prioridad or "sin prioridad"})',
            body=cuerpo,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[departamento.email_notificaciones],
        )
        correo.attach_alternative(_renderizar_html(contexto_html), 'text/html')
        if registro.imagen:
            _adjuntar_campo_archivo(correo, registro.imagen)
        correo.send(fail_silently=False)
        return True
    except Exception:
        logger.exception('No se pudo enviar el aviso de asignación del reporte %s', registro.pk)
        return False


def enviar_correo_moderacion(registro, motivo_detalle='', url_seguimiento=''):
    """
    Notifica al ciudadano por correo la causa del rechazo cuando su reporte es
    filtrado por moderación de contenido (ERS-RF-03). Devuelve True si se envió.
    """
    if not registro.email_contacto:
        return False

    motivo_txt = (motivo_detalle or '').strip() or (
        'El contenido no cumple con las políticas de convivencia ciudadana '
        '(lenguaje ofensivo, discriminatorio o exposición de datos personales).'
    )
    enlace = f'\nPuedes revisar el estado de tu reporte en: {url_seguimiento}\n' if url_seguimiento else ''
    cuerpo = (
        'Hola,\n\n'
        'Tu reporte fue rechazado automáticamente por el filtro de moderación de contenido.\n\n'
        f'Código de seguimiento: {registro.codigo_seguimiento}\n'
        f'Motivo informado:\n{motivo_txt}\n'
        f'{enlace}\n'
        'Puedes enviar un nuevo reporte describiendo únicamente el problema de '
        'infraestructura o espacio público.\n'
    )
    contexto_html = {
        'etiqueta_estado': 'RECHAZADO POR MODERACIÓN',
        'color_estado': '#b02a37',
        'titulo': 'Reporte no admitido por moderación',
        'intro': (
            'El filtro automático de convivencia ciudadana rechazó este envío porque el '
            'contenido infringió las políticas de uso del portal.'
        ),
        'filas': [
            ('Código de seguimiento', registro.codigo_seguimiento),
        ],
        'bloque_titulo': 'Motivo informado',
        'bloque_texto': motivo_txt,
        'cta_texto': 'Ver estado del reporte' if url_seguimiento else '',
        'cta_url': url_seguimiento,
        'pie_extra': 'Puedes enviar un nuevo reporte describiendo únicamente el problema en el espacio público.',
    }
    try:
        correo = EmailMultiAlternatives(
            subject='Tu reporte fue rechazado por moderación',
            body=cuerpo,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[registro.email_contacto],
        )
        correo.attach_alternative(_renderizar_html(contexto_html), 'text/html')
        correo.send(fail_silently=False)
        return True
    except Exception:
        logger.exception('No se pudo enviar el correo de moderación del reporte %s', registro.pk)
        return False
