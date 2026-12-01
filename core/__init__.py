"""
Este archivo se ejecuta automáticamente cuando Django carga el paquete 'core'.

Importar la app de Celery aquí asegura que se cargue en cuanto arranca
Django, y que el decorador @shared_task (usado en tasks.py de otras apps)
pueda encontrar esta instancia de Celery sin necesidad de importarla
manualmente en cada archivo.
"""

from .celery import app as celery_app

__all__ = ('celery_app',)
