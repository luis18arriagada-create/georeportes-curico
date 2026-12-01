from django.db import migrations

DEPARTAMENTOS_INFORME = {
    'Dirección de Obras Municipales (DOM)': (
        'Baches, aceras, pavimentos, grietas, luminarias y alumbrado público, '
        'obras comunitarias, alcantarillado y daños en infraestructura urbana.'
    ),
    'Aseo y Ornato': (
        'Microbasurales, recolección de residuos, maleza, árboles caídos y '
        'mantención de plazas y áreas verdes.'
    ),
    'Tránsito': (
        'Semáforos defectuosos, señalética vial (discos pare, ceda el paso), '
        'demarcaciones y ordenamiento del espacio vial.'
    ),
    'Inspección Municipal': (
        'Fiscalización preventiva en terreno, control de espacios públicos, '
        'focos de insalubridad, control animal en vía pública y elementos de '
        'riesgo comunitario.'
    ),
}

MAPEO_A_INFORME = {
    'Obras Públicas / Vialidad': 'Dirección de Obras Municipales (DOM)',
    'Alumbrado Público': 'Dirección de Obras Municipales (DOM)',
    'Aguas y Alcantarillado': 'Dirección de Obras Municipales (DOM)',
    'Aseo y Ornato': 'Aseo y Ornato',
    'Medio Ambiente y Control Animal': 'Inspección Municipal',
    'Salud Pública e Higiene': 'Inspección Municipal',
    'Seguridad Ciudadana': 'Inspección Municipal',
    'Sin Clasificar': 'Inspección Municipal',
}


def migrar_departamentos_al_informe(apps, schema_editor):
    """Adapta el catálogo y los análisis al estándar de 4 direcciones del informe."""
    Departamento = apps.get_model('reportes', 'Departamento')
    AnalisisMunicipal = apps.get_model('reportes', 'AnalisisMunicipal')

    # Conservar ID y correo si ya existía el área equivalente de Obras Públicas.
    if (
        Departamento.objects.filter(nombre='Obras Públicas / Vialidad').exists()
        and not Departamento.objects.filter(
            nombre='Dirección de Obras Municipales (DOM)'
        ).exists()
    ):
        depto_vialidad = Departamento.objects.get(nombre='Obras Públicas / Vialidad')
        depto_vialidad.nombre = 'Dirección de Obras Municipales (DOM)'
        depto_vialidad.descripcion = DEPARTAMENTOS_INFORME[
            'Dirección de Obras Municipales (DOM)'
        ]
        depto_vialidad.activo = True
        depto_vialidad.save(update_fields=['nombre', 'descripcion', 'activo'])

    destinos = {}
    for nombre, descripcion in DEPARTAMENTOS_INFORME.items():
        depto, creado = Departamento.objects.get_or_create(
            nombre=nombre,
            defaults={'descripcion': descripcion, 'activo': True},
        )
        if not creado:
            depto.descripcion = descripcion
            depto.activo = True
            depto.save(update_fields=['descripcion', 'activo'])
        destinos[nombre] = depto

    for nombre_viejo, nombre_nuevo in MAPEO_A_INFORME.items():
        if nombre_viejo == nombre_nuevo:
            continue
        viejo = Departamento.objects.filter(nombre=nombre_viejo).first()
        if viejo is None:
            continue
        destino = destinos[nombre_nuevo]
        AnalisisMunicipal.objects.filter(departamento_sugerido=viejo).update(
            departamento_sugerido=destino
        )
        AnalisisMunicipal.objects.filter(departamento_asignado=viejo).update(
            departamento_asignado=destino
        )
        viejo.delete()


class Migration(migrations.Migration):

    dependencies = [
        ('reportes', '0023_evento_desvinculacion'),
    ]

    operations = [
        migrations.RunPython(
            migrar_departamentos_al_informe,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
