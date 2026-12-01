"""
Configuración ASGI para el proyecto core.

Expone la variable de nivel de módulo `application`, que es la interfaz
ASGI usada por servidores compatibles con async (Daphne, Uvicorn, etc.).

Más información:
https://docs.djangoproject.com/en/6.1/howto/deployment/asgi/
"""

import os

from django.core.asgi import get_asgi_application

# Indica a Django qué archivo de configuración usar antes de inicializar la app.
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'core.settings')

# Punto de entrada ASGI que usará el servidor para manejar peticiones async.
application = get_asgi_application()
