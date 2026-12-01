"""
Utilidades de la app 'reportes': códigos de seguimiento.

No importa modelos (evita imports circulares), así que puede usarse tanto
desde models.py como desde views.py.
"""

import re
import secrets

# Alfabeto sin caracteres que se confunden al leer o dictar: sin I, O, 0 ni 1.
ALFABETO_CODIGO = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'


def generar_codigo_seguimiento():
    """
    Genera un código aleatorio de 8 caracteres con formato XXXX-XXXX
    (ej. 'K7M2-X9QP'). Usa 'secrets' (aleatoriedad criptográfica), por lo
    que no es predecible a partir de otros códigos.
    """
    cuerpo = ''.join(secrets.choice(ALFABETO_CODIGO) for _ in range(8))
    return f'{cuerpo[:4]}-{cuerpo[4:]}'


def normalizar_codigo(texto):
    """
    Deja el código ingresado por el ciudadano en el formato guardado.

    Tolera minúsculas, espacios y guiones de más o de menos:
    'k7m2 x9qp' -> 'K7M2-X9QP'. Si no tiene 8 caracteres, devuelve el
    texto limpio tal cual (no coincidirá con ningún código).
    """
    limpio = re.sub(r'[^A-Za-z0-9]', '', texto or '').upper()
    if len(limpio) == 8:
        return f'{limpio[:4]}-{limpio[4:]}'
    return limpio
