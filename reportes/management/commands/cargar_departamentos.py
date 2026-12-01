"""Comando de gestión para poblar las 4 direcciones municipales oficiales de Curicó."""

from django.core.management.base import BaseCommand

from reportes.models import Departamento

# Catálogo fijo de las 4 direcciones municipales definidas en el informe.
# Los nombres deben coincidir con los que la IA devuelve (ver services.py).
DEPARTAMENTOS = {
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


class Command(BaseCommand):
    """Crea o completa las 4 direcciones municipales definidas en el catálogo."""

    help = (
        'Crea los departamentos del catálogo fijo que falten y completa sus '
        'descripciones vacías. No pisa las descripciones que ya editaste. '
        'Se puede ejecutar varias veces.'
    )

    def handle(self, *args, **options):
        creados = completados = 0
        for nombre, descripcion in DEPARTAMENTOS.items():
            departamento, fue_creado = Departamento.objects.get_or_create(
                nombre=nombre, defaults={'descripcion': descripcion, 'activo': True}
            )
            if fue_creado:
                creados += 1
            elif not departamento.descripcion:
                departamento.descripcion = descripcion
                departamento.save(update_fields=['descripcion'])
                completados += 1
        self.stdout.write(self.style.SUCCESS(
            f'Listo. {creados} departamento(s) creado(s), {completados} descripción(es) completada(s).'
        ))
