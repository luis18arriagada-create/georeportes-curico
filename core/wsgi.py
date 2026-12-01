"""
Configuración WSGI para el proyecto core.

Expone la variable de nivel de módulo `application`, que es la interfaz
WSGI usada por servidores tradicionales (Gunicorn, uWSGI, Apache, etc.).

Más información:
https://docs.djangoproject.com/en/6.1/howto/deployment/wsgi/
"""

import os

from django.core.wsgi import get_wsgi_application

# Indica a Django qué archivo de configuración usar antes de inicializar la app.
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'core.settings')

# Punto de entrada WSGI que usará el servidor para manejar peticiones síncronas.
application = get_wsgi_application()
