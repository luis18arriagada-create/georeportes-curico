"""
Configuración del panel administrativo de Django (`/admin/`).

Restringe el acceso únicamente a usuarios con rol `admin`, integra los perfiles
RBAC dentro de Usuarios y protege la inmutabilidad del folio y del historial.
"""

from django import forms
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from .models import (
    ComprobantePDF,
    Departamento,
    EventoHistorial,
    Feriado,
    PerfilUsuario,
    UbicacionFotografica,
)
from .permisos import es_administrador

UserModel = get_user_model()

# Solo el rol 'admin' puede ingresar al panel de Django Admin (ERS-RNF-03).
admin.site.has_permission = lambda request: bool(
    request.user.is_active and es_administrador(request.user)
)


class PerfilUsuarioAdminForm(forms.ModelForm):
    """Permite editar los datos de la cuenta de usuario directamente desde su perfil."""

    username = forms.CharField(max_length=150, label='Nombre de usuario')
    first_name = forms.CharField(max_length=150, required=False, label='Nombre')
    last_name = forms.CharField(max_length=150, required=False, label='Apellidos')
    email = forms.EmailField(required=False, label='Correo electrónico')
    is_active = forms.BooleanField(required=False, label='Cuenta activa')
    nueva_contrasena = forms.CharField(
        required=False,
        label='Nueva contraseña',
        widget=forms.PasswordInput(render_value=False),
        help_text='Déjalo vacío para mantener la contraseña actual.',
    )

    class Meta:
        model = PerfilUsuario
        fields = ('rol', 'rut', 'telefono')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        usuario = getattr(self.instance, 'usuario', None)
        if usuario is not None:
            self.fields['username'].initial = usuario.username
            self.fields['first_name'].initial = usuario.first_name
            self.fields['last_name'].initial = usuario.last_name
            self.fields['email'].initial = usuario.email
            self.fields['is_active'].initial = usuario.is_active

    def clean_username(self):
        username = self.cleaned_data['username'].strip()
        qs = UserModel.objects.filter(username=username)
        if self.instance and self.instance.usuario_id:
            qs = qs.exclude(pk=self.instance.usuario_id)
        if qs.exists():
            raise forms.ValidationError('Ya existe otro usuario con ese nombre de usuario.')
        return username

    def save(self, commit=True):
        perfil = super().save(commit=False)
        usuario = perfil.usuario
        usuario.username = self.cleaned_data['username']
        usuario.first_name = self.cleaned_data['first_name']
        usuario.last_name = self.cleaned_data['last_name']
        usuario.email = self.cleaned_data['email']
        usuario.is_active = self.cleaned_data['is_active']
        nueva_clave = self.cleaned_data.get('nueva_contrasena')
        if nueva_clave:
            usuario.set_password(nueva_clave)
        if commit:
            usuario.save()
            perfil.save()
        return perfil


class PerfilUsuarioInline(admin.StackedInline):
    """Permite editar el rol RBAC y datos del perfil desde la ficha de Usuario."""

    model = PerfilUsuario
    can_delete = False
    extra = 0
    max_num = 1
    verbose_name = 'Perfil y rol RBAC'
    verbose_name_plural = 'Perfil y rol RBAC'


class UsuarioConPerfilAdmin(BaseUserAdmin):
    """Extiende el admin de Usuarios mostrando su rol RBAC."""

    list_display = ('username', 'email', 'first_name', 'last_name', 'rol_rbac', 'is_active')

    def get_inlines(self, request, obj=None):
        if obj is None:
            return ()
        return (PerfilUsuarioInline,)

    @admin.display(description='Rol RBAC')
    def rol_rbac(self, obj):
        perfil = getattr(obj, 'perfil', None)
        return perfil.get_rol_display() if perfil else '—'


try:
    admin.site.unregister(UserModel)
except admin.sites.NotRegistered:
    pass
admin.site.register(UserModel, UsuarioConPerfilAdmin)


@admin.register(UbicacionFotografica)
class UbicacionFotograficaAdmin(admin.ModelAdmin):
    """Administración de reportes ciudadanos ingresados (RN-03: folios inmutables)."""

    list_display = ('id', 'folio', 'codigo_seguimiento', 'direccion', 'fecha', 'estado_analisis')
    list_filter = ('fecha', 'estado_analisis')
    search_fields = ('folio', 'codigo_seguimiento', 'direccion', 'descripcion')
    readonly_fields = ('folio', 'codigo_seguimiento', 'fecha')

    def has_delete_permission(self, request, obj=None):
        # Los reportes con folio no se eliminan (ERS-RN-03).
        return False


@admin.register(Departamento)
class DepartamentoAdmin(admin.ModelAdmin):
    """Administración del catálogo de direcciones municipales de Curicó."""

    list_display = ('id', 'nombre', 'email_notificaciones', 'activo')
    list_display_links = ('id', 'nombre')
    list_editable = ('email_notificaciones', 'activo')
    search_fields = ('nombre', 'descripcion', 'email_notificaciones')
    list_filter = ('activo',)
    ordering = ('id',)
    readonly_fields = ('id',)
    fields = ('id', 'nombre', 'descripcion', 'email_notificaciones', 'activo')


@admin.register(Feriado)
class FeriadoAdmin(admin.ModelAdmin):
    """Feriados de Chile: se descuentan al contar días hábiles (ERS-RF-08)."""

    list_display = ('fecha', 'nombre')
    search_fields = ('nombre',)
    date_hierarchy = 'fecha'


@admin.register(EventoHistorial)
class EventoHistorialAdmin(admin.ModelAdmin):
    """Historial de auditoría: solo lectura (no se agrega, edita ni borra a mano)."""

    list_display = ('fecha', 'registro', 'accion', 'usuario', 'detalle')
    list_filter = ('accion',)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PerfilUsuario)
class PerfilUsuarioAdmin(admin.ModelAdmin):
    """Edición unificada de cuentas de usuario y sus roles RBAC."""

    form = PerfilUsuarioAdminForm
    list_display = ('usuario', 'nombre_completo', 'correo', 'rol', 'rut', 'telefono', 'activo')
    list_filter = ('rol', 'usuario__is_active')
    search_fields = ('usuario__username', 'usuario__first_name', 'usuario__last_name', 'usuario__email', 'rut')
    readonly_fields = ('usuario',)
    fieldsets = (
        (
            'Datos de la cuenta',
            {
                'fields': (
                    'usuario',
                    'username',
                    'first_name',
                    'last_name',
                    'email',
                    'is_active',
                    'nueva_contrasena',
                ),
            },
        ),
        (
            'Rol y perfil RBAC',
            {
                'fields': ('rol', 'rut', 'telefono'),
            },
        ),
    )

    def has_add_permission(self, request):
        # Los perfiles se crean automáticamente al crear cada usuario.
        return False

    @admin.display(description='Nombre')
    def nombre_completo(self, obj):
        return obj.usuario.get_full_name() or '—'

    @admin.display(description='Correo')
    def correo(self, obj):
        return obj.usuario.email or '—'

    @admin.display(boolean=True, description='Activo')
    def activo(self, obj):
        return obj.usuario.is_active


@admin.register(ComprobantePDF)
class ComprobantePDFAdmin(admin.ModelAdmin):
    """Comprobantes oficiales emitidos: solo lectura (ERS-RF-06)."""

    list_display = ('registro', 'codigo_qr_hash', 'timestamp_emision')
    search_fields = ('registro__folio', 'registro__codigo_seguimiento', 'codigo_qr_hash')
    readonly_fields = ('registro', 'codigo_qr_hash', 'archivo_pdf', 'timestamp_emision')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
