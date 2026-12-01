"""
Vistas web de GeoReportes Curicó.

Contiene el portal ciudadano (envío, confirmación, seguimiento por código y
descarga/verificación de comprobante PDF/QR sin exponer el folio interno), el
panel operativo para `staff` (listado, detalle, KPIs y mapa de calor), el login
diferenciado por rol RBAC y el endpoint `/health/`.
"""

import logging
from types import SimpleNamespace

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.core.files.base import ContentFile
from django.db import connection
from django.db.models import Count
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from .comprobante import generar_comprobante_pdf
from .forms import AsignacionForm, CierreForm, ClasificacionManualForm, UbicacionFotograficaForm
from .models import (
    AnalisisMunicipal,
    ComprobantePDF,
    Departamento,
    EventoHistorial,
    ReporteFallido,
    UbicacionFotografica,
)
from .notificaciones import (
    enviar_correo_asignacion,
    enviar_correo_cierre,
    enviar_correo_recepcion,
)
from .permisos import obtener_rol_usuario, requiere_roles
from .plazos import CalendarioHabil, calcular_semaforo
from .privacidad import anonimizar_archivo_imagen
from .tasks import tarea_analizar_registro_gemini
from .utils import normalizar_codigo

logger = logging.getLogger(__name__)

# Las pantallas internas del dashboard exigen rol 'staff' (ERS-RNF-03).
# Anónimos -> /login/; 'admin' y 'ciudadano' -> 403 Forbidden.
solo_funcionarios = requiere_roles('staff')


class LoginPorRolView(auth_views.LoginView):
    """Redirige tras iniciar sesión según el rol RBAC del usuario (ERS-RNF-03)."""

    template_name = 'reportes/login.html'

    def get_success_url(self):
        rol = obtener_rol_usuario(self.request.user)
        if rol == 'admin':
            return '/admin/'
        if rol == 'staff':
            return self.get_redirect_url() or reverse('lista_ubicaciones')
        return reverse('inicio')

# Etapas que ve el ciudadano en la página de seguimiento.
ETAPAS_SEGUIMIENTO = ['Recibido', 'En análisis', 'Clasificado', 'En proceso', 'Resuelto']

# Opciones de los filtros de la lista (ERS-IU-02).
ESTADOS_LISTA = [
    ('pendiente_ia', 'Sin analizar / en cola'),
    ('por_realizar', 'Por realizar'),
    ('en_proceso', 'En proceso'),
    ('terminado', 'Terminado'),
    ('descartado', 'Descartado o derivado'),
]
PRIORIDADES = ['Crítica', 'Alta', 'Media', 'Baja']
PLAZOS = ['Verde', 'Amarillo', 'Rojo']

# Intensidad de cada reporte en el mapa de calor, según su prioridad.
PESO_PRIORIDAD = {'Crítica': 1.0, 'Alta': 0.75, 'Media': 0.5, 'Baja': 0.25}
# Centro de la ciudad de Curicó, donde se abre el mapa.
CENTRO_CURICO = {'lat': -34.9854, 'lng': -71.2394}


# ──────────────────────────────────────────────
# Funciones auxiliares
# ──────────────────────────────────────────────
def _encolar_analisis(registro):
    """
    Marca el reporte como "Pendiente de Análisis" y lo envía a Celery.

    Si el broker no responde, el reporte permanece en "Pendiente de Análisis"
    para no perderse ni quedar bloqueado (ERS-IS-01, 13.1).
    """
    if registro.estado_analisis != 'PENDIENTE_ANALISIS':
        registro.estado_analisis = 'PENDIENTE_ANALISIS'
        registro.save(update_fields=['estado_analisis'])
    try:
        tarea_analizar_registro_gemini.delay(registro.pk)
    except Exception:
        logger.exception('No se pudo encolar el análisis del reporte %s', registro.pk)
        if registro.estado_analisis != 'PENDIENTE_ANALISIS':
            registro.estado_analisis = 'PENDIENTE_ANALISIS'
            registro.save(update_fields=['estado_analisis'])


def _departamento_sugerido(analisis):
    """Departamento de un análisis: el ya asignado o, si no hay, el sugerido."""
    if analisis is None:
        return None
    if analisis.departamento_asignado:
        return analisis.departamento_asignado
    if analisis.departamento_sugerido:
        return analisis.departamento_sugerido
    return None


def _origen(registro):
    """
    Expediente que gobierna el estado de un reporte: él mismo o, si es una
    adhesión (duplicado de otro), su expediente original (ERS-RF-05).
    """
    return registro.reporte_padre if registro.reporte_padre_id else registro


def _url_seguimiento(request, registro):
    """URL pública de seguimiento del reporte."""
    return (
        request.build_absolute_uri(reverse('seguimiento'))
        + f'?codigo={registro.codigo_seguimiento}'
    )


def calcular_kpis():
    """
    Calcula los indicadores clave de desempeño (sección 11.1 del informe):
    - TDR: Tasa de Deduplicación de Incidencias (%)
    - ICPL: Índice de Cumplimiento de Plazos Legales (<= 9 días hábiles, %)
    - P_IA: Precisión de Clasificación de la IA (%)
    - T_clasif.: Tiempo medio de clasificación IA (segundos, SLA < 15 s vs. 24 h manual)
    """
    total_reportes = UbicacionFotografica.objects.count()
    adhesiones = UbicacionFotografica.objects.filter(reporte_padre__isnull=False).count()
    tdr = round((adhesiones / total_reportes) * 100, 1) if total_reportes else 0.0

    calendario = CalendarioHabil.desde_bd()
    rojo_desde = getattr(settings, 'SEMAFORO_ROJO_DESDE', 9)
    cerrados_qs = AnalisisMunicipal.objects.filter(
        estado='TERMINADO',
        fecha_recepcion__isnull=False,
        fecha_cierre__isnull=False,
    )
    cerrados = cerrados_qs.count()
    cerrados_en_plazo = 0
    for item in cerrados_qs:
        sem = calcular_semaforo(item, calendario)
        if sem and sem['dias'] < rojo_desde:
            cerrados_en_plazo += 1
    icpl = round((cerrados_en_plazo / cerrados) * 100, 1) if cerrados else 100.0

    ia_qs = AnalisisMunicipal.objects.filter(
        origen_clasificacion='IA',
        clasificacion_validada__isnull=False,
    )
    ia_evaluados = ia_qs.count()
    ia_validados = ia_qs.filter(clasificacion_validada=True).count()
    p_ia = round((ia_validados / ia_evaluados) * 100, 1) if ia_evaluados else None

    tiempos_ia = []
    for item in AnalisisMunicipal.objects.filter(
        origen_clasificacion='IA',
        fecha_analisis__isnull=False,
    ).select_related('registro'):
        if item.registro_id and item.registro.fecha:
            delta = (item.fecha_analisis - item.registro.fecha).total_seconds()
            tiempos_ia.append(max(0.0, delta))

    t_clasificacion_muestras = len(tiempos_ia)
    t_clasificacion_seg = (
        round(sum(tiempos_ia) / t_clasificacion_muestras, 2)
        if t_clasificacion_muestras
        else None
    )
    reduccion_t_clasificacion = (
        round(max(0.0, ((86400.0 - t_clasificacion_seg) / 86400.0) * 100.0), 2)
        if t_clasificacion_seg is not None
        else None
    )
    t_clasificacion_cumple_sla = (
        t_clasificacion_seg < 15.0 if t_clasificacion_seg is not None else None
    )

    return {
        'total_reportes': total_reportes,
        'adhesiones': adhesiones,
        'tdr': tdr,
        'cerrados': cerrados,
        'cerrados_en_plazo': cerrados_en_plazo,
        'icpl': icpl,
        'ia_evaluados': ia_evaluados,
        'ia_validados': ia_validados,
        'p_ia': p_ia,
        't_clasificacion_seg': t_clasificacion_seg,
        't_clasificacion_muestras': t_clasificacion_muestras,
        'reduccion_t_clasificacion': reduccion_t_clasificacion,
        't_clasificacion_cumple_sla': t_clasificacion_cumple_sla,
    }


def _url_verificacion_comprobante(request, comprobante):
    """URL pública del código QR para verificar un comprobante oficial (ERS-RF-06)."""
    return request.build_absolute_uri(
        reverse('verificar_comprobante', args=[comprobante.codigo_qr_hash])
    )


def _obtener_o_crear_comprobante(request, registro, analisis):
    """
    Obtiene o emite y persiste el ComprobantePDF oficial de un reporte aceptado
    (hash SHA-256, timestamp de emisión y copia PDF con código QR).
    """
    recepcion = analisis.fecha_recepcion
    if registro.reporte_padre_id:
        recepcion = max(recepcion, registro.fecha)

    comprobante = getattr(registro, 'comprobante', None)
    if comprobante is None:
        codigo_hash = ComprobantePDF.generar_hash(
            registro.folio, registro.codigo_seguimiento, recepcion
        )
        comprobante, _ = ComprobantePDF.objects.get_or_create(
            registro=registro,
            defaults={'codigo_qr_hash': codigo_hash},
        )

    datos = SimpleNamespace(
        fecha_recepcion=recepcion,
        departamento_asignado=analisis.departamento_asignado,
        departamento_sugerido=analisis.departamento_sugerido,
    )
    pdf_bytes = generar_comprobante_pdf(
        registro,
        datos,
        _url_verificacion_comprobante(request, comprobante),
        codigo_hash=comprobante.codigo_qr_hash,
        timestamp_emision=comprobante.timestamp_emision,
    )
    if not comprobante.archivo_pdf:
        comprobante.archivo_pdf.save(
            f'comprobante_{registro.codigo_seguimiento}.pdf',
            ContentFile(pdf_bytes),
            save=True,
        )
    return comprobante, pdf_bytes


def _estado_lista(reg):
    """Estado de un reporte para el filtro de la lista."""
    analisis = getattr(reg, 'analisis', None)
    if analisis:
        return {
            'POR_REALIZAR': 'por_realizar',
            'EN_PROCESO': 'en_proceso',
            'TERMINADO': 'terminado',
        }.get(analisis.estado, 'por_realizar')
    if reg.motivo_descarte:
        return 'descartado'
    return 'pendiente_ia'


def _estado_publico(registro, analisis, reporte_fallido):
    """
    Traduce el estado interno del reporte a un mensaje para el ciudadano.

    Devuelve un dict con: etiqueta, detalle, clase (color Bootstrap),
    paso (1 a 5, o None si el reporte no procede), etapas, porcentaje,
    pendiente (se refresca sola la página) y derivacion (tipo de
    organismo externo, si corresponde).
    """
    def resultado(etiqueta, detalle, clase, paso, derivacion=''):
        etapas = []
        if paso:
            etapas = [
                {'nombre': nombre, 'activa': numero <= paso}
                for numero, nombre in enumerate(ETAPAS_SEGUIMIENTO, start=1)
            ]
        return {
            'etiqueta': etiqueta,
            'detalle': detalle,
            'clase': clase,
            'paso': paso,
            'porcentaje': paso * 20 if paso else None,
            'etapas': etapas,
            'pendiente': registro.estado_analisis in ('PENDIENTE_ANALISIS', 'EN_COLA', 'PROCESANDO'),
            'derivacion': derivacion,
            'codigo_error_ia': registro.codigo_error_ia,
            'aviso_ia': registro.mensaje_error_ia,
        }

    estado = registro.estado_analisis

    if estado == 'PENDIENTE_ANALISIS':
        if registro.codigo_error_ia == '503':
            return resultado(
                'Pendiente de Análisis',
                'El análisis automático sufrió un Error 503 por alta demanda temporal en la IA. '
                'Tu reporte quedó guardado y se reintentará automáticamente.',
                'warning',
                2,
            )
        return resultado('Pendiente de Análisis', 'Tu reporte fue recibido y está pendiente de análisis automático.', 'warning', 2)
    if estado == 'EN_COLA':
        return resultado('En cola', 'Tu reporte está en la fila para ser analizado automáticamente.', 'warning', 2)
    if estado == 'PROCESANDO':
        return resultado('Analizando', 'Estamos analizando la fotografía y la descripción de tu reporte.', 'info', 2)
    if estado == 'ERROR':
        return resultado('En revisión', 'No pudimos clasificar tu reporte de forma automática. Será revisado por el equipo municipal.', 'secondary', 2)

    if analisis:
        if analisis.estado == 'TERMINADO':
            return resultado('Resuelto', 'El problema fue atendido y el reporte quedó cerrado.', 'success', 5)
        if analisis.estado == 'EN_PROCESO':
            return resultado('En proceso', 'Una cuadrilla municipal está a cargo de tu reporte.', 'primary', 4)
        if analisis.fecha_recepcion:
            return resultado('Recibido formalmente', 'La municipalidad aceptó tu reporte. Ya puedes descargar tu comprobante.', 'primary', 3)
        return resultado('Clasificado', 'Tu reporte fue clasificado y está pendiente de aceptación formal por la municipalidad.', 'primary', 3)

    if reporte_fallido:
        motivo = reporte_fallido.motivo_descarte
        if motivo == 'DERIVACION_EXTERNA' and reporte_fallido.tipo_derivacion == 'FAUNA_SILVESTRE':
            return resultado(
                'Derivado al SAG (fauna silvestre)',
                'Tu reporte trata de fauna silvestre, que NO es competencia municipal: la atiende el Servicio '
                'Agrícola y Ganadero (SAG). Si el animal está herido, atrapado o desorientado, contacta al SAG. '
                'Si está sano, no lo molestes ni lo alimentes: déjalo que se reubique solo.',
                'warning', None, 'FAUNA_SILVESTRE',
            )
        if motivo == 'DERIVACION_EXTERNA':
            return resultado(
                'Derivado a organismo externo',
                'Tu reporte corresponde a un delito o a una emergencia que NO es competencia municipal. '
                'Comunícate directamente con los organismos de emergencia.',
                'warning', None, reporte_fallido.tipo_derivacion,
            )
        if motivo == 'MODERACION':
            return resultado(
                'Rechazado por moderación',
                'Tu reporte no pudo tramitarse porque contiene lenguaje ofensivo o discriminatorio, o datos '
                'personales. Puedes enviar uno nuevo describiendo solo el problema del espacio público.',
                'danger', None,
            )
        if motivo == 'FUERA_COMPETENCIA':
            return resultado(
                'Fuera de competencia municipal',
                'Tu solicitud no corresponde a una materia que atienda la Municipalidad. Para consultas, trámites o '
                'reclamos, puedes acudir a la Oficina de Informaciones, Reclamos y Sugerencias (OIRS) o a la institución '
                'que corresponda.',
                'secondary', None,
            )
        return resultado(
            'No procede',
            f'Tu reporte no pudo ser tramitado. Motivo: {reporte_fallido.get_motivo_descarte_display()}.',
            'danger', None,
        )

    return resultado('Recibido', 'Tu reporte fue recibido y está pendiente de análisis.', 'secondary', 1)


# ──────────────────────────────────────────────
# Vistas internas (solo funcionarios)
# ──────────────────────────────────────────────
@solo_funcionarios
def lista_ubicaciones(request):
    """
    Lista de reportes con filtros por estado, departamento, urgencia y plazo
    (ERS-IU-02). Muestra solo los expedientes originales: los reportes
    duplicados quedan agrupados bajo su original (ERS-RF-05).
    """
    registros = (
        UbicacionFotografica.objects
        .filter(reporte_padre__isnull=True)
        .select_related(
            'analisis__departamento_sugerido',
            'analisis__departamento_asignado',
        )
        .prefetch_related('adhesiones')
        .order_by('-fecha')
    )
    # Motivo de descarte de cada foto rechazada (una sola consulta).
    motivos = dict(ReporteFallido.objects.values_list('foto', 'motivo_descarte'))
    fotos_fallidas = set(motivos)
    calendario = CalendarioHabil.desde_bd()

    filtros = {
        'estado': request.GET.get('estado', ''),
        'departamento': request.GET.get('departamento', ''),
        'prioridad': request.GET.get('prioridad', ''),
        'plazo': request.GET.get('plazo', ''),
        'adhesiones': request.GET.get('adhesiones', ''),
    }

    # Resumen de las tarjetas del panel: se cuenta ANTES de filtrar, para que
    # los números no cambien al usar los filtros.
    resumen = {'pendiente_ia': 0, 'por_realizar': 0, 'en_proceso': 0,
               'terminado': 0, 'descartado': 0, 'rojo': 0}

    lista = []
    for reg in registros:
        # Versión corta de la dirección para la tabla.
        if reg.direccion:
            partes = [p.strip() for p in reg.direccion.split(',')]
            if len(partes) >= 2:
                reg.direccion_corta = f'{partes[0]}, {partes[-2]}'
            else:
                reg.direccion_corta = partes[0]
        else:
            reg.direccion_corta = 'Dirección no especificada'

        analisis = getattr(reg, 'analisis', None)
        reg.motivo_descarte = motivos.get(reg.imagen.name)
        reg.semaforo = calcular_semaforo(analisis, calendario)
        reg.lista_adhesiones = sorted(
            reg.adhesiones.all(),
            key=lambda h: h.fecha,
            reverse=True,
        )
        reg.n_adhesiones = len(reg.lista_adhesiones)
        departamento = _departamento_sugerido(analisis)

        estado_reg = _estado_lista(reg)
        resumen[estado_reg] += 1
        if reg.semaforo and reg.semaforo['color'] == 'Rojo' and not reg.semaforo['cerrado']:
            resumen['rojo'] += 1

        # Filtros (se aplican aquí porque el semáforo se calcula en Python).
        if filtros['estado'] and estado_reg != filtros['estado']:
            continue
        if filtros['departamento'] and (departamento is None or str(departamento.pk) != filtros['departamento']):
            continue
        if filtros['prioridad'] and (analisis is None or analisis.prioridad != filtros['prioridad']):
            continue
        if filtros['plazo'] and (reg.semaforo is None or reg.semaforo['color'] != filtros['plazo']):
            continue
        if filtros['adhesiones'] == '1' and reg.n_adhesiones == 0:
            continue
        lista.append(reg)

    return render(
        request,
        'reportes/lista.html',
        {
            'registros': lista,
            'fotos_fallidas': fotos_fallidas,
            # Sin feriados del año actual, el semáforo podría contar mal.
            'aviso_feriados': not calendario.tiene_anio(timezone.localdate().year),
            'resumen': resumen,
            'kpis': calcular_kpis(),
            'filtros': filtros,
            'hay_filtros': any(filtros.values()),
            'estados_opciones': ESTADOS_LISTA,
            'prioridades': PRIORIDADES,
            'plazos': PLAZOS,
            'departamentos': Departamento.objects.filter(activo=True).order_by('id'),
        },
    )


@solo_funcionarios
def mapa_calor(request):
    """
    Mapa de calor comunal (ERS-IU-02). Cada expediente aporta intensidad según
    su prioridad, y cada reporte duplicado adherido suma intensidad en su
    propio punto (más reportes en un lugar = zona más caliente).
    """
    departamento_id = request.GET.get('departamento', '')
    expedientes = (
        UbicacionFotografica.objects
        .filter(analisis__isnull=False)
        .select_related('analisis__departamento_sugerido', 'analisis__departamento_asignado')
        .prefetch_related('adhesiones')
    )

    puntos = []
    for reg in expedientes:
        analisis = reg.analisis
        departamento = _departamento_sugerido(analisis)
        if departamento_id and (departamento is None or str(departamento.pk) != departamento_id):
            continue

        peso = PESO_PRIORIDAD.get(analisis.prioridad, 0.25)
        puntos.append({
            'lat': float(reg.latitud),
            'lng': float(reg.longitud),
            'peso': peso,
            'marcador': True,
            'folio': reg.folio,
            'prioridad': analisis.prioridad or 'Sin prioridad',
            'estado': analisis.get_estado_display(),
            'url': reverse('detalle_ubicacion', args=[reg.pk]),
        })
        for hijo in reg.adhesiones.all():
            puntos.append({
                'lat': float(hijo.latitud),
                'lng': float(hijo.longitud),
                'peso': peso,
                'marcador': False,
            })

    return render(
        request,
        'reportes/mapa.html',
        {
            'puntos': puntos,
            'total_expedientes': sum(1 for p in puntos if p['marcador']),
            'total_adhesiones': sum(1 for p in puntos if not p['marcador']),
            'poligono': getattr(settings, 'GEOFENCING_POLIGONO', []),
            'caja': settings.GEOFENCING_BBOX,
            'centro': CENTRO_CURICO,
            'departamentos': Departamento.objects.filter(activo=True).order_by('id'),
            'departamento_id': departamento_id,
        },
    )


@solo_funcionarios
def detalle_ubicacion(request, pk):
    """
    Detalle de un reporte para el funcionario: análisis de IA, gestión
    (recepción formal, asignación, cierre con evidencia) e historial.
    """
    registro = get_object_or_404(UbicacionFotografica, pk=pk)
    analisis = getattr(registro, 'analisis', None)
    reporte_fallido = ReporteFallido.objects.filter(foto=registro.imagen).first()

    form_asignar = AsignacionForm(initial={'departamento': _departamento_sugerido(analisis)})
    form_cerrar = CierreForm()
    form_clasificar = ClasificacionManualForm()
    form_corregir_ia = (
        ClasificacionManualForm(
            prefix='corregir',
            initial={
                'departamento': _departamento_sugerido(analisis),
                'prioridad': analisis.prioridad or 'Media',
                'sector_afectado': analisis.sector_afectado or '',
                'diagnostico': analisis.diagnostico_ia or '',
            },
        )
        if analisis is not None
        else None
    )

    if request.method == 'POST':
        accion = 'analizar' if 'analizar' in request.POST else request.POST.get('accion', '')
        volver = redirect('detalle_ubicacion', pk=registro.pk)

        if accion == 'desvincular_adhesion':
            hijo_id = request.POST.get('hijo_id') or str(registro.pk)
            hijo = get_object_or_404(UbicacionFotografica, pk=hijo_id)
            if not hijo.reporte_padre_id or (
                hijo.pk != registro.pk and hijo.reporte_padre_id != registro.pk
            ):
                messages.error(request, 'El reporte seleccionado no es una adhesión válida de este expediente.')
                return volver

            padre_anterior = hijo.reporte_padre
            hijo.reporte_padre = None
            hijo.estado_analisis = 'SIN_ANALIZAR'
            hijo.save(update_fields=['reporte_padre', 'estado_analisis'])

            EventoHistorial.registrar(
                hijo,
                'DESVINCULACION',
                f'Desvinculado manualmente del expediente {padre_anterior.folio}; queda como expediente independiente.',
                request.user,
            )
            EventoHistorial.registrar(
                padre_anterior,
                'DESVINCULACION',
                f'Se desvinculó la adhesión {hijo.folio} para gestionarse de forma independiente.',
                request.user,
            )
            messages.success(
                request,
                f'Reporte {hijo.folio} desvinculado de {padre_anterior.folio}. '
                'Ahora puede analizarse o clasificarse por separado.',
            )
            return redirect('detalle_ubicacion', pk=hijo.pk if hijo.pk == registro.pk else padre_anterior.pk)

        if accion == 'analizar':
            # Reanálisis manual (primer intento o reintento tras un error).
            if analisis and analisis.fecha_recepcion:
                messages.error(request, 'Este reporte ya fue aceptado formalmente; no se puede volver a analizar.')
            else:
                _encolar_analisis(registro)
            return volver

        if accion == 'clasificar_manual':
            # Contingencia 13.2.b: clasificación manual si la IA no responde o está caída.
            if analisis is not None or registro.reporte_padre_id:
                messages.error(request, 'Este reporte ya cuenta con clasificación o está adherido a otro expediente.')
                return volver
            form_clasificar = ClasificacionManualForm(request.POST)
            if form_clasificar.is_valid():
                depto = form_clasificar.cleaned_data['departamento']
                prioridad = form_clasificar.cleaned_data['prioridad']
                sector = form_clasificar.cleaned_data['sector_afectado'].strip()
                diagnostico = form_clasificar.cleaned_data['diagnostico'].strip() or (
                    f'Clasificación manual realizada por {request.user.get_username()}.'
                )
                ReporteFallido.objects.filter(foto=registro.imagen).delete()
                AnalisisMunicipal.objects.create(
                    registro=registro,
                    prioridad=prioridad,
                    departamento_sugerido=depto,
                    sector_afectado=sector,
                    diagnostico_ia=diagnostico,
                    origen_clasificacion='MANUAL',
                )
                registro.estado_analisis = 'COMPLETADO'
                registro.codigo_error_ia = ''
                registro.mensaje_error_ia = ''
                registro.save(update_fields=['estado_analisis', 'codigo_error_ia', 'mensaje_error_ia'])
                EventoHistorial.registrar(
                    registro,
                    'CLASIFICACION_MANUAL',
                    f'Clasificado manualmente por funcionario: {depto.nombre} / {sector}. Prioridad {prioridad}.',
                    request.user,
                )
                messages.success(request, f'Reporte clasificado manualmente en {depto.nombre}.')
                return volver

        if accion == 'corregir_ia':
            # Corrección discreta solo cuando la IA falla; marca P_IA como corregida.
            if analisis is None or analisis.estado == 'TERMINADO':
                messages.error(request, 'No se puede corregir un reporte sin análisis o ya cerrado.')
                return volver
            form_corregir_ia = ClasificacionManualForm(request.POST, prefix='corregir')
            if form_corregir_ia.is_valid():
                nuevo_depto = form_corregir_ia.cleaned_data['departamento']
                nueva_prioridad = form_corregir_ia.cleaned_data['prioridad']
                nuevo_sector = form_corregir_ia.cleaned_data['sector_afectado'].strip()
                nuevo_diagnostico = form_corregir_ia.cleaned_data['diagnostico'].strip()

                cambios = []
                depto_previo = _departamento_sugerido(analisis)
                if depto_previo != nuevo_depto:
                    cambios.append(f'departamento: {nuevo_depto.nombre}')
                if analisis.prioridad != nueva_prioridad:
                    cambios.append(f'urgencia: {nueva_prioridad}')
                if (analisis.sector_afectado or '') != nuevo_sector:
                    cambios.append(f'sector: {nuevo_sector}')
                if nuevo_diagnostico and nuevo_diagnostico != (analisis.diagnostico_ia or '').strip():
                    cambios.append('diagnóstico actualizado')

                campos = ['departamento_sugerido', 'prioridad', 'sector_afectado']
                analisis.departamento_sugerido = nuevo_depto
                if analisis.departamento_asignado_id is not None:
                    analisis.departamento_asignado = nuevo_depto
                    campos.append('departamento_asignado')
                analisis.prioridad = nueva_prioridad
                analisis.sector_afectado = nuevo_sector
                if nuevo_diagnostico:
                    analisis.diagnostico_ia = nuevo_diagnostico
                    campos.append('diagnostico_ia')
                if analisis.origen_clasificacion == 'IA':
                    analisis.clasificacion_validada = False
                    campos.append('clasificacion_validada')
                analisis.save(update_fields=campos)

                resumen_cambios = ', '.join(cambios) if cambios else 'ajuste de clasificación'
                EventoHistorial.registrar(
                    registro,
                    'VALIDACION_IA',
                    f'Clasificación corregida por funcionario ({resumen_cambios}).',
                    request.user,
                )
                messages.success(request, 'Clasificación corregida correctamente.')
                return volver

        if accion == 'recepcionar':
            # Aceptación formal (ERS-RF-06): emite el comprobante e inicia
            # el conteo de días hábiles. Si la IA clasificó y no fue corregida,
            # queda validada implícitamente para P_IA sin fricción extra.
            if analisis is None:
                messages.error(request, 'Solo se pueden aceptar reportes clasificados como falla real.')
            elif analisis.fecha_recepcion:
                messages.info(request, 'Este reporte ya había sido aceptado.')
            else:
                analisis.fecha_recepcion = timezone.now()
                campos_recepcion = ['fecha_recepcion']
                if analisis.origen_clasificacion == 'IA' and analisis.clasificacion_validada is None:
                    analisis.clasificacion_validada = True
                    campos_recepcion.append('clasificacion_validada')
                analisis.save(update_fields=campos_recepcion)
                _, pdf_bytes = _obtener_o_crear_comprobante(request, registro, analisis)
                url_seguimiento = (
                    request.build_absolute_uri(reverse('seguimiento'))
                    + f'?codigo={registro.codigo_seguimiento}'
                )
                avisado_recepcion = enviar_correo_recepcion(
                    registro, analisis, url_seguimiento, pdf_bytes=pdf_bytes
                )
                nota_correo = (
                    ' Se envió el comprobante por correo al ciudadano.'
                    if avisado_recepcion else ''
                )
                EventoHistorial.registrar(
                    registro, 'RECEPCION',
                    f'Reporte aceptado formalmente. Comprobante emitido con folio {registro.folio}. '
                    'Comienza el conteo de días hábiles.' + nota_correo,
                    request.user,
                )
                messages.success(
                    request,
                    'Reporte aceptado. El comprobante ya está disponible y comenzó el conteo de días hábiles.'
                    + nota_correo,
                )
            return volver

        if accion == 'asignar':
            # Asignación a una dirección municipal (ERS-RF-07) y aviso a su correo.
            if analisis is None or not analisis.fecha_recepcion or analisis.estado == 'TERMINADO':
                messages.error(request, 'Primero acepta el reporte; no se puede asignar uno cerrado.')
                return volver
            form_asignar = AsignacionForm(request.POST)
            if form_asignar.is_valid():
                departamento = form_asignar.cleaned_data['departamento']
                fecha = form_asignar.cleaned_data['fecha_inspeccion']
                analisis.departamento_asignado = departamento
                analisis.fecha_inspeccion = fecha
                analisis.estado = 'EN_PROCESO'
                campos_actualizar = ['departamento_asignado', 'fecha_inspeccion', 'estado']
                if analisis.origen_clasificacion == 'IA' and analisis.departamento_sugerido_id:
                    if departamento.pk != analisis.departamento_sugerido_id:
                        analisis.clasificacion_validada = False
                        campos_actualizar.append('clasificacion_validada')
                    elif analisis.clasificacion_validada is None:
                        analisis.clasificacion_validada = True
                        campos_actualizar.append('clasificacion_validada')
                analisis.save(update_fields=campos_actualizar)

                url_detalle = request.build_absolute_uri(reverse('detalle_ubicacion', args=[registro.pk]))
                avisado = enviar_correo_asignacion(registro, analisis, departamento, url_detalle)
                if avisado:
                    nota_historial = f' Aviso enviado a {departamento.email_notificaciones}.'
                    aviso = f' Se avisó por correo a {departamento.email_notificaciones}.'
                elif not departamento.email_notificaciones:
                    nota_historial = ' El departamento no tiene correo de avisos configurado.'
                    aviso = ' El departamento no tiene un correo de avisos configurado, por lo que no se envió notificación.'
                else:
                    nota_historial = ' No se pudo enviar el aviso por correo.'
                    aviso = ' No se pudo enviar el aviso por correo (revisa el log).'

                EventoHistorial.registrar(
                    registro, 'ASIGNACION',
                    f'Asignado a {departamento.nombre}. Inspección programada para el {fecha:%d/%m/%Y}.'
                    + nota_historial,
                    request.user,
                )
                messages.success(request, f'Reporte asignado a {departamento.nombre}.' + aviso)
                return volver

        elif accion == 'cerrar':
            # Cierre con evidencia (ERS-RF-09) y aviso al ciudadano.
            if analisis is None or analisis.estado != 'EN_PROCESO':
                messages.error(request, 'Solo se puede cerrar un reporte que esté en proceso (asignado).')
                return volver
            form_cerrar = CierreForm(request.POST, request.FILES)
            if form_cerrar.is_valid():
                foto_anonimizada = anonimizar_archivo_imagen(
                    form_cerrar.cleaned_data['foto_cierre']
                )
                analisis.foto_cierre = foto_anonimizada
                analisis.observaciones_cierre = form_cerrar.cleaned_data['observaciones']
                analisis.fecha_cierre = timezone.now()
                analisis.estado = 'TERMINADO'
                analisis.save(update_fields=['foto_cierre', 'observaciones_cierre', 'fecha_cierre', 'estado'])
                EventoHistorial.registrar(
                    registro, 'CIERRE',
                    'Expediente cerrado con fotografía de evidencia.', request.user,
                )
                enviado = enviar_correo_cierre(registro, analisis, _url_seguimiento(request, registro))
                if enviado:
                    aviso = ' Se envió un correo al ciudadano.'
                elif not registro.email_contacto:
                    aviso = ' El ciudadano no dejó correo, por lo que no se envió notificación.'
                else:
                    aviso = ' No se pudo enviar el correo al ciudadano (revisa el log).'
                messages.success(request, 'Expediente cerrado.' + aviso)
                return volver

        # Si el formulario era inválido, se muestra de nuevo con sus errores.

    return render(
        request,
        'reportes/detalle.html',
        {
            'registro': registro,
            'analisis': analisis,
            'reporte_fallido': reporte_fallido,
            'form_asignar': form_asignar,
            'form_cerrar': form_cerrar,
            'form_clasificar': form_clasificar,
            'form_corregir_ia': form_corregir_ia,
            'abrir_corregir_ia': bool(form_corregir_ia and form_corregir_ia.errors),
            'semaforo': calcular_semaforo(analisis, CalendarioHabil.desde_bd()),
            'historial': registro.historial.select_related('usuario'),
            'adhesiones': registro.adhesiones.order_by('-fecha'),
        },
    )


@solo_funcionarios
def tabla_departamentos_y_reportes(request):
    """Vista de catálogo: lista los departamentos municipales y su carga asociada."""
    departamentos = Departamento.objects.order_by('id')
    sugeridos = dict(
        AnalisisMunicipal.objects
        .filter(departamento_asignado__isnull=True, departamento_sugerido__isnull=False)
        .values_list('departamento_sugerido_id')
        .annotate(total=Count('pk'))
    )
    asignados = dict(
        AnalisisMunicipal.objects
        .filter(departamento_asignado__isnull=False)
        .values_list('departamento_asignado_id')
        .annotate(total=Count('pk'))
    )
    for depto in departamentos:
        depto.total_reportes = sugeridos.get(depto.pk, 0) + asignados.get(depto.pk, 0)

    return render(
        request,
        'reportes/departamentos.html',
        {'departamentos': departamentos},
    )


# ──────────────────────────────────────────────
# Vistas públicas (ciudadanos)
# ──────────────────────────────────────────────
def inicio(request):
    """
    Página de inicio pública: explica el servicio y lleva al ciudadano a
    enviar un reporte o a consultar uno ya enviado. No requiere cuenta.
    """
    return render(
        request,
        'reportes/inicio.html',
        {
            'total_reportes': UbicacionFotografica.objects.count(),
            'resueltos': AnalisisMunicipal.objects.filter(estado='TERMINADO').count(),
        },
    )


def subir_ubicacion(request):
    """Formulario para que el ciudadano suba un nuevo reporte con foto y ubicación GPS."""
    if request.method == 'POST':
        form = UbicacionFotograficaForm(request.POST, request.FILES)
        if form.is_valid():
            registro = form.save()
            # Análisis automático (RNF-01): el reporte entra solo a la cola
            # de Celery y el ciudadano recibe su confirmación de inmediato.
            _encolar_analisis(registro)
            return redirect('confirmacion_ubicacion', codigo=registro.codigo_seguimiento)
    else:
        form = UbicacionFotograficaForm()

    return render(request, 'reportes/subir.html', {'form': form})


def confirmacion_ubicacion(request, codigo):
    """
    Pantalla que ve el ciudadano justo después de subir su reporte, con su
    folio y su código de seguimiento (RF-01). Se accede por código, no por
    ID, para que no se pueda ver el reporte de otra persona.
    """
    registro = get_object_or_404(
        UbicacionFotografica, codigo_seguimiento=normalizar_codigo(codigo)
    )
    return render(request, 'reportes/confirmacion.html', {'registro': registro})


def seguimiento_reporte(request):
    """
    Consulta pública del estado de un reporte. El ciudadano ingresa su
    código de seguimiento (parámetro GET 'codigo') y ve en qué etapa va.
    Solo se muestra información básica (sin foto original ni dirección).

    Si su reporte fue agrupado con otro similar (ERS-RF-05), ve el avance
    del expediente original, que es el que gestiona la municipalidad.
    """
    codigo_ingresado = (request.GET.get('codigo') or '').strip()
    registro = None
    estado = None
    analisis = None
    agrupado_con = None
    error = None

    if codigo_ingresado:
        registro = (
            UbicacionFotografica.objects
            .select_related(
                'analisis__departamento_sugerido',
                'analisis__departamento_asignado',
                'reporte_padre__analisis__departamento_sugerido',
                'reporte_padre__analisis__departamento_asignado',
            )
            .filter(codigo_seguimiento=normalizar_codigo(codigo_ingresado))
            .first()
        )
        if registro is None:
            error = 'No encontramos ningún reporte con ese código. Revisa que esté bien escrito.'
        else:
            origen = _origen(registro)
            agrupado_con = registro.reporte_padre
            analisis = getattr(origen, 'analisis', None)
            reporte_fallido = (
                None if agrupado_con
                else ReporteFallido.objects.filter(foto=registro.imagen).first()
            )
            estado = _estado_publico(registro, analisis, reporte_fallido)

    return render(
        request,
        'reportes/seguimiento.html',
        {
            'codigo_ingresado': codigo_ingresado,
            'registro': registro,
            'analisis': analisis,
            'agrupado_con': agrupado_con,
            'estado': estado,
            'error': error,
        },
    )


def comprobante_pdf(request, codigo):
    """
    Descarga del Comprobante de Recepción Digital en PDF (ERS-RF-06).
    Solo existe una vez que el funcionario aceptó formalmente el reporte.
    Se accede por código de seguimiento, igual que la consulta pública.
    """
    registro = get_object_or_404(
        UbicacionFotografica, codigo_seguimiento=normalizar_codigo(codigo)
    )
    analisis = getattr(_origen(registro), 'analisis', None)
    if analisis is None or analisis.fecha_recepcion is None:
        raise Http404('El comprobante estará disponible cuando la municipalidad acepte formalmente el reporte.')

    _, pdf = _obtener_o_crear_comprobante(request, registro, analisis)
    respuesta = HttpResponse(pdf, content_type='application/pdf')
    respuesta['Content-Disposition'] = f'attachment; filename="comprobante_{registro.codigo_seguimiento}.pdf"'
    return respuesta


def verificar_comprobante(request, codigo_hash):
    """
    Página pública de verificación del comprobante PDF mediante código QR (ERS-RF-06).
    Muestra únicamente datos públicos del trámite (sin datos personales del ciudadano).
    """
    comprobante = (
        ComprobantePDF.objects
        .select_related(
            'registro__analisis__departamento_sugerido',
            'registro__analisis__departamento_asignado',
            'registro__reporte_padre__analisis__departamento_sugerido',
            'registro__reporte_padre__analisis__departamento_asignado',
        )
        .filter(codigo_qr_hash=codigo_hash)
        .first()
    )
    if comprobante is None:
        return render(
            request,
            'reportes/verificar_comprobante.html',
            {'valido': False, 'comprobante': None},
            status=404,
        )

    registro = comprobante.registro
    origen = _origen(registro)
    analisis = getattr(origen, 'analisis', None)
    recepcion = None
    if analisis and analisis.fecha_recepcion:
        recepcion = (
            max(analisis.fecha_recepcion, registro.fecha)
            if registro.reporte_padre_id
            else analisis.fecha_recepcion
        )
    departamento = _departamento_sugerido(analisis)
    estado = _estado_publico(registro, analisis, None)

    return render(
        request,
        'reportes/verificar_comprobante.html',
        {
            'valido': True,
            'comprobante': comprobante,
            'registro': registro,
            'analisis': analisis,
            'fecha_recepcion': recepcion,
            'area_responsable': departamento.nombre if departamento else None,
            'estado': estado,
        },
    )


def healthcheck(request):
    """Endpoint ligero de salud para Docker, balanceadores y monitoreo externo."""
    try:
        connection.ensure_connection()
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchone()
        return JsonResponse({'status': 'ok', 'database': 'ok'})
    except Exception:
        logger.exception('Fallo en verificación de salud /health/')
        return JsonResponse(
            {'status': 'error', 'database': 'error'},
            status=503,
        )
