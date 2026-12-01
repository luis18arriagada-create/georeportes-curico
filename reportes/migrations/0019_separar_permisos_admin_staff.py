from django.conf import settings
from django.db import migrations


def sincronizar_permisos_admin_y_staff(apps, schema_editor):
    """
    Separa estrictamente admin (solo Django Admin) de staff (dashboard/app):
    solo rol='admin' conserva is_staff=True e is_superuser=True.
    """
    app_label, model_name = settings.AUTH_USER_MODEL.split('.')
    UserModel = apps.get_model(app_label, model_name)
    PerfilUsuario = apps.get_model('reportes', 'PerfilUsuario')

    for perfil in PerfilUsuario.objects.all():
        es_admin = perfil.rol == 'admin'
        UserModel.objects.filter(pk=perfil.usuario_id).update(
            is_staff=es_admin,
            is_superuser=es_admin,
        )


class Migration(migrations.Migration):

    dependencies = [
        ('reportes', '0018_perfil_usuario_rbac'),
    ]

    operations = [
        migrations.RunPython(
            sincronizar_permisos_admin_y_staff,
            migrations.RunPython.noop,
        ),
    ]
