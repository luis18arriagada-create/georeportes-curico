"""
Geofencing comunal (ERS-RN-02): rechaza reportes fuera de la comuna de Curicó.

Evalúa si el punto geográfico (latitud, longitud) cae dentro o en el borde
del polígono territorial configurado en settings.GEOFENCING_POLIGONO mediante
el algoritmo de cruce de rayos (ray casting) + verificación exacta de aristas
y vértices.
"""

from math import asin, cos, radians, sin, sqrt

from django.conf import settings


def coordenadas_validas(latitud, longitud):
    """True si latitud y longitud están dentro de los rangos del planeta."""
    return -90 <= float(latitud) <= 90 and -180 <= float(longitud) <= 180


def _punto_en_segmento(px, py, ax, ay, bx, by, tol=1e-9):
    """True si (px, py) cae sobre el segmento (ax, ay)-(bx, by) dentro de tolerancia."""
    cross = (px - ax) * (by - ay) - (py - ay) * (bx - ax)
    if abs(cross) > tol:
        return False
    return (
        min(ax, bx) - tol <= px <= max(ax, bx) + tol
        and min(ay, by) - tol <= py <= max(ay, by) + tol
    )


def punto_en_poligono(lat, lon, poligono):
    """
    True si (lat, lon) está dentro o exactamente en el borde/vértice de `poligono`.
    """
    if not poligono or len(poligono) < 3:
        return False

    x = float(lon)
    y = float(lat)
    dentro = False
    n = len(poligono)

    for i in range(n):
        lat1, lon1 = float(poligono[i][0]), float(poligono[i][1])
        lat2, lon2 = float(poligono[(i + 1) % n][0]), float(poligono[(i + 1) % n][1])

        if _punto_en_segmento(x, y, lon1, lat1, lon2, lat2):
            return True

        cruza_y = (lat1 > y) != (lat2 > y)
        if cruza_y:
            x_interseccion = lon1 + (y - lat1) * (lon2 - lon1) / (lat2 - lat1)
            if x < x_interseccion:
                dentro = not dentro

    return dentro


def punto_en_curico(latitud, longitud):
    """
    True si el punto está dentro del polígono comunal de Curicó (o de la caja
    de respaldo si no hay polígono configurado).

    Si GEOFENCING_ACTIVO es False, siempre devuelve True.
    """
    if not getattr(settings, 'GEOFENCING_ACTIVO', True):
        return True

    lat, lon = float(latitud), float(longitud)
    poligono = getattr(settings, 'GEOFENCING_POLIGONO', None)
    if poligono:
        return punto_en_poligono(lat, lon, poligono)

    caja = settings.GEOFENCING_BBOX
    return (
        caja['lat_min'] <= lat <= caja['lat_max']
        and caja['lon_min'] <= lon <= caja['lon_max']
    )


def distancia_metros(lat1, lon1, lat2, lon2):
    """Distancia en metros entre dos puntos GPS (fórmula de Haversine)."""
    radio_tierra = 6_371_000
    fi1, fi2 = radians(float(lat1)), radians(float(lat2))
    dfi = fi2 - fi1
    dlambda = radians(float(lon2)) - radians(float(lon1))
    a = sin(dfi / 2) ** 2 + cos(fi1) * cos(fi2) * sin(dlambda / 2) ** 2
    return 2 * radio_tierra * asin(sqrt(a))
