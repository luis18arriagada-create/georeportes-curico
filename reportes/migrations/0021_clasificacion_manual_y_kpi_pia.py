from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('reportes', '0020_ubicacionfotografica_meta_reportes'),
    ]

    operations = [
        migrations.AddField(
            model_name='analisismunicipal',
            name='clasificacion_validada',
            field=models.BooleanField(
                blank=True,
                help_text='True si el funcionario validó la clasificación IA; False si la corrigió (KPI P_IA).',
                null=True,
            ),
        ),
        migrations.AddField(
            model_name='analisismunicipal',
            name='origen_clasificacion',
            field=models.CharField(
                choices=[('IA', 'IA (Gemini)'), ('MANUAL', 'Manual')],
                default='IA',
                max_length=10,
            ),
        ),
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
                ],
                max_length=20,
            ),
        ),
    ]
