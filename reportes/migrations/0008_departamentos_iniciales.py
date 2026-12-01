from django.db import migrations

# Catálogo fijo de departamentos municipales, con su descripción. Las
# claves deben coincidir con los nombres que la IA puede devolver en
# 'tipo_reporte' (ver el prompt en reportes/services.py, sección
# "3. CLASIFICACIÓN MUNICIPAL"). Si agregas una categoría nueva al prompt,
# agrégala también aquí.
DEPARTAMENTOS_INICIALES = {
    'Obras Públicas / Vialidad': (
        'Baches, aceras, grietas, señalética vial y otros daños en '
        'calzadas y pavimentos.'
    ),
    'Alumbrado Público': (
        'Postes, luminarias apagadas o dañadas y cables expuestos.'
    ),
    'Aseo y Ornato': (
        'Microbasurales, maleza, árboles caídos y mantención de plazas '
        'y áreas verdes.'
    ),
    'Aguas y Alcantarillado': (
        'Fugas de agua y tapas de alcantarillado faltantes o dañadas.'
    ),
    'Medio Ambiente y Control Animal': (
        'Animales abandonados o heridos, cadáveres en vía pública, '
        'jaurías agresivas, plagas y maltrato animal en espacio público.'
    ),
    'Salud Pública e Higiene': (
        'Focos de insalubridad y derrames contaminantes.'
    ),
    'Seguridad Ciudadana': (
        'Daño a la propiedad pública y elementos que representan un '
        'riesgo inmediato para las personas.'
    ),
    # Respaldo cuando la IA no clasifica o devuelve un nombre que no
    # está en este catálogo.
    'Sin Clasificar': (
        'Reportes que la IA no pudo clasificar o que no corresponden a '
        'ningún área; requieren revisión manual.'
    ),
}


def crear_departamentos_iniciales(apps, schema_editor):
    """Crea (si no existen) los departamentos del catálogo fijo, con su descripción."""
    Departamento = apps.get_model('reportes', 'Departamento')
    for nombre, descripcion in DEPARTAMENTOS_INICIALES.items():
        Departamento.objects.get_or_create(
            nombre=nombre,
            defaults={'descripcion': descripcion, 'activo': True},
        )


def eliminar_departamentos_iniciales(apps, schema_editor):
    """Permite revertir la migración (python manage.py migrate reportes 0007)."""
    Departamento = apps.get_model('reportes', 'Departamento')
    Departamento.objects.filter(nombre__in=DEPARTAMENTOS_INICIALES.keys()).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('reportes', '0007_ubicacionfotografica_estado_analisis'),
    ]

    operations = [
        migrations.RunPython(
            crear_departamentos_iniciales,
            reverse_code=eliminar_departamentos_iniciales,
        ),
    ]
