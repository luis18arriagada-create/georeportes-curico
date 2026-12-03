"""Comando de gestión para poblar las 4 direcciones municipales oficiales de Curicó."""

from django.core.management.base import BaseCommand
from django.db import connection

from reportes.models import Departamento

# Catálogo fijo de las 4 direcciones municipales con sus IDs canónicos (1..4).
# Los nombres coinciden con el prompt dinámico en reportes/services.py.
DEPARTAMENTOS = [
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


def _sincronizar_secuencia():
    """Sincroniza la secuencia de autoincremento de `reportes_departamento`."""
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


class Command(BaseCommand):
    """Crea, regulariza y completa las 4 direcciones municipales definidas en el catálogo."""

    help = (
        'Crea las 4 direcciones municipales base con sus IDs correlativos si faltan, '
        'renombra Inspección Municipal si aún existe y completa descripciones vacías '
        'sin pisar correos ni descripciones ya editadas.'
    )

    def handle(self, *args, **options):
        creados = completados = 0
        # Renombrar en sitio si aún existe la denominación anterior y no la nueva.
        if (
            Departamento.objects.filter(nombre='Inspección Municipal').exists()
            and not Departamento.objects.filter(nombre='Dirección de Seguridad Pública').exists()
        ):
            antiguo = Departamento.objects.get(nombre='Inspección Municipal')
            antiguo.nombre = 'Dirección de Seguridad Pública'
            antiguo.save(update_fields=['nombre'])

        for target_id, nombre, descripcion in DEPARTAMENTOS:
            departamento = Departamento.objects.filter(nombre=nombre).first()
            if departamento is None:
                if not Departamento.objects.filter(pk=target_id).exists():
                    Departamento.objects.create(
                        id=target_id,
                        nombre=nombre,
                        descripcion=descripcion,
                        activo=True,
                    )
                else:
                    Departamento.objects.create(
                        nombre=nombre,
                        descripcion=descripcion,
                        activo=True,
                    )
                creados += 1
            elif not departamento.descripcion:
                departamento.descripcion = descripcion
                departamento.save(update_fields=['descripcion'])
                completados += 1

        _sincronizar_secuencia()
        self.stdout.write(self.style.SUCCESS(
            f'Listo. {creados} departamento(s) creado(s), {completados} descripción(es) completada(s).'
        ))
