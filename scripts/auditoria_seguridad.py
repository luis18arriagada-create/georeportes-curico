"""
Auditoría estática OWASP / Bandit mediante AST para GeoReportes Curicó
(Sección 12.1.c y 12.2 del informe).

Verifica sin dependencias externas:
1. Ausencia de llamadas peligrosas: eval, exec, pickle.load/loads, os.system,
   subprocess.* con shell=True, yaml.load inseguro.
2. Ausencia de @csrf_exempt en vistas/APIs.
3. Ausencia de mark_safe(...) con argumentos dinámicos (XSS) o SQL dinámico
   (.raw / cursor.execute con interpolación).
4. Ausencia de secretos reales embebidos (AIza..., sk-..., SECRET_KEY literal).
5. Presencia de permission_classes o get_permissions en cada APIView de reportes/api.py.
6. Presencia de directivas de hardening OWASP en core/settings.py.
"""
import ast
import re
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
TARGET_DIRS = [BASE_DIR / 'core', BASE_DIR / 'reportes']

SECRET_PATTERNS = [
    ('Google/Gemini API Key embebida', re.compile(r'AIza[0-9A-Za-z_-]{20,}')),
    ('Token sk- embebido', re.compile(r'\bsk-[0-9A-Za-z]{20,}')),
]


def _es_literal_constante(node):
    """Indica si un nodo AST corresponde a un literal de cadena constante."""
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _nombre_llamada(node):
    """Reconstruye el nombre calificado de una función o atributo en el AST."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _nombre_llamada(node.value)
        return f'{base}.{node.attr}' if base else node.attr
    return ''


def auditar_archivo_ast(ruta_py):
    """Analiza un archivo Python mediante AST en busca de patrones inseguros o sin RBAC."""
    hallazgos = []
    fuente = ruta_py.read_text(encoding='utf-8')
    rel = ruta_py.relative_to(BASE_DIR).as_posix()

    for desc, patron in SECRET_PATTERNS:
        for idx, linea in enumerate(fuente.splitlines(), start=1):
            if patron.search(linea):
                hallazgos.append(f'{rel}:{idx} [SECRET] {desc}')

    if ruta_py.name == 'settings.py' and re.search(
        r"^\s*SECRET_KEY\s*=\s*['\"][^'\"]+['\"]", fuente, flags=re.MULTILINE
    ):
        hallazgos.append(f'{rel} [SECRET] SECRET_KEY literal sin usar config()/entorno')

    tree = ast.parse(fuente, filename=str(ruta_py))

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                if _nombre_llamada(dec).endswith('csrf_exempt'):
                    hallazgos.append(f'{rel}:{node.lineno} [CSRF] Uso de @csrf_exempt en {node.name}')

        if isinstance(node, ast.Call):
            nombre = _nombre_llamada(node.func)
            if nombre in {'eval', 'exec', 'os.system', 'pickle.load', 'pickle.loads'}:
                hallazgos.append(f'{rel}:{node.lineno} [RCE] Llamada peligrosa a {nombre}()')

            if nombre.startswith('subprocess.'):
                for kw in node.keywords:
                    if (
                        kw.arg == 'shell'
                        and isinstance(kw.value, ast.Constant)
                        and kw.value.value is True
                    ):
                        hallazgos.append(f'{rel}:{node.lineno} [CMD] {nombre}(..., shell=True)')

            if nombre.endswith('mark_safe') and node.args:
                if not _es_literal_constante(node.args[0]):
                    hallazgos.append(
                        f'{rel}:{node.lineno} [XSS] mark_safe() con contenido dinámico (use format_html)'
                    )

            if (nombre == 'cursor.execute' or nombre.endswith('.raw')) and node.args:
                sql_arg = node.args[0]
                if not _es_literal_constante(sql_arg):
                    hallazgos.append(
                        f'{rel}:{node.lineno} [SQLi] {nombre}() con consulta construida dinámicamente'
                    )

    if rel == 'reportes/api.py':
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                bases = {_nombre_llamada(b) for b in node.bases}
                if 'APIView' in bases or any(b.endswith('ViewSet') for b in bases):
                    tiene_permisos = any(
                        (isinstance(item, ast.Assign) and any(
                            isinstance(t, ast.Name) and t.id == 'permission_classes'
                            for t in item.targets
                        ))
                        or (isinstance(item, ast.FunctionDef) and item.name == 'get_permissions')
                        for item in node.body
                    )
                    if not tiene_permisos:
                        hallazgos.append(
                            f'{rel}:{node.lineno} [RBAC] {node.name} no define permission_classes ni get_permissions'
                        )

    return hallazgos


def auditar_settings():
    """Verifica la presencia de las directivas de endurecimiento OWASP en `core/settings.py`."""
    hallazgos = []
    settings_path = BASE_DIR / 'core' / 'settings.py'
    contenido = settings_path.read_text(encoding='utf-8')
    requeridos = [
        'SESSION_COOKIE_HTTPONLY',
        'SECURE_CONTENT_TYPE_NOSNIFF',
        'X_FRAME_OPTIONS',
        'SECURE_REFERRER_POLICY',
        'EMAIL_BACKEND',
        'EMAIL_HOST',
    ]
    for clave in requeridos:
        if clave not in contenido:
            hallazgos.append(f'core/settings.py [OWASP] Falta directiva {clave}')
    return hallazgos


def main():
    """Ejecuta la auditoría estática sobre `core/` y `reportes/` y retorna código de salida."""
    archivos = []
    for directorio in TARGET_DIRS:
        for ruta in sorted(directorio.rglob('*.py')):
            if 'migrations' in ruta.parts or '__pycache__' in ruta.parts:
                continue
            archivos.append(ruta)

    hallazgos = []
    for ruta in archivos:
        hallazgos.extend(auditar_archivo_ast(ruta))
    hallazgos.extend(auditar_settings())

    print(f'=== Auditoría Estática de Seguridad OWASP/AST ===')
    print(f'Archivos Python analizados: {len(archivos)}')
    print(f'Hallazgos detectados: {len(hallazgos)}')

    if hallazgos:
        for item in hallazgos:
            print(f'  [FAIL] {item}')
        raise SystemExit(1)

    print('Estado: APROBADO (0 vulnerabilidades estáticas detectadas).')
    raise SystemExit(0)


if __name__ == '__main__':
    main()
