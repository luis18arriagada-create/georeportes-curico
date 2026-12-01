"""
Plazos legales en días hábiles y semáforo de alertas (ERS-RF-08, ERS-RN-01).

Según el art. 25 de la Ley 19.880, los plazos de días son de días hábiles
(se excluyen sábados, domingos y festivos) y se cuentan desde el día
siguiente a la recepción. Por eso un reporte recibido hoy lleva 0 días.

Semáforo (umbrales configurables en settings.py):
    Verde    -> hasta 4 días hábiles
    Amarillo -> 5 a 8 días hábiles
    Rojo     -> 9 o más días hábiles
"""

from datetime import timedelta

from django.conf import settings
from django.utils import timezone


class CalendarioHabil:
    """Sabe qué días son hábiles, según el fin de semana y los feriados."""

    def __init__(self, festivos=()):
        self.festivos = set(festivos)

    @classmethod
    def desde_bd(cls):
        """Carga los feriados guardados en la base de datos."""
        from .models import Feriado  # import local: evita ciclos al cargar la app
        return cls(Feriado.objects.values_list('fecha', flat=True))

    def tiene_anio(self, anio):
        """True si hay al menos un feriado cargado para ese año."""
        return any(f.year == anio for f in self.festivos)

    def es_habil(self, dia):
        return dia.weekday() < 5 and dia not in self.festivos

    def dias_habiles_transcurridos(self, inicio, fin):
        """
        Cuenta los días hábiles que pasaron DESPUÉS de 'inicio', hasta 'fin'
        inclusive. Recibe fechas (date), no horas.
        """
        total = 0
        dia = inicio + timedelta(days=1)
        while dia <= fin:
            if self.es_habil(dia):
                total += 1
            dia += timedelta(days=1)
        return total


def calcular_semaforo(analisis, calendario, hoy=None):
    """
    Devuelve el semáforo de plazo de un AnalisisMunicipal, o None si el
    reporte aún no fue aceptado formalmente (el plazo no ha comenzado).

    Resultado: {'dias', 'color', 'clase' (color Bootstrap), 'cerrado'}.
    Si el reporte ya está cerrado, se cuenta hasta la fecha de cierre.
    """
    if analisis is None or analisis.fecha_recepcion is None:
        return None

    inicio = timezone.localtime(analisis.fecha_recepcion).date()
    cerrado = analisis.estado == 'TERMINADO' and analisis.fecha_cierre is not None
    if cerrado:
        fin = timezone.localtime(analisis.fecha_cierre).date()
    else:
        fin = hoy or timezone.localdate()

    dias = calendario.dias_habiles_transcurridos(inicio, fin)

    amarillo_desde = getattr(settings, 'SEMAFORO_AMARILLO_DESDE', 5)
    rojo_desde = getattr(settings, 'SEMAFORO_ROJO_DESDE', 9)
    if dias >= rojo_desde:
        color, clase = 'Rojo', 'danger'
    elif dias >= amarillo_desde:
        color, clase = 'Amarillo', 'warning'
    else:
        color, clase = 'Verde', 'success'

    return {'dias': dias, 'color': color, 'clase': clase, 'cerrado': cerrado}
