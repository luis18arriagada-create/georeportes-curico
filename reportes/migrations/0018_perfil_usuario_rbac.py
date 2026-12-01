from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def inicializar_roles_y_perfiles(apps, schema_editor):
    """Crea los grupos RBAC base y genera PerfilUsuario para usuarios existentes."""
    Group = apps.get_model('auth', 'Group')
    for nombre in ('admin', 'staff', 'ciudadano'):
        Group.objects.get_or_create(name=nombre)

    app_label, model_name = settings.AUTH_USER_MODEL.split('.')
    UserModel = apps.get_model(app_label, model_name)
    PerfilUsuario = apps.get_model('reportes', 'PerfilUsuario')

    for usuario in UserModel.objects.all():
        if usuario.is_superuser:
            rol = 'admin'
        elif usuario.is_staff:
            rol = 'staff'
        else:
            rol = 'ciudadano'
        PerfilUsuario.objects.get_or_create(
            usuario_id=usuario.pk,
            defaults={'rol': rol},
        )


class Migration(migrations.Migration):

    dependencies = [
        ('reportes', '0017_comprobantepdf'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='PerfilUsuario',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('rol', models.CharField(choices=[('ciudadano', 'Ciudadano'), ('staff', 'Funcionario (staff)'), ('admin', 'Administrador')], default='ciudadano', max_length=20)),
                ('rut', models.CharField(blank=True, default='', max_length=15)),
                ('telefono', models.CharField(blank=True, default='', max_length=20)),
                ('usuario', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='perfil', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'verbose_name': 'Perfil de usuario',
                'verbose_name_plural': 'Perfiles de usuario',
            },
        ),
        migrations.RunPython(inicializar_roles_y_perfiles, migrations.RunPython.noop),
    ]
