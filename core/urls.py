"""
Enrutamiento raíz del proyecto GeoReportes Curicó.

Expone el panel administrativo de Django (`/admin/`), delega todas las rutas
ciudadanas, operativas y de API REST a `reportes.urls`, y sirve archivos
multimedia locales únicamente cuando `DEBUG=True`.
"""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', include('reportes.urls')),  # Vincula la app 'reportes' en la raíz del sitio
]

# Solo en modo desarrollo (DEBUG=True) Django sirve directamente los
# archivos multimedia subidos por el usuario. En producción esto debe
# hacerlo el servidor web (nginx, etc.), no Django.
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
