from django.db import migrations, models
import django.db.models.deletion


def copiar_departamento_desde_tipo_reporte(apps, schema_editor):
    """Copia el departamento de TipoReporte hacia AnalisisMunicipal antes de borrar TipoReporte."""
    AnalisisMunicipal = apps.get_model('reportes', 'AnalisisMunicipal')
    for analisis in AnalisisMunicipal.objects.select_related('tipo_reporte').filter(
        tipo_reporte__isnull=False
    ):
        analisis.departamento_sugerido_id = analisis.tipo_reporte.departamento_id
        analisis.save(update_fields=['departamento_sugerido'])


class Migration(migrations.Migration):

    dependencies = [
        ('reportes', '0021_clasificacion_manual_y_kpi_pia'),
    ]

    operations = [
        migrations.AddField(
            model_name='analisismunicipal',
            name='departamento_sugerido',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='analisis_sugeridos',
                to='reportes.departamento',
            ),
        ),
        migrations.RunPython(
            copiar_departamento_desde_tipo_reporte,
            reverse_code=migrations.RunPython.noop,
        ),
        migrations.RemoveField(
            model_name='analisismunicipal',
            name='tipo_reporte',
        ),
        migrations.DeleteModel(
            name='TipoReporte',
        ),
    ]
