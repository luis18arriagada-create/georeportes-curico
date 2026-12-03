"""Actualiza la descripción oficial de `Dirección de Seguridad Pública`."""

from django.db import migrations

DESCRIPCION_SEGURIDAD_PUBLICA = (
    'Encargada de la prevención social y situacional, la coordinación del plan '
    'comunal de seguridad y su central operativa, además de la fiscalización '
    'preventiva en terreno, el orden en el espacio público y la gestión de '
    'riesgos comunitarios.'
)


def actualizar_descripcion_seguridad_publica(apps, schema_editor):
    """Aplica la descripción oficial en instancias donde ya se corrió la migración 0026."""
    Departamento = apps.get_model('reportes', 'Departamento')
    Departamento.objects.filter(nombre='Dirección de Seguridad Pública').update(
        descripcion=DESCRIPCION_SEGURIDAD_PUBLICA
    )


class Migration(migrations.Migration):

    dependencies = [
        ('reportes', '0026_regularizar_departamentos_seguridad_publica'),
    ]

    operations = [
        migrations.RunPython(
            actualizar_descripcion_seguridad_publica,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
