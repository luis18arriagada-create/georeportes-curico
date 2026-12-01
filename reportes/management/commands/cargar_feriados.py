"""Comando de gestión para cargar feriados nacionales de Chile para el cálculo de SLA."""

from datetime import date

from django.core.management.base import BaseCommand

from reportes.models import Feriado

# Feriados NACIONALES de Chile, usados para descontar días inhábiles al
# contar los plazos (ERS-RF-08).
#
# Para agregar un año nuevo: añade sus fechas aquí y vuelve a ejecutar el
# comando (no duplica los existentes), o créalos en el panel de
# administración. Verifica siempre las fechas con el calendario oficial.
#
# 2027 NO está cargado a propósito: las fuentes consultadas se contradicen
# en al menos dos fechas (el 17 de septiembre y el Día de los Pueblos
# Indígenas), así que conviene esperar la confirmación oficial.
FERIADOS = {
    2026: [
        (date(2026, 1, 1), 'Año Nuevo'),
        (date(2026, 4, 3), 'Viernes Santo'),
        (date(2026, 4, 4), 'Sábado Santo'),
        (date(2026, 5, 1), 'Día del Trabajador'),
        (date(2026, 5, 21), 'Día de las Glorias Navales'),
        (date(2026, 6, 21), 'Día Nacional de los Pueblos Indígenas'),
        (date(2026, 6, 29), 'San Pedro y San Pablo'),
        (date(2026, 7, 16), 'Día de la Virgen del Carmen'),
        (date(2026, 8, 15), 'Asunción de la Virgen'),
        (date(2026, 9, 18), 'Primera Junta Nacional de Gobierno'),
        (date(2026, 9, 19), 'Día de las Glorias del Ejército'),
        (date(2026, 10, 12), 'Encuentro de Dos Mundos'),
        (date(2026, 10, 31), 'Día de las Iglesias Evangélicas y Protestantes'),
        (date(2026, 11, 1), 'Día de Todos los Santos'),
        (date(2026, 12, 8), 'Inmaculada Concepción'),
        (date(2026, 12, 25), 'Navidad'),
    ],
}


class Command(BaseCommand):
    """Inserta o actualiza en base de datos los feriados nacionales configurados."""

    help = 'Carga (o actualiza) los feriados nacionales de Chile. Se puede ejecutar varias veces.'

    def handle(self, *args, **options):
        creados = 0
        for anio, lista in FERIADOS.items():
            for fecha, nombre in lista:
                _, fue_creado = Feriado.objects.update_or_create(
                    fecha=fecha, defaults={'nombre': nombre}
                )
                creados += int(fue_creado)
            self.stdout.write(f'{anio}: {len(lista)} feriados.')
        self.stdout.write(self.style.SUCCESS(f'Listo. {creados} feriado(s) nuevo(s) creado(s).'))
