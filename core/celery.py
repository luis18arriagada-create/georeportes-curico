"""
Configuración de Celery para el proyecto 'core'.

Este archivo crea la instancia de la aplicación Celery y la conecta
con la configuración de Django (settings.py), usando el prefijo CELERY_
para todas las variables relacionadas (CELERY_BROKER_URL, etc.).
"""

import os

from celery import Celery

# Le indica a Celery cuál módulo de settings de Django usar.
# Debe coincidir con el nombre real del paquete del proyecto ('core').
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'core.settings')

# Se crea la instancia principal de la aplicación Celery.
# El nombre 'core' debe coincidir con el nombre del proyecto/paquete.
app = Celery('core')

# Carga la configuración de Celery desde settings.py de Django.
# namespace='CELERY' significa que solo se leerán las variables
# que empiecen con el prefijo CELERY_ (ej: CELERY_BROKER_URL).
app.config_from_object('django.conf:settings', namespace='CELERY')

# Busca automáticamente archivos tasks.py dentro de cada app
# instalada en INSTALLED_APPS y registra las tareas encontradas.
app.autodiscover_tasks()
