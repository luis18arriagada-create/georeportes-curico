"""
Django settings for core project.

Generado con 'django-admin startproject' usando Django 6.1.

Más información:
https://docs.djangoproject.com/en/6.1/topics/settings/
https://docs.djangoproject.com/en/6.1/ref/settings/
"""

import os
from pathlib import Path

# python-decouple lee las variables desde el archivo .env (en la raíz del
# proyecto) o desde variables de entorno reales. Instalar con:
#   pip install python-decouple
from decouple import Csv, config

# ──────────────────────────────────────────────
# RUTAS BASE
# ──────────────────────────────────────────────
# BASE_DIR apunta a la carpeta raíz del proyecto.
BASE_DIR = Path(__file__).resolve().parent.parent


# ──────────────────────────────────────────────
# SEGURIDAD
# ──────────────────────────────────────────────
# Los secretos ya NO están escritos en el código: se leen desde el archivo
# .env (que está en .gitignore y nunca se sube al repositorio). Copia
# .env.example como .env y completa los valores.
SECRET_KEY = config('SECRET_KEY')

# DEBUG = True solo debe usarse en desarrollo. En producción debe ser False.
DEBUG = config('DEBUG', default=True, cast=bool)

# Lista de dominios/IPs autorizados a servir esta app (separados por coma).
ALLOWED_HOSTS = config('ALLOWED_HOSTS', default='127.0.0.1,localhost', cast=Csv())

# Orígenes https desde los que se aceptan formularios. Solo hace falta al probar
# con un túnel (ngrok, Cloudflare Tunnel). Ejemplo: https://*.ngrok-free.app
CSRF_TRUSTED_ORIGINS = config('CSRF_TRUSTED_ORIGINS', default='', cast=Csv())


# ──────────────────────────────────────────────
# APLICACIONES INSTALADAS
# ──────────────────────────────────────────────
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'reportes',  # App propia del proyecto
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'core.urls'


# ──────────────────────────────────────────────
# PLANTILLAS (TEMPLATES)
# ──────────────────────────────────────────────
TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],  # Carpetas adicionales de templates (además de las de cada app)
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'core.wsgi.application'


# ──────────────────────────────────────────────
# BASE DE DATOS
# ──────────────────────────────────────────────
# https://docs.djangoproject.com/en/6.1/ref/settings/#databases
# Por defecto usa SQLite en desarrollo local; en contenedores/producción
# puede configurarse PostgreSQL 16 (AWS RDS o contenedor local) mediante variables de entorno.
DB_ENGINE = config('DB_ENGINE', default='django.db.backends.sqlite3')
if DB_ENGINE == 'django.db.backends.sqlite3':
    DATABASES = {
        'default': {
            'ENGINE': DB_ENGINE,
            'NAME': BASE_DIR / config('DB_NAME', default='db.sqlite3'),
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': DB_ENGINE,
            'NAME': config('DB_NAME', default='georeportes'),
            'USER': config('DB_USER', default='georeportes'),
            'PASSWORD': config('DB_PASSWORD', default=''),
            'HOST': config('DB_HOST', default='db'),
            'PORT': config('DB_PORT', default='5432'),
            'CONN_MAX_AGE': config('DB_CONN_MAX_AGE', default=60, cast=int),
            'CONN_HEALTH_CHECKS': True,
            'OPTIONS': {
                'sslmode': config('DB_SSLMODE', default='prefer'),
            },
        }
    }


# ──────────────────────────────────────────────
# VALIDACIÓN DE CONTRASEÑAS
# ──────────────────────────────────────────────
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]


# ──────────────────────────────────────────────
# INTERNACIONALIZACIÓN
# ──────────────────────────────────────────────
LANGUAGE_CODE = 'es-cl'
TIME_ZONE = 'America/Santiago'
USE_I18N = True
USE_TZ = True


# ──────────────────────────────────────────────
# ARCHIVOS ESTÁTICOS Y MULTIMEDIA
# ──────────────────────────────────────────────
# https://docs.djangoproject.com/en/6.1/howto/static-files/
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'

# Archivos subidos por usuarios (imágenes, comprobantes PDF, cierres)
MEDIA_URL = '/media/'
MEDIA_ROOT = os.path.join(BASE_DIR, 'media')
FILE_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 15 * 1024 * 1024

# Almacenamiento opcional en AWS S3 o Cloudflare R2 (django-storages)
# Si AWS_ACCESS_KEY_ID y AWS_SECRET_ACCESS_KEY están vacíos, boto3 usa el
# IAM Instance Profile del EC2 (ej. LabInstanceProfile en AWS Academy).
USE_S3 = config('USE_S3', default=False, cast=bool)
AWS_ACCESS_KEY_ID = config('AWS_ACCESS_KEY_ID', default='') or None
AWS_SECRET_ACCESS_KEY = config('AWS_SECRET_ACCESS_KEY', default='') or None
AWS_SESSION_TOKEN = config('AWS_SESSION_TOKEN', default='') or None
AWS_STORAGE_BUCKET_NAME = config('AWS_STORAGE_BUCKET_NAME', default='')
AWS_S3_REGION_NAME = config('AWS_S3_REGION_NAME', default='us-east-1')
AWS_S3_ENDPOINT_URL = config('AWS_S3_ENDPOINT_URL', default='') or None
AWS_S3_CUSTOM_DOMAIN = config('AWS_S3_CUSTOM_DOMAIN', default='') or None
AWS_QUERYSTRING_AUTH = config('AWS_QUERYSTRING_AUTH', default=True, cast=bool)


def _construir_opciones_s3(
    bucket_name,
    region_name='us-east-1',
    access_key='',
    secret_key='',
    session_token='',
    endpoint_url='',
    custom_domain='',
    querystring_auth=True,
):
    """Arma las opciones de S3Storage omitiendo llaves vacías para usar IAM Role en EC2."""
    opciones = {
        'bucket_name': bucket_name,
        'region_name': region_name,
        'querystring_auth': querystring_auth,
        'file_overwrite': False,
        'default_acl': None,
    }
    if access_key and secret_key:
        opciones['access_key'] = access_key
        opciones['secret_key'] = secret_key
        if session_token:
            opciones['security_token'] = session_token
    if endpoint_url:
        opciones['endpoint_url'] = endpoint_url
    if custom_domain:
        opciones['custom_domain'] = custom_domain
    return opciones


if USE_S3:
    _s3_options = _construir_opciones_s3(
        bucket_name=AWS_STORAGE_BUCKET_NAME,
        region_name=AWS_S3_REGION_NAME,
        access_key=AWS_ACCESS_KEY_ID,
        secret_key=AWS_SECRET_ACCESS_KEY,
        session_token=AWS_SESSION_TOKEN,
        endpoint_url=AWS_S3_ENDPOINT_URL,
        custom_domain=AWS_S3_CUSTOM_DOMAIN,
        querystring_auth=AWS_QUERYSTRING_AUTH,
    )

    STORAGES = {
        'default': {
            'BACKEND': 'storages.backends.s3.S3Storage',
            'OPTIONS': _s3_options,
        },
        'staticfiles': {
            'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage',
        },
    }


# ──────────────────────────────────────────────
# CORREO ELECTRÓNICO (SMTP configurable vía .env; consola por defecto en local)
# ──────────────────────────────────────────────
# https://docs.djangoproject.com/en/6.1/topics/email/#topic-email-configuration
EMAIL_BACKEND = config(
    'EMAIL_BACKEND',
    default='django.core.mail.backends.console.EmailBackend',
)
EMAIL_HOST = config('EMAIL_HOST', default='localhost')
EMAIL_PORT = config('EMAIL_PORT', default=587, cast=int)
EMAIL_USE_TLS = config('EMAIL_USE_TLS', default=True, cast=bool)
EMAIL_USE_SSL = config('EMAIL_USE_SSL', default=False, cast=bool)
EMAIL_HOST_USER = config('EMAIL_HOST_USER', default='')
EMAIL_HOST_PASSWORD = config('EMAIL_HOST_PASSWORD', default='')
EMAIL_TIMEOUT = config('EMAIL_TIMEOUT', default=10, cast=int)
DEFAULT_FROM_EMAIL = config('DEFAULT_FROM_EMAIL', default='reportes@curico.local')
SITE_URL = config('SITE_URL', default='').rstrip('/')


# ──────────────────────────────────────────────
# CLAVES DE SERVICIOS EXTERNOS
# ──────────────────────────────────────────────
# Se lee desde .env. Si no está definida queda vacía y el análisis con
# Gemini fallará (el reporte quedará en estado "Error al analizar").
GEMINI_API_KEY = config('GEMINI_API_KEY', default='')
GEMINI_MODEL = config('GEMINI_MODEL', default='gemini-3.5-flash-lite')
GEMINI_MAX_IMAGE_PX = config('GEMINI_MAX_IMAGE_PX', default=1024, cast=int)


# ──────────────────────────────────────────────
# ACCESO DE FUNCIONARIOS (ERS-RNF-03)
# ──────────────────────────────────────────────
# Las pantallas internas (lista, detalle, gestión) exigen iniciar sesión con
# una cuenta con permisos de "staff". Los ciudadanos no necesitan cuenta.
LOGIN_URL = 'login'
LOGIN_REDIRECT_URL = 'lista_ubicaciones'
LOGOUT_REDIRECT_URL = 'inicio'

REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework.authentication.SessionAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
}


# ──────────────────────────────────────────────
# SEMÁFORO DE PLAZOS (ERS-RF-08)
# ──────────────────────────────────────────────
# Días hábiles transcurridos desde la recepción formal del reporte.
# Verde: menos de SEMAFORO_AMARILLO_DESDE; Amarillo: desde ahí hasta
# SEMAFORO_ROJO_DESDE - 1; Rojo: SEMAFORO_ROJO_DESDE o más.
SEMAFORO_AMARILLO_DESDE = 5
SEMAFORO_ROJO_DESDE = 9


# ──────────────────────────────────────────────
# DEDUPLICACIÓN DE REPORTES (ERS-RF-05)
# ──────────────────────────────────────────────
# Un reporte nuevo se adhiere al original si está a menos de este radio, dentro
# de esta ventana de tiempo, en el mismo departamento y el original no está cerrado.
DEDUPLICACION_RADIO_METROS = 30
DEDUPLICACION_VENTANA_HORAS = 72
DEDUPLICACION_UMBRAL_SEMANTICO = 0.25
DEDUPLICACION_UMBRAL_VISUAL = 0.55


# ──────────────────────────────────────────────
# GEOFENCING COMUNAL (ERS-RN-02)
# ──────────────────────────────────────────────
# Los reportes cuyas coordenadas caigan fuera de esta zona se rechazan.
# Para probar desde fuera de Curicó, pon GEOFENCING_ACTIVO=False en el .env.
GEOFENCING_ACTIVO = config('GEOFENCING_ACTIVO', default=True, cast=bool)

# Polígono comunal de Curicó (ERS-RN-02): cubre casco urbano, Sarmiento,
# Tutuquén, Zapallar, Los Niches, Upeo y Potrero Grande, excluyendo comunas
# vecinas (Molina, Teno, Romeral, Rauco, Sagrada Familia, Talca).
GEOFENCING_POLIGONO = [
    [-34.915, -71.265],
    [-34.915, -71.205],
    [-34.972, -71.185],
    [-34.980, -71.145],
    [-35.040, -71.050],
    [-35.150, -70.930],
    [-35.240, -70.950],
    [-35.220, -71.110],
    [-35.095, -71.150],
    [-35.055, -71.245],
    [-35.015, -71.315],
    [-34.965, -71.300],
]

# Rectángulo de respaldo aproximado (referencia y compatibilidad).
GEOFENCING_BBOX = {
    'lat_min': -35.10,
    'lat_max': -34.88,
    'lon_min': -71.40,
    'lon_max': -71.08,
}


# ──────────────────────────────────────────────
# CELERY (SQLite en local; Redis configurable vía entorno para producción)
# ──────────────────────────────────────────────
CELERY_BROKER_URL = config('CELERY_BROKER_URL', default='sqla+sqlite:///celerydb.sqlite')
CELERY_RESULT_BACKEND = config('CELERY_RESULT_BACKEND', default='db+sqlite:///results.sqlite')
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TIMEZONE = 'America/Santiago'
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True

# ──────────────────────────────────────────────
# HARDENING DE SEGURIDAD OWASP (Sección 12.2)
# ──────────────────────────────────────────────
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'DENY'
SECURE_REFERRER_POLICY = 'strict-origin-when-cross-origin'

if not DEBUG:
    SESSION_COOKIE_SECURE = config('SESSION_COOKIE_SECURE', default=True, cast=bool)
    CSRF_COOKIE_SECURE = config('CSRF_COOKIE_SECURE', default=True, cast=bool)
    SECURE_SSL_REDIRECT = config('SECURE_SSL_REDIRECT', default=True, cast=bool)
    SECURE_REDIRECT_EXEMPT = [r'^health/$']
    SECURE_HSTS_SECONDS = config('SECURE_HSTS_SECONDS', default=31536000, cast=int)
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# ──────────────────────────────────────────────
# LOGGING (Docker / CloudWatch)
# ──────────────────────────────────────────────
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'estandar': {
            'format': '[%(asctime)s] %(levelname)s %(name)s: %(message)s',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'estandar',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': 'WARNING',
    },
    'loggers': {
        'django': {
            'handlers': ['console'],
            'level': 'INFO',
            'propagate': False,
        },
        'reportes': {
            'handlers': ['console'],
            'level': 'INFO',
            'propagate': False,
        },
    },
}
