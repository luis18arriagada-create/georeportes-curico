import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """
    Convierte AnalisisMunicipal.tipo_reporte de CharField a ForeignKey.

    Se hace con RemoveField + AddField (en vez de AlterField) porque los
    textos antiguos ("sector (departamento)") no se pueden convertir a IDs
    de forma segura. Los análisis ya existentes quedan con tipo_reporte
    vacío; basta con volver a analizarlos para completarlo.
    """

    dependencies = [
        ('reportes', '0008_departamentos_iniciales'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='analisismunicipal',
            name='tipo_reporte',
        ),
        migrations.AddField(
            model_name='analisismunicipal',
            name='tipo_reporte',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='analisis_municipales',
                to='reportes.tiporeporte',
            ),
        ),
    ]
