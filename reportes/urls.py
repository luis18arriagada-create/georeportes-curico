"""
Enrutamiento de la aplicación `reportes`.

Incluye las rutas ciudadanas (inicio, envío, seguimiento, comprobante PDF y
verificación QR), el panel operativo `staff`, el login por roles RBAC, el
endpoint `/health/` y la capa API REST bajo `/api/`.
"""

from django.contrib.auth import views as auth_views
from django.urls import path

from . import api, views

urlpatterns = [
    # Inicio público (ciudadanos). Las pantallas internas viven bajo /panel/.
    path('', views.inicio, name='inicio'),
    path('panel/', views.lista_ubicaciones, name='lista_ubicaciones'),
    path('subir/', views.subir_ubicacion, name='subir_ubicacion'),
    path('detalle/<int:pk>/', views.detalle_ubicacion, name='detalle_ubicacion'),
    path('departamentos/', views.tabla_departamentos_y_reportes, name='tabla_departamentos'),
    path('mapa/', views.mapa_calor, name='mapa_calor'),
    # Rutas del ciudadano: confirmación tras subir y consulta de seguimiento.
    path('recibido/<str:codigo>/', views.confirmacion_ubicacion, name='confirmacion_ubicacion'),
    path('seguimiento/', views.seguimiento_reporte, name='seguimiento'),
    path('comprobante/<str:codigo>/', views.comprobante_pdf, name='comprobante_pdf'),
    path('verificar/<str:codigo_hash>/', views.verificar_comprobante, name='verificar_comprobante'),
    # Acceso por roles (ERS-RNF-03). El cierre de sesión es por POST.
    path('login/', views.LoginPorRolView.as_view(), name='login'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('health/', views.healthcheck, name='healthcheck'),
    # Capa API RESTful (DRF + RBAC)
    path('api/auth/me/', api.PerfilActualAPIView.as_view(), name='api_perfil_actual'),
    path('api/reportes/', api.ReporteListaCrearAPIView.as_view(), name='api_reportes'),
    path('api/reportes/<int:pk>/', api.ReporteDetalleAPIView.as_view(), name='api_reporte_detalle'),
    path('api/seguimiento/<str:codigo>/', api.SeguimientoPublicoAPIView.as_view(), name='api_seguimiento'),
    path('api/departamentos/', api.DepartamentoAPIView.as_view(), name='api_departamentos'),
    path('api/departamentos/<int:pk>/', api.DepartamentoDetalleAPIView.as_view(), name='api_departamento_detalle'),
    path('api/kpis/', api.KPIsAPIView.as_view(), name='api_kpis'),
]
