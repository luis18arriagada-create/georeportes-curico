from importlib import import_module

from django.db import migrations, models


def _recrear_triggers_folio(apps, schema_editor):
    """
    SQLite elimina los triggers de una tabla cuando AlterTable la reconstruye
    al agregar columnas nuevas; los reinstala tras el cambio (ERS-RN-03).
    """
    mig_0016 = import_module(
        'reportes.migrations.0016_folio_inmutable_y_estado_pendiente'
    )
    mig_0016.crear_triggers_folio_inmutable(apps, schema_editor)


class Migration(migrations.Migration):

    dependencies = [
        ('reportes', '0024_departamentos_del_informe'),
    ]

    operations = [
        migrations.AddField(
            model_name='ubicacionfotografica',
            name='codigo_error_ia',
            field=models.CharField(
                blank=True,
                default='',
                help_text='Código del último error temporal de IA (ej. 503, 429) mientras está pendiente.',
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name='ubicacionfotografica',
            name='mensaje_error_ia',
            field=models.CharField(
                blank=True,
                default='',
                help_text='Aviso amigable visible en seguimiento cuando la IA presenta alta demanda.',
                max_length=255,
            ),
        ),
        migrations.RunPython(
            _recrear_triggers_folio,
            reverse_code=_recrear_triggers_folio,
        ),
    ]
