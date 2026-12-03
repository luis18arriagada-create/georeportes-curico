"""
Capa API RESTful con Django REST Framework y RBAC (ERS-RNF-03, ERS-RNF-01).

Autenticación por sesión segura de Django (`SessionAuthentication`) y permisos
diferenciados para los roles `admin`, `staff` y `ciudadano`.
"""

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.db.models import Count
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .forms import UbicacionFotograficaForm
from .models import Departamento, ReporteFallido, UbicacionFotografica
from .permisos import (
    EsAdministrador,
    EsFuncionario,
    es_administrador,
    es_funcionario,
    obtener_rol_usuario,
)
from .plazos import CalendarioHabil, calcular_semaforo
from .utils import normalizar_codigo
from .views import (
    _departamento_sugerido,
    _encolar_analisis,
    _estado_lista,
    _estado_publico,
    _origen,
    calcular_kpis,
)


class PerfilActualAPIView(APIView):
    """Retorna el usuario autenticado y su rol RBAC efectivo."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response({
            'username': request.user.get_username(),
            'rol': obtener_rol_usuario(request.user),
            'es_funcionario': es_funcionario(request.user),
            'es_admin': es_administrador(request.user),
        })


class ReporteListaCrearAPIView(APIView):
    """
    POST /api/reportes/: ingesta ciudadana pública (RF-01, RNF-01).
    GET  /api/reportes/: listado interno para funcionarios (staff).
    """

    def get_permissions(self):
        if self.request.method == 'POST':
            return [AllowAny()]
        return [EsFuncionario()]

    def get(self, request):
        estado_filtro = request.query_params.get('estado', '')
        depto_filtro = request.query_params.get('departamento', '')
        prioridad_filtro = request.query_params.get('prioridad', '')

        registros = (
            UbicacionFotografica.objects
            .filter(reporte_padre__isnull=True)
            .select_related(
                'analisis__departamento_sugerido',
                'analisis__departamento_asignado',
            )
            .order_by('-fecha')
        )
        motivos = dict(ReporteFallido.objects.values_list('foto', 'motivo_descarte'))
        adhesiones = dict(
            UbicacionFotografica.objects
            .filter(reporte_padre__isnull=False)
            .values_list('reporte_padre_id')
            .annotate(total=Count('pk'))
        )
        calendario = CalendarioHabil.desde_bd()

        items = []
        for reg in registros:
            analisis = getattr(reg, 'analisis', None)
            reg.motivo_descarte = motivos.get(reg.imagen.name)
            estado_reg = _estado_lista(reg)
            depto = _departamento_sugerido(analisis)
            semaforo = calcular_semaforo(analisis, calendario)

            if estado_filtro and estado_reg != estado_filtro:
                continue
            if depto_filtro and (depto is None or str(depto.pk) != str(depto_filtro)):
                continue
            if prioridad_filtro and (analisis is None or analisis.prioridad != prioridad_filtro):
                continue

            items.append({
                'id': reg.pk,
                'folio': reg.folio,
                'codigo_seguimiento': reg.codigo_seguimiento,
                'estado_analisis': reg.estado_analisis,
                'estado_gestion': estado_reg,
                'prioridad': analisis.prioridad if analisis else None,
                'departamento': depto.nombre if depto else None,
                'latitud': float(reg.latitud),
                'longitud': float(reg.longitud),
                'direccion': reg.direccion,
                'fecha': reg.fecha.isoformat(),
                'semaforo': semaforo,
                'adhesiones': adhesiones.get(reg.pk, 0),
            })
        return Response({'count': len(items), 'results': items})

    def post(self, request):
        form = UbicacionFotograficaForm(request.data, request.FILES)
        if not form.is_valid():
            return Response({'errors': form.errors}, status=status.HTTP_400_BAD_REQUEST)

        registro = form.save()
        _encolar_analisis(registro)
        return Response(
            {
                'id': registro.pk,
                'codigo_seguimiento': registro.codigo_seguimiento,
                'estado_analisis': registro.estado_analisis,
            },
            status=status.HTTP_201_CREATED,
        )


class ReporteDetalleAPIView(APIView):
    """GET /api/reportes/<pk>/: detalle completo para funcionarios (staff)."""

    permission_classes = [EsFuncionario]

    def get(self, request, pk):
        registro = get_object_or_404(
            UbicacionFotografica.objects.select_related(
                'analisis__departamento_sugerido',
                'analisis__departamento_asignado',
                'comprobante',
            ),
            pk=pk,
        )
        analisis = getattr(registro, 'analisis', None)
        comprobante = getattr(registro, 'comprobante', None)
        semaforo = calcular_semaforo(analisis, CalendarioHabil.desde_bd())
        depto = _departamento_sugerido(analisis)

        return Response({
            'id': registro.pk,
            'folio': registro.folio,
            'codigo_seguimiento': registro.codigo_seguimiento,
            'estado_analisis': registro.estado_analisis,
            'latitud': float(registro.latitud),
            'longitud': float(registro.longitud),
            'direccion': registro.direccion,
            'descripcion': registro.descripcion,
            'fecha': registro.fecha.isoformat(),
            'analisis': {
                'estado': analisis.estado,
                'prioridad': analisis.prioridad,
                'departamento': depto.nombre if depto else None,
                'sector_afectado': analisis.sector_afectado,
                'diagnostico_ia': analisis.diagnostico_ia,
                'fecha_recepcion': analisis.fecha_recepcion.isoformat() if analisis.fecha_recepcion else None,
                'fecha_cierre': analisis.fecha_cierre.isoformat() if analisis.fecha_cierre else None,
            } if analisis else None,
            'semaforo': semaforo,
            'comprobante_hash': comprobante.codigo_qr_hash if comprobante else None,
            'historial': [
                {
                    'accion': ev.accion,
                    'detalle': ev.detalle,
                    'fecha': ev.fecha.isoformat(),
                    'usuario': ev.usuario.get_username() if ev.usuario else 'Sistema',
                }
                for ev in registro.historial.select_related('usuario')
            ],
        })


class SeguimientoPublicoAPIView(APIView):
    """GET /api/seguimiento/<codigo>/: consulta ciudadana pública sin datos personales."""

    permission_classes = [AllowAny]

    def get(self, request, codigo):
        registro = get_object_or_404(
            UbicacionFotografica.objects.select_related(
                'analisis__departamento_sugerido',
                'analisis__departamento_asignado',
                'reporte_padre__analisis__departamento_sugerido',
                'reporte_padre__analisis__departamento_asignado',
                'comprobante',
            ),
            codigo_seguimiento=normalizar_codigo(codigo),
        )
        origen = _origen(registro)
        analisis = getattr(origen, 'analisis', None)
        reporte_fallido = (
            None
            if registro.reporte_padre_id
            else ReporteFallido.objects.filter(foto=registro.imagen).first()
        )
        estado = _estado_publico(registro, analisis, reporte_fallido)
        depto = _departamento_sugerido(analisis)
        comprobante = getattr(registro, 'comprobante', None)

        foto_cierre_url = None
        if analisis and analisis.estado == 'TERMINADO' and analisis.foto_cierre:
            foto_cierre_url = request.build_absolute_uri(analisis.foto_cierre.url)

        return Response({
            'codigo_seguimiento': registro.codigo_seguimiento,
            'fecha': registro.fecha.isoformat(),
            'agrupado': bool(registro.reporte_padre_id),
            'estado': estado,
            'area_responsable': depto.nombre if depto else None,
            'foto_cierre_url': foto_cierre_url,
            'comprobante_hash': comprobante.codigo_qr_hash if comprobante else None,
        })


def _serializar_departamento(departamento):
    """Representación JSON uniforme para listados, detalle y altas/ediciones."""
    return {
        'id': departamento.pk,
        'nombre': departamento.nombre,
        'descripcion': departamento.descripcion,
        'email_notificaciones': departamento.email_notificaciones,
        'activo': departamento.activo,
    }


def _validar_email_opcional(valor):
    """Normaliza y valida un correo opcional; retorna (email, mensaje_error)."""
    email = str(valor or '').strip()
    if email:
        try:
            validate_email(email)
        except DjangoValidationError:
            return '', 'El correo de notificaciones no tiene un formato válido.'
    return email, None


class DepartamentoAPIView(APIView):
    """
    GET  /api/departamentos/: listado para funcionarios (staff).
    POST /api/departamentos/: creación exclusiva para rol 'admin' (ERS-RNF-03).
    """

    def get_permissions(self):
        if self.request.method == 'POST':
            return [EsAdministrador()]
        return [EsFuncionario()]

    def get(self, request):
        departamentos = Departamento.objects.filter(activo=True).order_by('id')
        return Response([_serializar_departamento(d) for d in departamentos])

    def post(self, request):
        nombre = str(request.data.get('nombre') or '').strip()
        if not nombre:
            return Response(
                {'error': 'El nombre del departamento es obligatorio.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if Departamento.objects.filter(nombre__iexact=nombre).exists():
            return Response(
                {'error': 'Ya existe un departamento con ese nombre.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        email, error_email = _validar_email_opcional(request.data.get('email_notificaciones'))
        if error_email:
            return Response({'error': error_email}, status=status.HTTP_400_BAD_REQUEST)

        departamento = Departamento.objects.create(
            nombre=nombre,
            descripcion=str(request.data.get('descripcion') or '').strip(),
            email_notificaciones=email,
            activo=bool(request.data.get('activo', True)),
        )
        return Response(_serializar_departamento(departamento), status=status.HTTP_201_CREATED)


class DepartamentoDetalleAPIView(APIView):
    """
    GET           /api/departamentos/<pk>/: detalle para funcionarios (staff).
    PATCH/PUT/DEL /api/departamentos/<pk>/: edición o eliminación exclusiva para 'admin'.
    """

    def get_permissions(self):
        if self.request.method == 'GET':
            return [EsFuncionario()]
        return [EsAdministrador()]

    def get(self, request, pk):
        departamento = get_object_or_404(Departamento, pk=pk)
        return Response(_serializar_departamento(departamento))

    def patch(self, request, pk):
        return self._actualizar(request, pk)

    def put(self, request, pk):
        return self._actualizar(request, pk)

    def _actualizar(self, request, pk):
        departamento = get_object_or_404(Departamento, pk=pk)
        campos = []

        if 'nombre' in request.data:
            nombre = str(request.data.get('nombre') or '').strip()
            if not nombre:
                return Response(
                    {'error': 'El nombre del departamento es obligatorio.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if Departamento.objects.filter(nombre__iexact=nombre).exclude(pk=departamento.pk).exists():
                return Response(
                    {'error': 'Ya existe otro departamento con ese nombre.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            departamento.nombre = nombre
            campos.append('nombre')

        if 'descripcion' in request.data:
            departamento.descripcion = str(request.data.get('descripcion') or '').strip()
            campos.append('descripcion')

        if 'email_notificaciones' in request.data:
            email, error_email = _validar_email_opcional(request.data.get('email_notificaciones'))
            if error_email:
                return Response({'error': error_email}, status=status.HTTP_400_BAD_REQUEST)
            departamento.email_notificaciones = email
            campos.append('email_notificaciones')

        if 'activo' in request.data:
            valor_activo = request.data.get('activo')
            if isinstance(valor_activo, str):
                departamento.activo = valor_activo.strip().lower() in ('1', 'true', 'si', 'sí')
            else:
                departamento.activo = bool(valor_activo)
            campos.append('activo')

        if campos:
            departamento.save(update_fields=campos)
        return Response(_serializar_departamento(departamento))

    def delete(self, request, pk):
        departamento = get_object_or_404(Departamento, pk=pk)
        departamento.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class KPIsAPIView(APIView):
    """GET /api/kpis/: indicadores TDR, ICPL, P_IA y T_clasificación para staff."""

    permission_classes = [EsFuncionario]

    def get(self, request):
        return Response(calcular_kpis())
