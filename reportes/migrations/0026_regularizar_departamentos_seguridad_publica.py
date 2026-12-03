"""
Regulariza las 4 direcciones municipales oficiales con IDs correlativos (1..4),
renombrando `Inspección Municipal` a `Dirección de Seguridad Pública` y
sincronizando la secuencia autoincremental de PostgreSQL / SQLite.
"""

from django.db import migrations

CATALOGO_CANONICO = [
    (
        1,
        'Dirección de Obras Municipales (DOM)',
        'Baches, aceras, pavimentos, grietas, luminarias y alumbrado público, '
        'obras comunitarias, alcantarillado y daños en infraestructura urbana.',
    ),
    (
        2,
        'Aseo y Ornato',
        'Microbasurales, recolección de residuos, maleza, árboles caídos y '
        'mantención de plazas y áreas verdes.',
    ),
    (
        3,
        'Tránsito',
        'Semáforos defectuosos, señalética vial (discos pare, ceda el paso), '
        'demarcaciones y ordenamiento del espacio vial.',
    ),
    (
        4,
        'Dirección de Seguridad Pública',
        'Encargada de la prevención social y situacional, la coordinación del plan '
        'comunal de seguridad y su central operativa, además de la fiscalización '
        'preventiva en terreno, el orden en el espacio público y la gestión de '
        'riesgos comunitarios.',
    ),
]


def _sincronizar_secuencia_departamento(connection):
    """Ajusta la secuencia de autoincremento de `reportes_departamento` al MAX(id)."""
    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT setval(pg_get_serial_sequence('reportes_departamento', 'id'), "
                "COALESCE((SELECT MAX(id) FROM reportes_departamento), 1), true)"
            )
    elif connection.vendor == 'sqlite':
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='sqlite_sequence'"
            )
            if cursor.fetchone():
                cursor.execute('SELECT COALESCE(MAX(id), 1) FROM reportes_departamento')
                max_id = cursor.fetchone()[0]
                cursor.execute(
                    "UPDATE sqlite_sequence SET seq = %s WHERE name = 'reportes_departamento'",
                    [max_id],
                )
                if cursor.rowcount == 0:
                    cursor.execute(
                        "INSERT INTO sqlite_sequence (name, seq) VALUES ('reportes_departamento', %s)",
                        [max_id],
                    )


def _reasignar_analisis(AnalisisMunicipal, origen_id, destino_id):
    """Transfiere referencias de AnalisisMunicipal desde `origen_id` hacia `destino_id`."""
    AnalisisMunicipal.objects.filter(departamento_sugerido_id=origen_id).update(
        departamento_sugerido_id=destino_id
    )
    AnalisisMunicipal.objects.filter(departamento_asignado_id=origen_id).update(
        departamento_asignado_id=destino_id
    )


def regularizar_departamentos_seguridad_publica(apps, schema_editor):
    """
    Reorganiza el catálogo base en los IDs 1..4 sin perder correos, estado ni
    análisis existentes, reubica departamentos adicionales a ID >= 5 y sincroniza
    la secuencia autoincremental.
    """
    Departamento = apps.get_model('reportes', 'Departamento')
    AnalisisMunicipal = apps.get_model('reportes', 'AnalisisMunicipal')

    # Fusionar si coexistieran 'Inspección Municipal' y 'Dirección de Seguridad Pública'.
    depto_seg = Departamento.objects.filter(nombre='Dirección de Seguridad Pública').first()
    depto_insp = Departamento.objects.filter(nombre='Inspección Municipal').first()
    if depto_seg and depto_insp:
        if not depto_seg.email_notificaciones and depto_insp.email_notificaciones:
            depto_seg.email_notificaciones = depto_insp.email_notificaciones
            depto_seg.save(update_fields=['email_notificaciones'])
        _reasignar_analisis(AnalisisMunicipal, depto_insp.pk, depto_seg.pk)
        depto_insp.delete()

    # Identificar las filas actuales de los 4 canónicos y los extras existentes.
    canonico_actual = {}
    ids_canonicos_encontrados = set()
    for target_id, nombre, _ in CATALOGO_CANONICO:
        if target_id == 4:
            fila = (
                Departamento.objects.filter(nombre='Dirección de Seguridad Pública').first()
                or Departamento.objects.filter(nombre='Inspección Municipal').first()
            )
        else:
            fila = Departamento.objects.filter(nombre=nombre).first()
        if fila is not None:
            canonico_actual[target_id] = fila
            ids_canonicos_encontrados.add(fila.pk)

    extras = list(
        Departamento.objects.exclude(pk__in=ids_canonicos_encontrados).order_by('id')
    )

    ids_base = {1, 2, 3, 4}
    canonicos_en_sitio = {
        target_id
        for target_id, fila in canonico_actual.items()
        if fila.pk == target_id
    }

    # Determinar qué filas ocupan IDs equivocados o estorban en 1..4 y evacuarlas a IDs temporales.
    existentes = list(Departamento.objects.order_by('id'))
    max_id = existentes[-1].pk if existentes else 0
    next_tmp_id = max_id + 100

    evacuados_canonicos = {}  # target_id -> (tmp_id, email)
    evacuados_extras = []     # [(tmp_id, nombre, descripcion, activo, email)]

    for target_id, fila in list(canonico_actual.items()):
        if fila.pk != target_id:
            tmp_id = next_tmp_id
            next_tmp_id += 1
            Departamento.objects.create(
                id=tmp_id,
                nombre=f'__tmp_depto_{fila.pk}__',
                descripcion=fila.descripcion or '',
                activo=fila.activo,
                email_notificaciones=fila.email_notificaciones or '',
            )
            _reasignar_analisis(AnalisisMunicipal, fila.pk, tmp_id)
            evacuados_canonicos[target_id] = (tmp_id, fila.email_notificaciones or '')
            fila.delete()

    for extra in extras:
        if extra.pk in ids_base:
            tmp_id = next_tmp_id
            next_tmp_id += 1
            Departamento.objects.create(
                id=tmp_id,
                nombre=f'__tmp_depto_{extra.pk}__',
                descripcion=extra.descripcion or '',
                activo=extra.activo,
                email_notificaciones=extra.email_notificaciones or '',
            )
            _reasignar_analisis(AnalisisMunicipal, extra.pk, tmp_id)
            evacuados_extras.append((
                tmp_id,
                extra.nombre,
                extra.descripcion or '',
                extra.activo,
                extra.email_notificaciones or '',
            ))
            extra.delete()

    # Colocar los 4 departamentos canónicos exactamente en IDs 1..4.
    for target_id, nombre, descripcion in CATALOGO_CANONICO:
        if target_id in canonicos_en_sitio:
            depto = Departamento.objects.get(pk=target_id)
            campos = []
            if depto.nombre != nombre:
                depto.nombre = nombre
                campos.append('nombre')
            if target_id == 4 or not depto.descripcion:
                if depto.descripcion != descripcion:
                    depto.descripcion = descripcion
                    campos.append('descripcion')
            if not depto.activo:
                depto.activo = True
                campos.append('activo')
            if campos:
                depto.save(update_fields=campos)
        elif target_id in evacuados_canonicos:
            tmp_id, email = evacuados_canonicos[target_id]
            Departamento.objects.create(
                id=target_id,
                nombre=nombre,
                descripcion=descripcion,
                activo=True,
                email_notificaciones=email,
            )
            _reasignar_analisis(AnalisisMunicipal, tmp_id, target_id)
            Departamento.objects.filter(pk=tmp_id).delete()
        else:
            Departamento.objects.create(
                id=target_id,
                nombre=nombre,
                descripcion=descripcion,
                activo=True,
            )

    # Reubicar cualquier departamento extra que estaba en 1..4 a los primeros IDs >= 5 libres.
    ids_ocupados = set(Departamento.objects.values_list('id', flat=True))
    candidato = 5
    for tmp_id, nombre, descripcion, activo, email in evacuados_extras:
        while candidato in ids_ocupados:
            candidato += 1
        Departamento.objects.create(
            id=candidato,
            nombre=nombre,
            descripcion=descripcion,
            activo=activo,
            email_notificaciones=email,
        )
        _reasignar_analisis(AnalisisMunicipal, tmp_id, candidato)
        Departamento.objects.filter(pk=tmp_id).delete()
        ids_ocupados.add(candidato)
        candidato += 1

    _sincronizar_secuencia_departamento(schema_editor.connection)


class Migration(migrations.Migration):

    dependencies = [
        ('reportes', '0025_ubicacion_error_ia'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='departamento',
            options={
                'ordering': ['id'],
                'verbose_name': 'Departamento',
                'verbose_name_plural': 'Departamentos',
            },
        ),
        migrations.RunPython(
            regularizar_departamentos_seguridad_publica,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
