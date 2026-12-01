"""
Prueba de carga local para verificar ERS-RNF-01 (< 2000 ms, percentil 95)
con 50 envíos concurrentes sobre POST /api/reportes/ usando una base temporal.
"""

import atexit
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import os
from pathlib import Path
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time
from unittest.mock import patch

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

TEMP_DIR = tempfile.mkdtemp(prefix='georeportes_bench_')
DB_PATH = os.path.join(TEMP_DIR, 'bench.sqlite3')
MEDIA_DIR = os.path.join(TEMP_DIR, 'media')
os.makedirs(MEDIA_DIR, exist_ok=True)
atexit.register(shutil.rmtree, TEMP_DIR, True)

# Habilitar WAL antes de inicializar Django y apuntar la BD por env var
con_init = sqlite3.connect(DB_PATH)
con_init.execute('PRAGMA journal_mode=WAL;')
con_init.execute('PRAGMA synchronous=NORMAL;')
con_init.close()

os.environ['DB_ENGINE'] = 'django.db.backends.sqlite3'
os.environ['DB_NAME'] = DB_PATH
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'core.settings')

import django

django.setup()

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connections
from django.test import Client, override_settings
from PIL import Image

assert Path(settings.DATABASES['default']['NAME']).resolve() == Path(DB_PATH).resolve(), (
    f"La BD de benchmark no quedó aislada: {settings.DATABASES['default']['NAME']}"
)
settings.DATABASES['default'].setdefault('OPTIONS', {}).update(
    {'timeout': 30, 'init_command': 'PRAGMA busy_timeout=30000;'}
)


def _imagen_bytes():
    """Genera una imagen JPEG sintética en memoria para simular envíos ciudadanos."""
    buf = BytesIO()
    Image.new('RGB', (120, 90), color=(90, 120, 150)).save(buf, format='JPEG')
    return buf.getvalue()


def main():
    """Ejecuta 50 envíos concurrentes y mide cumplimiento de p95 < 2000 ms."""
    img_bytes = _imagen_bytes()

    try:
        with override_settings(
            MEDIA_ROOT=MEDIA_DIR,
            ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'],
        ):
            connections.close_all()
            call_command('migrate', verbosity=0)
            connections.close_all()

            def enviar_uno(idx):
                cliente = Client()
                t0 = time.perf_counter()
                try:
                    resp = cliente.post(
                        '/api/reportes/',
                        {
                            'imagen': SimpleUploadedFile(
                                f'bench_{idx}.jpg', img_bytes, content_type='image/jpeg'
                            ),
                            'latitud': '-34.985400',
                            'longitud': '-71.239400',
                            'direccion': f'Curicó #{idx}',
                            'descripcion': f'Bache de prueba {idx}',
                        },
                    )
                    status_code = resp.status_code
                finally:
                    connections.close_all()
                ms = (time.perf_counter() - t0) * 1000.0
                return status_code, ms

            with patch('reportes.views.tarea_analizar_registro_gemini.delay'):
                with ThreadPoolExecutor(max_workers=10) as pool:
                    resultados = list(pool.map(enviar_uno, range(50)))

            codigos = [r[0] for r in resultados]
            tiempos = sorted(r[1] for r in resultados)
            p50 = statistics.median(tiempos)
            p95 = tiempos[int(len(tiempos) * 0.95) - 1]
            exitosos = sum(1 for c in codigos if c == 201)

            print(f'Envíos totales: {len(resultados)} | HTTP 201: {exitosos}')
            print(
                f'Latencia (ms) -> min: {tiempos[0]:.1f} | media: {statistics.mean(tiempos):.1f} '
                f'| p50: {p50:.1f} | p95: {p95:.1f} | max: {tiempos[-1]:.1f}'
            )
            if exitosos != 50 or p95 >= 2000.0:
                sys.exit(1)
    finally:
        connections.close_all()
        shutil.rmtree(TEMP_DIR, ignore_errors=True)


if __name__ == '__main__':
    main()
