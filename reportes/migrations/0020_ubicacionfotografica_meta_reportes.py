from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('reportes', '0019_separar_permisos_admin_staff'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='ubicacionfotografica',
            options={
                'ordering': ['-fecha'],
                'verbose_name': 'Reporte ciudadano',
                'verbose_name_plural': 'Reportes ciudadanos',
            },
        ),
    ]
