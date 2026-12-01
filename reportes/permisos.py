"""
Control de Acceso Basado en Roles (RBAC) para GeoReportes (ERS-RNF-03).

Roles soportados:
- 'admin': Administrador del sistema; acceso exclusivo a Django Admin y creación de catálogo.
- 'staff': Funcionario municipal; acceso exclusivo al dashboard operativo y API operativa.
- 'ciudadano': Usuario ciudadano; solo acceso a vistas y endpoints públicos.
"""

from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission

ROLES_FUNCIONARIO = ('staff',)


def obtener_rol_usuario(usuario):
    """Retorna el rol efectivo del usuario ('admin', 'staff', 'ciudadano' o 'anonimo')."""
    if not usuario or not usuario.is_authenticated:
        return 'anonimo'

    perfil = getattr(usuario, 'perfil', None)
    if perfil is not None and perfil.rol in ('admin', 'staff', 'ciudadano'):
        if usuario.is_superuser:
            return 'admin'
        return perfil.rol

    if usuario.is_superuser:
        return 'admin'
    if usuario.is_staff:
        return 'staff'
    return 'ciudadano'


def es_funcionario(usuario):
    """True si el usuario tiene rol 'staff' (acceso al dashboard y API operativa)."""
    return obtener_rol_usuario(usuario) == 'staff'


def es_administrador(usuario):
    """True si el usuario tiene rol 'admin' (acceso a Django Admin)."""
    return obtener_rol_usuario(usuario) == 'admin'


def requiere_roles(*roles_permitidos):
    """
    Decorador RBAC para vistas web Django:
    - Anónimos -> redirección a login (302)
    - Autenticados sin rol permitido -> 403 Forbidden (PermissionDenied)
    """
    def decorador(view_func):
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if obtener_rol_usuario(request.user) not in roles_permitidos:
                raise PermissionDenied(
                    'No tienes permisos suficientes para acceder a esta sección (ERS-RNF-03).'
                )
            return view_func(request, *args, **kwargs)
        return _wrapped
    return decorador


class EsFuncionario(BasePermission):
    """Permiso DRF exclusivo para funcionarios operativos ('staff')."""

    message = 'Acceso restringido a funcionarios operativos (staff).'

    def has_permission(self, request, view):
        return es_funcionario(request.user)


class EsAdministrador(BasePermission):
    """Permiso DRF exclusivo para el rol 'admin'."""

    message = 'Acción restringida al rol administrador.'

    def has_permission(self, request, view):
        return es_administrador(request.user)
