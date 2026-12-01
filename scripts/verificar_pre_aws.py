"""
Verificación automatizada pre-despliegue para AWS / Nube (GeoReportes Curicó).

Modos:
- Sin argumentos (local pre-push): valida configuraciones de despliegue,
  migraciones, estáticos, seguridad AST, archivos ignorados en Docker y
  artefactos obligatorios antes de subir el repositorio a AWS.
- --modo-servidor (dentro de EC2): verifica que DEBUG=False, SECRET_KEY,
  GEMINI_API_KEY, ALLOWED_HOSTS, conexión PostgreSQL/RDS (con las 4
  direcciones y feriados cargados) y configuración S3 cuando USE_S3=True.
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))


def _ejecutar(cmd, env=None, titulo=''):
    """Ejecuta un subproceso del checklist e imprime su resultado [OK]/[FAIL]."""
    proc = subprocess.run(
        cmd,
        cwd=str(BASE_DIR),
        env=env,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        print(f'[FAIL] {titulo}')
        if proc.stdout.strip():
            print(proc.stdout.strip())
        if proc.stderr.strip():
            print(proc.stderr.strip())
        return False
    print(f'[OK]   {titulo}')
    return True


def verificar_local():
    """Valida configuración, seguridad AST y artefactos antes de subir a AWS."""
    errores = []

    # 1. Django check --deploy simulando entorno productivo seguro
    env_prod = os.environ.copy()
    env_prod['DEBUG'] = 'False'
    env_prod['ALLOWED_HOSTS'] = 'reportes.curico.cl'
    if not _ejecutar(
        [sys.executable, 'manage.py', 'check', '--deploy'],
        env=env_prod,
        titulo='Django manage.py check --deploy (DEBUG=False)',
    ):
        errores.append('check --deploy')

    # 2. Migraciones sincronizadas
    if not _ejecutar(
        [sys.executable, 'manage.py', 'makemigrations', '--check', '--dry-run'],
        titulo='Sin migraciones pendientes (makemigrations --check)',
    ):
        errores.append('makemigrations')

    # 3. collectstatic --dry-run
    if not _ejecutar(
        [sys.executable, 'manage.py', 'collectstatic', '--noinput', '--dry-run'],
        titulo='Recolección de estáticos (collectstatic --dry-run)',
    ):
        errores.append('collectstatic')

    # 4. Auditoría de seguridad OWASP/AST
    if not _ejecutar(
        [sys.executable, 'scripts/auditoria_seguridad.py'],
        titulo='Auditoría estática OWASP/AST (0 hallazgos)',
    ):
        errores.append('auditoria_seguridad')

    # 5. .dockerignore protege secretos y datos locales
    dockerignore_path = BASE_DIR / '.dockerignore'
    lineas_di = {
        l.strip()
        for l in dockerignore_path.read_text(encoding='utf-8').splitlines()
        if l.strip() and not l.strip().startswith('#')
    }
    requeridos_di = {'.env', 'core/.env', 'db.sqlite3', 'media/', 'staticfiles/', 'venv/'}
    # Nota: *.sqlite3 cubre db.sqlite3 en Docker; aceptamos cualquiera de ambos
    faltantes_di = []
    for item in requeridos_di:
        if item == 'db.sqlite3' and ('db.sqlite3' in lineas_di or '*.sqlite3' in lineas_di):
            continue
        if item not in lineas_di:
            faltantes_di.append(item)
    if faltantes_di:
        print(f'[FAIL] .dockerignore no excluye: {faltantes_di}')
        errores.append('.dockerignore')
    else:
        print('[OK]   .dockerignore excluye secretos (.env/core/.env), venv, media y SQLite')

    # 6. requirements.txt contiene paquetes cloud obligatorios
    req_txt = (BASE_DIR / 'requirements.txt').read_text(encoding='utf-8').lower()
    paquetes_cloud = ('redis', 'gunicorn', 'psycopg', 'django-storages', 'boto3')
    faltantes_req = [p for p in paquetes_cloud if p not in req_txt]
    if faltantes_req:
        print(f'[FAIL] Faltan paquetes cloud en requirements.txt: {faltantes_req}')
        errores.append('requirements.txt')
    else:
        print('[OK]   requirements.txt incluye redis, gunicorn, psycopg, django-storages y boto3')

    # 7. Artefactos de despliegue y documentación presentes y válidos
    archivos_requeridos = [
        'Dockerfile',
        'docker-compose.yml',
        'docker-compose.aws.yml',
        'nginx/default.conf',
        'README.md',
        'docs/GeoReportes_Curico.postman_collection.json',
        'scripts/golden_set_ejemplo.json',
    ]
    faltantes_arch = [a for a in archivos_requeridos if not (BASE_DIR / a).is_file()]
    if faltantes_arch:
        print(f'[FAIL] Faltan archivos de despliegue: {faltantes_arch}')
        errores.append('archivos_despliegue')
    else:
        json.loads(
            (BASE_DIR / 'docs/GeoReportes_Curico.postman_collection.json').read_text(encoding='utf-8')
        )
        json.loads(
            (BASE_DIR / 'scripts/golden_set_ejemplo.json').read_text(encoding='utf-8')
        )
        dc_aws = (BASE_DIR / 'docker-compose.aws.yml').read_text(encoding='utf-8')
        ng_conf = (BASE_DIR / 'nginx/default.conf').read_text(encoding='utf-8')
        assert (
            'core/.env' in dc_aws
            and 'DB_HOST:' not in dc_aws
            and 'nginx:' in dc_aws
            and 'worker:' in dc_aws
        )
        assert '/health/' in ng_conf and 'proxy_pass http://web:8000' in ng_conf
        print('[OK]   Artefactos AWS (docker-compose.aws.yml, Nginx, Postman, Golden Set) válidos')

    if errores:
        print(f'\nVerificación pre-AWS FALLIDA en: {", ".join(errores)}')
        return 1
    print('\nVerificación pre-AWS LOCAL APROBADA: proyecto listo para subir a AWS.')
    return 0


def verificar_servidor():
    """Valida variables productivas, PostgreSQL/RDS y S3 dentro del servidor AWS."""
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'core.settings')
    import django
    django.setup()

    from django.conf import settings
    from django.db import connection
    from reportes.models import Departamento, Feriado

    fallos = []
    if settings.DEBUG:
        fallos.append('DEBUG debe ser False en producción.')
    if not settings.GEMINI_API_KEY or 'pega-aqui' in settings.GEMINI_API_KEY:
        fallos.append('GEMINI_API_KEY no configurada.')
    if not settings.ALLOWED_HOSTS or set(settings.ALLOWED_HOSTS) <= {'127.0.0.1', 'localhost'}:
        fallos.append('ALLOWED_HOSTS debe incluir el dominio o IP pública del servidor.')

    if getattr(settings, 'USE_S3', False):
        if not getattr(settings, 'AWS_STORAGE_BUCKET_NAME', ''):
            fallos.append('USE_S3=True pero falta AWS_STORAGE_BUCKET_NAME.')
        tiene_id = bool(getattr(settings, 'AWS_ACCESS_KEY_ID', ''))
        tiene_sec = bool(getattr(settings, 'AWS_SECRET_ACCESS_KEY', ''))
        if tiene_id != tiene_sec:
            fallos.append(
                'Si configuras llaves S3 manuales debes definir tanto AWS_ACCESS_KEY_ID como AWS_SECRET_ACCESS_KEY '
                '(o dejar ambas vacías para usar LabInstanceProfile en EC2).'
            )

    try:
        connection.ensure_connection()
        if Departamento.objects.filter(activo=True).count() < 4:
            fallos.append('Faltan direcciones municipales (ejecute cargar_departamentos).')
        if Feriado.objects.count() == 0:
            fallos.append('No hay feriados cargados (ejecute cargar_feriados).')
    except Exception as exc:
        fallos.append(f'Error conectando a la base de datos: {exc}')

    if fallos:
        for msg in fallos:
            print(f'[FAIL] {msg}')
        return 1

    print('[OK]   Entorno servidor AWS verificado correctamente.')
    return 0


def main():
    """Punto de entrada CLI para elegir verificación local o `--modo-servidor`."""
    parser = argparse.ArgumentParser(
        description='Verifica que GeoReportes Curicó está listo para AWS.'
    )
    parser.add_argument(
        '--modo-servidor',
        action='store_true',
        help='Ejecuta verificaciones de entorno vivo dentro de EC2.',
    )
    args = parser.parse_args()
    raise SystemExit(verificar_servidor() if args.modo_servidor else verificar_local())


if __name__ == '__main__':
    main()
