"""
Tareas asíncronas de Celery para el procesamiento de reportes ciudadanos.

Orquesta la clasificación visual con Gemini Vision, moderación, anonimización de
evidencia, deduplicación espacio-temporal, generación de folio municipal interno,
notificación por correo y reintentos con backoff exponencial.
"""

import logging
import threading
import unicodedata

from celery import shared_task
from celery.exceptions import MaxRetriesExceededError
from django.conf import settings
from django.db import connection, transaction
from django.db.models import Q

from .deduplicacion import buscar_reporte_padre
from .models import (
    AnalisisMunicipal,
    Departamento,
    EventoHistorial,
    ReporteFallido,
    UbicacionFotografica,
)
from .notificaciones import enviar_correo_moderacion
from .privacidad import anonimizar_campo_en_sitio
from .services import analizar_registro_con_gemini, parsear_respuesta_gemini

logger = logging.getLogger(__name__)
_DEDUPLICACION_LOCK = threading.Lock()


def _bloquear_deduplicacion(departamento_obj):
    """
    Serializa la evaluación de deduplicación para un departamento dentro de
    una transacción atómica, evitando condiciones de carrera entre workers.
    """
    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_xact_lock(%s)', [departamento_obj.pk])
    Departamento.objects.select_for_update().filter(pk=departamento_obj.pk).exists()

ALIAS_DEPARTAMENTOS = {
    'luminarias': 'Dirección de Obras Municipales (DOM)',
    'alumbrado': 'Dirección de Obras Municipales (DOM)',
    'alumbrado publico': 'Dirección de Obras Municipales (DOM)',
    'alumbrado publico / luminarias': 'Dirección de Obras Municipales (DOM)',
    'vias publicas': 'Dirección de Obras Municipales (DOM)',
    'bache': 'Dirección de Obras Municipales (DOM)',
    'baches': 'Dirección de Obras Municipales (DOM)',
    'vialidad': 'Dirección de Obras Municipales (DOM)',
    'obras publicas': 'Dirección de Obras Municipales (DOM)',
    'obras publicas / vialidad': 'Dirección de Obras Municipales (DOM)',
    'obras municipales': 'Dirección de Obras Municipales (DOM)',
    'direccion de obras municipales': 'Dirección de Obras Municipales (DOM)',
    'direccion de obras municipales (dom)': 'Dirección de Obras Municipales (DOM)',
    'dom': 'Dirección de Obras Municipales (DOM)',
    'aguas': 'Dirección de Obras Municipales (DOM)',
    'alcantarillado': 'Dirección de Obras Municipales (DOM)',
    'aguas y alcantarillado': 'Dirección de Obras Municipales (DOM)',
    'aseo': 'Aseo y Ornato',
    'aseo y ornato': 'Aseo y Ornato',
    'basura': 'Aseo y Ornato',
    'microbasural': 'Aseo y Ornato',
    'microbasurales': 'Aseo y Ornato',
    'ornato': 'Aseo y Ornato',
    'areas verdes': 'Aseo y Ornato',
    'arbol caido': 'Aseo y Ornato',
    'transito': 'Tránsito',
    'direccion de transito': 'Tránsito',
    'transito y transporte publico': 'Tránsito',
    'semaforo': 'Tránsito',
    'semaforos': 'Tránsito',
    'senaletica': 'Tránsito',
    'senaletica vial': 'Tránsito',
    'disco pare': 'Tránsito',
    'demarcacion vial': 'Tránsito',
    'inspeccion': 'Dirección de Seguridad Pública',
    'inspeccion municipal': 'Dirección de Seguridad Pública',
    'direccion de seguridad publica': 'Dirección de Seguridad Pública',
    'seguridad publica': 'Dirección de Seguridad Pública',
    'seguridad municipal': 'Dirección de Seguridad Pública',
    'fiscalizacion': 'Dirección de Seguridad Pública',
    'medio ambiente': 'Dirección de Seguridad Pública',
    'control animal': 'Dirección de Seguridad Pública',
    'medio ambiente y control animal': 'Dirección de Seguridad Pública',
    'salud': 'Dirección de Seguridad Pública',
    'salud publica': 'Dirección de Seguridad Pública',
    'salud publica e higiene': 'Dirección de Seguridad Pública',
    'seguridad': 'Dirección de Seguridad Pública',
    'seguridad ciudadana': 'Dirección de Seguridad Pública',
}


def _normalizar_texto(valor):
    """Convierte a minúsculas sin tildes para comparar catálogos/alias."""
    limpio = unicodedata.normalize('NFKD', str(valor or '')).encode('ascii', 'ignore').decode()
    return ' '.join(limpio.strip().lower().split())


def calcular_backoff_segundos(intento, base=30, maximo=300):
    """Calcula espera exponencial en segundos para reintentos de Celery."""
    return min(base * (2 ** max(0, intento)), maximo)


def _normalizar_prioridad(valor):
    """
    Valida estrictamente que la prioridad pertenezca a las 4 válidas:
    Crítica, Alta, Media o Baja. Rechaza valores desconocidos (UT-24).
    """
    mapa = {
        'critica': 'Crítica',
        'alta': 'Alta',
        'media': 'Media',
        'baja': 'Baja',
    }
    clave = _normalizar_texto(valor)
    if clave not in mapa:
        raise ValueError(f'Nivel de urgencia desconocido: {valor!r}')
    return mapa[clave]


def _resolver_departamento(categoria):
    """Resuelve la categoría devuelta por la IA al catálogo activo de departamentos."""
    limpio = str(categoria or '').strip()
    clave = _normalizar_texto(limpio)

    # 1. Coincidencia directa o normalizada (sin tildes) contra departamentos activos.
    directo = Departamento.objects.filter(activo=True, nombre__iexact=limpio).first()
    if directo is not None:
        return directo

    for depto in Departamento.objects.filter(activo=True).order_by('id'):
        if _normalizar_texto(depto.nombre) == clave:
            return depto

    # 2. Alias conocidos del informe / términos equivalentes.
    nombre_canonico = ALIAS_DEPARTAMENTOS.get(clave, limpio)
    departamento_obj = Departamento.objects.filter(nombre__iexact=nombre_canonico).first()
    if departamento_obj is not None:
        return departamento_obj

    logger.warning(
        "La IA devolvió la categoría '%s', que no existe en el catálogo; se asignará a 'Dirección de Seguridad Pública'.",
        categoria,
    )
    departamento_obj, _ = Departamento.objects.get_or_create(
        nombre='Dirección de Seguridad Pública',
        defaults={'activo': True},
    )
    return departamento_obj


def _clasificar_no_pertinente(ficha):
    """Determina (motivo_descarte, tipo_derivacion) cuando pertinencia_municipal es False."""
    motivos_validos = {codigo for codigo, _ in ReporteFallido.MOTIVOS_DESCARTE}
    tipos_derivacion = {codigo for codigo, _ in ReporteFallido.TIPOS_DERIVACION}

    if ficha.motivo_descarte == 'MODERACION':
        return 'MODERACION', ''

    if ficha.derivacion_externa in tipos_derivacion:
        return 'DERIVACION_EXTERNA', ficha.derivacion_externa

    cat = _normalizar_texto(ficha.categoria)
    if any(p in cat for p in ('incendio', 'fuego')):
        return 'DERIVACION_EXTERNA', 'INCENDIO'
    if any(p in cat for p in ('emergencia medica', 'herido', 'samu', 'lesionado')):
        return 'DERIVACION_EXTERNA', 'EMERGENCIA_MEDICA'
    if any(p in cat for p in ('fauna silvestre', 'sag')):
        return 'DERIVACION_EXTERNA', 'FAUNA_SILVESTRE'
    if any(p in cat for p in ('delito', 'robo', 'asalto', 'violencia', 'emergencia', 'policial')):
        return 'DERIVACION_EXTERNA', 'DELITO'

    if 'moderacion' in cat:
        return 'MODERACION', ''
    if 'spam' in cat:
        return 'SPAM', ''
    if 'borrosa' in cat:
        return 'IMAGEN_BORROSA', ''
    if 'sin dano' in cat:
        return 'SIN_DANO', ''

    if ficha.motivo_descarte in motivos_validos:
        return ficha.motivo_descarte, ''

    return 'FUERA_COMPETENCIA', ''


def _clasificar_error_ia(exc):
    """
    Traduce errores transitorios de Gemini (503 alta demanda, 429 cuota) en un
    código y mensaje amigable para mostrar al usuario sin filtrar detalles internos.
    """
    status_code = getattr(exc, 'code', None) or getattr(exc, 'status_code', None)
    texto = str(exc or '').lower()

    if (
        str(status_code) == '503'
        or any(tok in texto for tok in ('503', 'unavailable', 'overloaded', 'high demand', 'alta demanda', 'service unavailable'))
    ):
        return (
            '503',
            'Error 503: el servicio de análisis IA presenta alta demanda en este momento. '
            'Tu reporte está guardado de forma segura y se reintentará automáticamente.',
        )

    if (
        str(status_code) == '429'
        or any(tok in texto for tok in ('429', 'resource_exhausted', 'resource exhausted', 'rate limit', 'quota'))
    ):
        return (
            '429',
            'Error 429: el servicio de análisis IA alcanzó su límite temporal de solicitudes. '
            'Tu reporte está guardado y se reintentará automáticamente.',
        )

    return '', ''


@shared_task(bind=True, max_retries=3)
def tarea_analizar_registro_gemini(self, registro_id):
    """
    Tarea en segundo plano (Celery) que envía un reporte a Gemini para
    su análisis y guarda el resultado en la base de datos:

    - Falla municipal real -> crea/actualiza AnalisisMunicipal, salvo que sea
      un duplicado de otro reporte cercano (ERS-RF-05), caso en que se
      adhiere al expediente original.
    - Rechazado por moderación (RF-03), derivación externa (RF-04) o sin
      falla real -> crea/actualiza ReporteFallido.
    - Ante fallos transitorios (429/timeout) o JSON inválido -> reintenta con
      backoff exponencial y mantiene el reporte en 'PENDIENTE_ANALISIS'
      (ERS-IS-01, 13.1, 13.2).
    """
    try:
        registro = UbicacionFotografica.objects.get(pk=registro_id)
    except UbicacionFotografica.DoesNotExist:
        logger.error('Reporte #%s no existe; se omite el análisis.', registro_id)
        return f'OMITIDO - Reporte {registro_id} inexistente'

    ya_clasificado_manual = (
        AnalisisMunicipal.objects
        .filter(registro_id=registro_id)
        .filter(Q(origen_clasificacion='MANUAL') | Q(fecha_recepcion__isnull=False))
        .exists()
    )
    if ya_clasificado_manual:
        if registro.estado_analisis != 'COMPLETADO':
            UbicacionFotografica.objects.filter(pk=registro_id).update(
                estado_analisis='COMPLETADO',
                codigo_error_ia='',
                mensaje_error_ia='',
            )
        logger.info('Reporte #%s ya fue clasificado manualmente o aceptado; se omite análisis IA.', registro_id)
        return f'OMITIDO - Reporte {registro_id} ya clasificado manualmente'

    try:
        registro.estado_analisis = 'PROCESANDO'
        registro.save(update_fields=['estado_analisis'])

        # 1. Llamar a la API de Gemini y validar estrictamente el contrato JSON
        json_string = analizar_registro_con_gemini(registro)
        ficha = parsear_respuesta_gemini(json_string)
        prioridad = _normalizar_prioridad(ficha.nivel_urgencia)

        motivo_final = None
        tipo_derivacion = ''
        pertinente = ficha.pertinencia_municipal
        if not pertinente or ficha.motivo_descarte in ('MODERACION', 'FUERA_COMPETENCIA') or (
            ficha.derivacion_externa and ficha.derivacion_externa != 'NINGUNA'
        ):
            pertinente = False
            motivo_final, tipo_derivacion = _clasificar_no_pertinente(ficha)

        # En un reanálisis, la adhesión anterior se reevalúa desde cero.
        if registro.reporte_padre_id:
            registro.reporte_padre = None
            registro.save(update_fields=['reporte_padre'])

        if pertinente:
            ReporteFallido.objects.filter(foto=registro.imagen).delete()

            departamento_obj = _resolver_departamento(ficha.categoria)
            sector_o_falla = (ficha.sector_afectado or '').strip()
            if not sector_o_falla or sector_o_falla == 'No especificado':
                sector_o_falla = ficha.categoria.strip()

            # Deduplicación (ERS-RF-05) protegida con bloqueo para evitar
            # condiciones de carrera cuando llegan reportes simultáneos.
            texto_comparacion = ' '.join(
                parte for parte in (
                    registro.descripcion or '',
                    sector_o_falla if sector_o_falla != 'No especificado' else '',
                    ficha.resumen,
                ) if parte and parte.strip()
            )
            with _DEDUPLICACION_LOCK:
                with transaction.atomic():
                    _bloquear_deduplicacion(departamento_obj)
                    padre, distancia = (None, None)
                    fue_desvinculado = registro.historial.filter(accion='DESVINCULACION').exists()
                    if not registro.adhesiones.exists() and not fue_desvinculado:
                        padre, distancia = buscar_reporte_padre(
                            registro, departamento_obj, texto_nuevo=texto_comparacion
                        )

                    if padre:
                        AnalisisMunicipal.objects.filter(registro=registro).delete()
                        registro.reporte_padre = padre
                        registro.save(update_fields=['reporte_padre'])
                        EventoHistorial.registrar(
                            registro, 'ADHESION',
                            f'Agrupado como adhesión al expediente {padre.folio}: a {distancia:.0f} m, '
                            f'mismo departamento ({departamento_obj.nombre}) y dentro de la ventana de tiempo.',
                        )
                        EventoHistorial.registrar(
                            padre, 'ADHESION',
                            f'Se adhirió el reporte {registro.folio} (a {distancia:.0f} m de este expediente).',
                        )
                    else:
                        AnalisisMunicipal.objects.update_or_create(
                            registro=registro,
                            defaults={
                                'prioridad': prioridad,
                                'departamento_sugerido': departamento_obj,
                                'sector_afectado': sector_o_falla,
                                'coincide_con_descripcion': ficha.coincide_con_descripcion_usuario,
                                'diagnostico_ia': ficha.resumen,
                            },
                        )
                        EventoHistorial.registrar(
                            registro, 'ANALISIS_IA',
                            f'Clasificado por la IA: {departamento_obj.nombre} / '
                            f'{sector_o_falla}. Prioridad {prioridad}.',
                        )
        else:
            AnalisisMunicipal.objects.filter(registro=registro).delete()

            ReporteFallido.objects.update_or_create(
                foto=registro.imagen,
                defaults={
                    'descripcion_ciudadano': registro.descripcion,
                    'direccion': registro.direccion,
                    'latitud': float(registro.latitud) if registro.latitud else None,
                    'longitud': float(registro.longitud) if registro.longitud else None,
                    'motivo_descarte': motivo_final,
                    'tipo_derivacion': tipo_derivacion if motivo_final == 'DERIVACION_EXTERNA' else '',
                    'analisis_ia': ficha.resumen,
                },
            )
            detalle = f'Descartado por la IA: {dict(ReporteFallido.MOTIVOS_DESCARTE)[motivo_final]}.'
            if motivo_final == 'DERIVACION_EXTERNA':
                detalle += f' {dict(ReporteFallido.TIPOS_DERIVACION)[tipo_derivacion]}.'
            elif motivo_final == 'MODERACION':
                site_url = getattr(settings, 'SITE_URL', '').rstrip('/')
                url_seguimiento = (
                    f'{site_url}/seguimiento/?codigo={registro.codigo_seguimiento}'
                    if site_url else ''
                )
                if enviar_correo_moderacion(registro, ficha.resumen, url_seguimiento=url_seguimiento):
                    detalle += ' Aviso enviado por correo al ciudadano.'
            EventoHistorial.registrar(registro, 'ANALISIS_IA', detalle)

        if pertinente and registro.imagen:
            try:
                anonimizar_campo_en_sitio(registro.imagen)
            except Exception:
                logger.warning('Error al anonimizar imagen del reporte #%s', registro_id, exc_info=True)

        registro.estado_analisis = 'COMPLETADO'
        registro.codigo_error_ia = ''
        registro.mensaje_error_ia = ''
        registro.save(update_fields=['estado_analisis', 'codigo_error_ia', 'mensaje_error_ia'])
        return f'OK - Reporte {registro_id}'

    except Exception as exc:
        if AnalisisMunicipal.objects.filter(registro_id=registro_id, origen_clasificacion='MANUAL').exists():
            UbicacionFotografica.objects.filter(pk=registro_id).update(
                estado_analisis='COMPLETADO',
                codigo_error_ia='',
                mensaje_error_ia='',
            )
            logger.info('Reporte #%s fue clasificado manualmente durante el reintento IA; se conserva clasificación manual.', registro_id)
            return f'OMITIDO - Reporte {registro_id} clasificado manualmente'

        # Ante error 503/429, timeout o JSON inválido: mantener 'Pendiente de Análisis'
        # sin perder el reporte, registrar aviso amigable y reintentar con backoff.
        codigo_err, mensaje_err = _clasificar_error_ia(exc)
        UbicacionFotografica.objects.filter(pk=registro_id).update(
            estado_analisis='PENDIENTE_ANALISIS',
            codigo_error_ia=codigo_err,
            mensaje_error_ia=mensaje_err,
        )
        countdown = calcular_backoff_segundos(self.request.retries)
        logger.warning(
            'Error en análisis del reporte #%s (intento %s/%s). Reintento en %ss: %s',
            registro_id,
            self.request.retries + 1,
            self.max_retries,
            countdown,
            exc,
        )
        if self.request.called_directly or self.request.retries >= self.max_retries:
            logger.error(
                'Reintentos agotados o ejecución directa para reporte #%s; permanece en Pendiente de Análisis.',
                registro_id,
            )
            return f'PENDIENTE - Reporte {registro_id}: {exc}'
        try:
            raise self.retry(exc=exc, countdown=countdown)
        except MaxRetriesExceededError:
            logger.error(
                'Reintentos agotados para reporte #%s; permanece en Pendiente de Análisis.',
                registro_id,
            )
            return f'PENDIENTE - Reporte {registro_id} (reintentos agotados)'
