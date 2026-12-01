import secrets

from django.db import migrations, models

# Mismo alfabeto que reportes/utils.py (se copia aquí para que la migración
# siga funcionando aunque ese archivo cambie en el futuro).
ALFABETO = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'


def _codigo_nuevo():
    cuerpo = ''.join(secrets.choice(ALFABETO) for _ in range(8))
    return f'{cuerpo[:4]}-{cuerpo[4:]}'


def asignar_folio_y_codigo(apps, schema_editor):
    """Da folio y código de seguimiento a los reportes ya existentes."""
    Ubicacion = apps.get_model('reportes', 'UbicacionFotografica')
    usados = set()

    for registro in Ubicacion.objects.filter(folio__isnull=True).order_by('pk'):
        codigo = _codigo_nuevo()
        while codigo in usados:
            codigo = _codigo_nuevo()
        usados.add(codigo)

        registro.folio = f'CUR-{registro.fecha.year}-{registro.pk:06d}'
        registro.codigo_seguimiento = codigo
        registro.save(update_fields=['folio', 'codigo_seguimiento'])


class Migration(migrations.Migration):

    dependencies = [
        ('reportes', '0010_analisismunicipal_tipo_reporte_fk'),
    ]

    operations = [
        # Se agregan permitiendo nulos para poder poblar los reportes que
        # ya existen; el modelo se encarga de asignarlos a todos los nuevos.
        migrations.AddField(
            model_name='ubicacionfotografica',
            name='folio',
            field=models.CharField(
                blank=True, editable=False, max_length=20, null=True, unique=True,
                help_text='Folio único correlativo. No se puede modificar.',
            ),
        ),
        migrations.AddField(
            model_name='ubicacionfotografica',
            name='codigo_seguimiento',
            field=models.CharField(
                blank=True, editable=False, max_length=9, null=True, unique=True,
                help_text='Código de seguimiento para el ciudadano (formato XXXX-XXXX).',
            ),
        ),
        migrations.RunPython(asignar_folio_y_codigo, migrations.RunPython.noop),
    ]
