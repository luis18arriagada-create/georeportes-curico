from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('reportes', '0022_eliminar_tiporeporte_y_departamento_directo'),
    ]

    operations = [
        migrations.AlterField(
            model_name='eventohistorial',
            name='accion',
            field=models.CharField(
                choices=[
                    ('ANALISIS_IA', 'Análisis por IA'),
                    ('CLASIFICACION_MANUAL', 'Clasificación manual'),
                    ('VALIDACION_IA', 'Validación clasificación IA'),
                    ('RECEPCION', 'Recepción formal'),
                    ('ASIGNACION', 'Asignación'),
                    ('CIERRE', 'Cierre con evidencia'),
                    ('ADHESION', 'Adhesión de reporte'),
                    ('DESVINCULACION', 'Desvinculación de adhesión'),
                ],
                max_length=20,
            ),
        ),
    ]
