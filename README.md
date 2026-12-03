# GeoReportes Curicó — Sistema Inteligente de Reportes Ciudadanos

Plataforma web y API REST en **Django 6** orientada a la gestión municipal de Curicó. Permite a los vecinos enviar incidencias urbanas geolocalizadas con fotografía; clasifica automáticamente cada caso en segundo plano mediante **Gemini Vision** y **Celery**; deduplica reportes cercanos; protege la privacidad anonimizando rostros y patentes; genera un comprobante PDF verificable con QR; y entrega a los funcionarios municipales un panel operativo con plazos en días hábiles, semáforo SLA, mapa de calor e indicadores de gestión.

---

## Tabla de Contenidos

1. [Características principales](#1-características-principales)
2. [Arquitectura y stack tecnológico](#2-arquitectura-y-stack-tecnológico)
3. [Estructura del repositorio](#3-estructura-del-repositorio)
4. [Instalación y ejecución local](#4-instalación-y-ejecución-local)
5. [Variables de entorno (`core/.env`)](#5-variables-de-entorno-coreenv)
6. [Roles RBAC, rutas web y API REST](#6-roles-rbac-rutas-web-y-api-rest)
7. [Pruebas desde celular (LAN o túnel HTTPS)](#7-pruebas-desde-celular-lan-o-túnel-https)
8. [Calidad, auditoría de seguridad y pruebas](#8-calidad-auditoría-de-seguridad-y-pruebas)
9. [Despliegue en la nube (Docker / VPS / AWS Academy)](#9-despliegue-en-la-nube-docker--vps--aws-academy)
10. [Monitoreo, respaldos y ahorro de créditos en AWS](#10-monitoreo-respaldos-y-ahorro-de-créditos-en-aws)
11. [Solución de problemas frecuentes](#11-solución-de-problemas-frecuentes)

---

## 1. Características principales

- **Captura georreferenciada con validación comunal:** acepta únicamente imágenes JPG/PNG reales (hasta 8 MB), valida coordenadas GPS mediante el módulo de geofencing de Curicó (`GEOFENCING_ACTIVO`) y sanea las entradas ciudadanas.
- **Clasificación automática con IA y moderación:** analiza la fotografía y descripción con `google-genai` y esquema estricto Pydantic (`FichaInspeccionMunicipal`), asignando una de las **4 direcciones municipales oficiales**:
  1. `Dirección de Obras Municipales (DOM)`
  2. `Aseo y Ornato`
  3. `Tránsito`
  4. `Dirección de Seguridad Pública`
- **Derivación automática de emergencias y fauna (SAG):** si detecta delitos o emergencias críticas (armas, incendios, accidentes graves, violencia), descarta el flujo municipal y muestra al ciudadano canales de respuesta inmediata (`133`, `134`, `131`, `132`) o contacto del **SAG** para fauna silvestre.
- **Deduplicación espacio-temporal + similitud visual:** agrupa automáticamente reportes repetidos del mismo departamento dentro de un radio y ventana temporal configurados, combinando distancia Haversine, similitud semántica y perceptual (`OpenCV` dHash/histograma/ORB), sumando adhesiones al expediente padre.
- **Privacidad y anonimización automática (Ley 19.628 / 21.719):** elimina metadatos EXIF (incluyendo GPS incrustado) y difumina rostros y patentes detectados tanto en evidencias ciudadanas como en fotografías de cierre, tanto en almacenamiento local como en S3/R2.
- **Folio municipal interno inmutable:** cada caso aceptado recibe un folio institucional correlativo (`CUR-AAAA-NNNNNN`) protegido contra modificación/borrado en ORM, Django Admin y triggers SQL (SQLite y PostgreSQL). El folio es de **uso exclusivo de `staff` y `admin`**; al ciudadano se le entrega únicamente su **código de seguimiento** (`XXXX-XXXX`) y comprobante PDF/QR verificable.
- **Plazos en días hábiles y KPIs operativos:** calcula automáticamente vencimientos descontando fines de semana y feriados chilenos cargados en BD (`Feriado`), con semáforo (`verde`, `amarillo`, `rojo`) y 4 KPIs en `/panel/`: tiempo de clasificación (`T_clasificación`), tiempo promedio de resolución, % resueltos dentro de plazo y % de reincidencia por deduplicación.
- **Notificaciones HTML con comprobante PDF adjunto:** envía correos institucionales mediante `EmailMultiAlternatives` al aceptar el reporte (con el comprobante PDF adjunto), al asignar cuadrilla, al cerrar con evidencia y al rechazar por moderación.

---

## 2. Arquitectura y stack tecnológico

| Capa | Local (Desarrollo / Pruebas) | Producción (VPS / AWS) |
|---|---|---|
| Backend Web | Django 6 + Django REST Framework | Gunicorn + Nginx (`nginx/default.conf`) |
| Cola Asíncrona | Celery (`sqlalchemy+sqlite`) | Celery Worker + Redis (`redis:7-alpine`) |
| Base de Datos | SQLite (`db.sqlite3`) | PostgreSQL 16 o AWS RDS (`DB_SSLMODE=require`) |
| Almacenamiento Media | Disco local (`media/`) | AWS S3 o Cloudflare R2 (`django-storages` + `boto3`) |
| IA / Visión | Gemini API (`GEMINI_MODEL`, `GEMINI_MAX_IMAGE_PX`) | Gemini API con esquema JSON Pydantic y reintentos |
| Documentos y Mapas | ReportLab (PDF + QR) + Leaflet | ReportLab + Leaflet + `Pillow` + `OpenCV` |
| Seguridad | RBAC (`ciudadano`, `staff`, `admin`), CSRF, cabeceras OWASP | HTTPS/TLS (Let's Encrypt / Certbot) + `LabInstanceProfile` IAM |

---

## 3. Estructura del repositorio

```text
.
├── core/                         # Proyecto Django (settings, urls, wsgi, asgi, celery)
├── docs/
│   └── GeoReportes_Curico.postman_collection.json
├── nginx/
│   └── default.conf              # Proxy inverso Nginx + cabeceras + plantilla HTTPS
├── reportes/                     # App principal (modelos, vistas, API, IA, PDF, RBAC)
│   ├── management/commands/      # cargar_departamentos y cargar_feriados
│   ├── migrations/               # Migraciones Django + triggers de folio inmutable
│   └── templates/reportes/       # Plantillas web públicas, panel staff y emails HTML
├── scripts/
│   ├── auditoria_seguridad.py    # Auditoría estática OWASP / AST
│   ├── benchmark_ingesta.py      # Prueba de concurrencia (p95 < 2000 ms)
│   ├── evaluar_golden_set.py     # Evaluación reproducible sobre Golden Set
│   ├── golden_set_ejemplo.json   # Dataset de 24 casos etiquetados
│   └── verificar_pre_aws.py      # Checklist automatizado pre-despliegue y servidor
├── .dockerignore
├── .env.example                  # Plantilla de variables de entorno (copiar a core/.env)
├── .gitignore
├── Dockerfile
├── docker-compose.aws.yml        # Stack EC2 + RDS PostgreSQL + Redis + S3 + Nginx
├── docker-compose.yml            # Stack VPS todo-en-uno con PostgreSQL 16 local
├── manage.py
├── README.md
└── requirements.txt
```

---

## 4. Instalación y ejecución local

Los comandos de ejemplo usan **Windows PowerShell**. En **Linux/macOS**, reemplaza `python` por `python3`, `.\venv\Scripts\Activate.ps1` por `source venv/bin/activate`, y ejecuta Celery sin `--pool=solo`.

### 4.1 Requisitos previos

- **Python 3.12+** (`python --version`)
- **API Key de Gemini** (Google AI Studio)
- Conexión a internet (para Gemini API y tiles/CDN del mapa)

### 4.2 Entorno virtual y dependencias

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
# Si PowerShell bloquea scripts en la sesión actual:
# Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass

pip install -r requirements.txt
```

### 4.3 Configurar `core/.env`

Copia la plantilla oficial hacia `core/.env` (el archivo nunca debe subirse a Git):

```powershell
Copy-Item .env.example core\.env
```

Genera una `SECRET_KEY` segura:

```powershell
python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
```

Edita `core/.env` completando al menos `SECRET_KEY`, `DEBUG=True`, `ALLOWED_HOSTS=127.0.0.1,localhost`, `GEMINI_API_KEY` y `GEOFENCING_ACTIVO=True` (pon `False` si pruebas desde fuera de Curicó).

### 4.4 Base de datos, catálogos y cuentas RBAC

```powershell
python manage.py check
python manage.py migrate
python manage.py cargar_departamentos
python manage.py cargar_feriados
python manage.py createsuperuser
```

Para crear una cuenta operativa de funcionario (`staff`, acceso a `/panel/` sin acceso a `/admin/`), crea el usuario desde `/admin/` asignándole el rol **Staff Municipal** en su Perfil RBAC, o por consola en `python manage.py shell`:

```python
from django.contrib.auth import get_user_model
from reportes.models import PerfilUsuario

User = get_user_model()
u = User.objects.create_user(username='funcionario', password='CambiaEstaClave123!')
PerfilUsuario.objects.update_or_create(usuario=u, defaults={'rol': PerfilUsuario.ROL_STAFF})
```

### 4.5 Levantar servidor web y worker de Celery

Abre **dos terminales** en la raíz del proyecto con `(venv)` activo:

**Terminal 1 — Servidor web Django:**
```powershell
python manage.py runserver
```

**Terminal 2 — Worker de Celery (procesa Gemini, PDF, deduplicación y correos):**
```powershell
celery -A core worker --loglevel=info --pool=solo
```

> Cada vez que modifiques `reportes/tasks.py` o `reportes/services.py`, reinicia el worker de Celery para recargar el código.

---

## 5. Variables de entorno (`core/.env`)

Consulta [`.env.example`](.env.example) para ver todas las variables soportadas:

| Variable | Uso | Valor ejemplo local / producción |
|---|---|---|
| `SECRET_KEY` | Firma criptográfica Django | Clave aleatoria larga |
| `DEBUG` | Modo depuración | `True` (local) / `False` (producción) |
| `ALLOWED_HOSTS` | Hosts HTTP permitidos | `127.0.0.1,localhost` / dominio o IP pública |
| `CSRF_TRUSTED_ORIGINS` | Orígenes confiables HTTPS/túnel | `https://tu-dominio.cl` |
| `SITE_URL` | URL pública base para enlaces en correos Celery | `https://tu-dominio.cl` |
| `GEMINI_API_KEY` | Clave de Google AI Studio | `AIza...` |
| `GEMINI_MODEL` | Modelo Gemini Vision configurable | `gemini-3.5-flash-lite` |
| `GEMINI_MAX_IMAGE_PX` | Lado máximo enviado a IA para ahorrar ancho de banda | `1024` |
| `GEOFENCING_ACTIVO` | Restringe envíos al área de Curicó | `True` (`False` si pruebas en otra ciudad) |
| `EMAIL_BACKEND` | Backend de envío de correos | `console.EmailBackend` (local) / `smtp.EmailBackend` |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL` | Credenciales SMTP reales | Ej. `smtp.gmail.com:587` (piloto) o Amazon SES (producción) |
| `DB_ENGINE`, `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_SSLMODE`, `DB_CONN_MAX_AGE` | Motor PostgreSQL / RDS | Opcional en local (usa SQLite si no se define) |
| `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND` | Broker Redis en producción | `redis://redis:6379/0` y `/1` |
| `USE_S3`, `AWS_STORAGE_BUCKET_NAME`, `AWS_S3_REGION_NAME`, `AWS_QUERYSTRING_AUTH` | Almacenamiento privado en S3 / R2 | En EC2 con `LabInstanceProfile` deja las llaves AWS vacías |
| `SECURE_SSL_REDIRECT`, `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE` | Endurecimiento HTTPS | `True` con TLS activo; `False` si pruebas por HTTP |

---

## 6. Roles RBAC, rutas web y API REST

El sistema separa estrictamente los permisos en tres roles:

| Rol | Dónde inicia sesión | Acceso permitido | Acceso denegado |
|---|---|---|---|
| **Ciudadano** | Público (sin login) | `/`, `/subir/`, `/recibido/<codigo>/`, `/seguimiento/`, `/comprobante/<codigo>/`, `/verificar/<hash>/` | `/panel/`, `/mapa/`, `/departamentos/`, `/admin/`, folio interno |
| **Staff Municipal** (`ROL_STAFF`) | `/login/` | `/panel/`, `/detalle/<pk>/`, `/mapa/`, `/departamentos/`, folio interno `CUR-AAAA-NNNNNN`, acciones de gestión | `/admin/` (bloqueado con 403 / redirección) |
| **Administrador** (`ROL_ADMIN` o superuser) | `/login/` o `/admin/` | `/admin/` (catálogos, feriados, usuarios y roles RBAC) | Mantiene trazabilidad sin poder borrar folios ni historial |

### Endpoints API REST y colección Postman

Importa [`docs/GeoReportes_Curico.postman_collection.json`](docs/GeoReportes_Curico.postman_collection.json) en Postman para probar todos los endpoints:

- `GET /health/` — Healthcheck de aplicación y base de datos (`200 OK` o `503`).
- `GET /api/auth/me/` — Perfil y rol RBAC autenticado.
- `GET, POST /api/reportes/` — Creación ciudadana (`AllowAny` en `POST`) y listado operativo (`staff`/`admin` en `GET`).
- `GET /api/reportes/<id>/` — Detalle de reporte (`staff`/`admin`).
- `GET /api/seguimiento/<codigo>/` — Seguimiento público por código ciudadano (nunca expone el folio interno ni datos personales).
- `GET /api/departamentos/` — Catálogo de direcciones municipales.
- `GET /api/kpis/` — KPIs operativos (`staff`/`admin`).

---

## 7. Pruebas desde celular (LAN o túnel HTTPS)

Los navegadores móviles **solo entregan coordenadas GPS en contextos seguros (`https://` o `localhost`)**. Si abres `http://192.168.x.x:8000/subir/` directamente, el botón de envío permanecerá bloqueado hasta habilitar una de estas dos opciones:

### Opción A: Túnel HTTPS (recomendado para Android e iPhone)

1. Con `runserver` ejecutándose en el puerto `8000`, abre un túnel con `ngrok` o `cloudflared`:
   ```powershell
   cloudflared tunnel --url http://localhost:8000
   # o: ngrok http 8000
   ```
2. Agrega el dominio del túnel en `core/.env` y reinicia `runserver`:
   ```env
   ALLOWED_HOSTS=127.0.0.1,localhost,.trycloudflare.com,.ngrok-free.app
   CSRF_TRUSTED_ORIGINS=https://*.trycloudflare.com,https://*.ngrok-free.app
   ```
3. Abre `https://<tu-subdominio>/subir/` desde el celular. Recuerda cerrar el túnel al finalizar.

### Opción B: Misma red Wi-Fi + flag de Chrome (solo Android)

1. Obtén tu IPv4 local con `ipconfig` (ej. `192.168.1.50`) y agrégala a `ALLOWED_HOSTS` en `core/.env`.
2. Levanta Django escuchando en la red local: `python manage.py runserver 0.0.0.0:8000`.
3. En Chrome Android abre `chrome://flags/#unsafely-treat-insecure-origin-as-secure`, habilita `http://192.168.1.50:8000` y presiona **Relaunch**.

---

## 8. Calidad, auditoría de seguridad y pruebas

Todas las utilidades de QA trabajan de forma aislada sobre bases temporales o sin modificar `db.sqlite3`:

```powershell
# 1. Suite completa de pruebas Django + cobertura mínima 70%
.\venv\Scripts\python.exe -m coverage run --source=reportes,core --omit=*/migrations/* manage.py test reportes -v 2
.\venv\Scripts\python.exe -m coverage report -m --fail-under=70

# 2. Auditoría estática OWASP / AST (RCE, XSS, SQLi, CSRF, secretos, RBAC)
.\venv\Scripts\python.exe scripts\auditoria_seguridad.py

# 3. Evaluación reproducible de clasificación IA sobre el Golden Set (24 casos)
.\venv\Scripts\python.exe scripts\evaluar_golden_set.py
# Con API real de Gemini:
# .\venv\Scripts\python.exe scripts\evaluar_golden_set.py --modo real

# 4. Benchmark de concurrencia (50 envíos simultáneos en /api/reportes/, p95 < 2000 ms)
.\venv\Scripts\python.exe scripts\benchmark_ingesta.py

# 5. Checklist integral pre-despliegue AWS (local)
.\venv\Scripts\python.exe scripts\verificar_pre_aws.py
```

---

## 9. Despliegue en la nube (Docker / VPS / AWS Academy)

### Opción A: VPS único con Docker Compose (`docker-compose.yml`)

1. Conecta por SSH al VPS (Ubuntu 24.04 LTS, mínimo 2 vCPU / 4 GB RAM) con Docker y Docker Compose v2 instalados.
2. Clona el repositorio en `/opt/georeportes` y crea `core/.env` a partir de `.env.example` con `DEBUG=False`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `SITE_URL`, `GEMINI_API_KEY`, credenciales SMTP y de PostgreSQL.
3. Si aún no configuras TLS/HTTPS, deja en `core/.env`:
   ```env
   SECURE_SSL_REDIRECT=False
   SESSION_COOKIE_SECURE=False
   CSRF_COOKIE_SECURE=False
   ```
4. Construye y levanta los contenedores (`db`, `redis`, `web`, `worker`, `nginx`):
   ```bash
   docker compose up -d --build
   docker compose exec web python manage.py createsuperuser
   curl -i http://127.0.0.1/health/
   ```

### Opción B: AWS Academy Learner Lab (EC2 + RDS PostgreSQL + S3 con `LabInstanceProfile`)

Configuración validada para cuentas **AWS Academy (`voclabs`, región `us-east-1`)** donde IAM no permite crear usuarios con access keys permanentes ni usar Amazon SES sin verificación productiva:

1. **Security Groups (`us-east-1`):**
   - `sg-georeportes-web` (EC2): entrada TCP `80` (`0.0.0.0/0`), TCP `443` (`0.0.0.0/0`) y TCP `22` (solo tu IP).
   - `sg-georeportes-rds` (RDS): entrada PostgreSQL TCP `5432` exclusivamente desde `sg-georeportes-web`.
2. **Bucket S3 privado:** crea un bucket (ej. `georeportes-curico-media-2026`) con **Bloquear todo el acceso público** y **Versionado** activados. No crees credenciales IAM; `boto3` tomará automáticamente el rol `LabInstanceProfile`.
3. **RDS PostgreSQL (`db.t3.micro` o `db.t4g.micro`):** PostgreSQL 16, 20 GiB gp3, sin acceso público, grupo `sg-georeportes-rds`. Crea la base de datos inicial (ej. `postgres` o `georeportes`).
4. **Instancia EC2 (`t3.medium`, Ubuntu 24.04 LTS, 30 GiB gp3):**
   - **Detalles avanzados → Perfil de instancia IAM:** selecciona **`LabInstanceProfile`**.
   - **Límite de saltos de metadatos IMDSv2:** cambia `1` por **`2`** (obligatorio para que el contenedor Docker alcance el rol IAM en `169.254.169.254`).
5. **Archivo `/opt/georeportes/core/.env` en el EC2:**
   ```env
   DEBUG=False
   SECRET_KEY=<clave-aleatoria-segura>
   ALLOWED_HOSTS=<IP_ELASTICA_O_DOMINIO>,localhost,127.0.0.1
   CSRF_TRUSTED_ORIGINS=https://<TU_DOMINIO_O_SSLIP_IO>
   SITE_URL=https://<TU_DOMINIO_O_SSLIP_IO>

   SECURE_SSL_REDIRECT=True
   SESSION_COOKIE_SECURE=True
   CSRF_COOKIE_SECURE=True

   GEMINI_API_KEY=<tu-gemini-api-key>
   GEMINI_MODEL=gemini-3.5-flash-lite
   GEMINI_MAX_IMAGE_PX=1024
   GEOFENCING_ACTIVO=True

   DB_ENGINE=django.db.backends.postgresql
   DB_HOST=<endpoint-rds>.rds.amazonaws.com
   DB_PORT=5432
   DB_NAME=postgres
   DB_USER=postgres
   DB_PASSWORD=<clave-rds>
   DB_SSLMODE=require
   DB_CONN_MAX_AGE=60

   USE_S3=True
   AWS_STORAGE_BUCKET_NAME=georeportes-curico-media-2026
   AWS_S3_REGION_NAME=us-east-1
   AWS_QUERYSTRING_AUTH=True

   EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
   EMAIL_HOST=smtp.gmail.com
   EMAIL_PORT=587
   EMAIL_USE_TLS=True
   EMAIL_HOST_USER=<tu-correo>@gmail.com
   EMAIL_HOST_PASSWORD=<app-password-16-caracteres>
   DEFAULT_FROM_EMAIL=<tu-correo>@gmail.com
   ```
6. **Desplegar y verificar dentro de EC2:**
   ```bash
   docker compose -f docker-compose.aws.yml up -d --build
   docker compose -f docker-compose.aws.yml exec web python manage.py createsuperuser
   docker compose -f docker-compose.aws.yml exec web python scripts/verificar_pre_aws.py --modo-servidor
   ```
7. **HTTPS con Let's Encrypt / Certbot:**
   - Si no tienes dominio propio, puedes usar una Elastic IP con `sslip.io` (ej. `<A-B-C-D>.sslip.io`) para emitir un certificado válido con `certbot certonly --standalone -d <tu-dominio>` (deteniendo temporalmente `nginx` en el puerto 80) y habilitando el bloque `listen 443 ssl http2;` en [`nginx/default.conf`](nginx/default.conf).

---

## 10. Monitoreo, respaldos y ahorro de créditos en AWS

- **Monitoreo:** apunta UptimeRobot o un check HTTP cada 5 min a `https://<tu-dominio>/health/`.
- **Respaldo diario (VPS con Docker):**
  ```cron
  0 3 * * * docker compose -f /opt/georeportes/docker-compose.yml exec -T db pg_dump -U georeportes georeportes | gzip > /backups/georeportes_$(date +\%F).sql.gz
  ```
- **AWS Academy (cuidado de créditos entre presentaciones):**
  - Detener **EC2** (*Detener instancia*), detener temporalmente **RDS** (*Detener temporalmente*) y finalizar la sesión del **Learner Lab** (*End Lab*) corta la facturación por cómputo (que es el gasto principal) manteniendo discos, RDS, S3 y certificados listos para reiniciar.
  - Ten en cuenta que una instancia **RDS** detenida se reinicia automáticamente tras **7 días** según la política de AWS, y los volúmenes EBS/RDS/S3 tienen un costo menor por almacenamiento mientras existan. Si no usarás el proyecto por semanas, crea una instantánea de RDS o elimina los recursos temporales.

---

## 11. Solución de problemas frecuentes

| Síntoma | Causa probable y solución |
|---|---|
| `UndefinedValueError: SECRET_KEY not found` | Falta `core/.env` o está guardado como `.env.txt`. |
| El reporte queda en *En cola* | El worker de Celery no está ejecutándose o le falta reiniciar tras editar `core/.env`. |
| `Error al analizar` en un reporte | `GEMINI_API_KEY` inválida o sin cuota; corrige `core/.env`, reinicia Celery y usa *Reintentar Análisis*. |
| El botón *Subir Registro* no se habilita en móvil | Estás accediendo por `http://` sin TLS; usa túnel HTTPS (`cloudflared`/`ngrok`) o dominio HTTPS. |
| "Ubicación fuera de Curicó" en pruebas locales | Cambia `GEOFENCING_ACTIVO=False` en `core/.env` y reinicia el servidor. |
| `Forbidden (403)` en formularios con proxy/túnel | Agrega la URL completa (`https://...`) en `CSRF_TRUSTED_ORIGINS` dentro de `core/.env`. |
| `ValueError: Invalid endpoint:` o fallo S3 en EC2 | Deja vacíos `AWS_S3_ENDPOINT_URL` y las llaves IAM en `core/.env`, y verifica que EC2 tenga `LabInstanceProfile` con IMDSv2 `hop limit = 2`. |
| `matching query does not exist` en worker local | Cola SQLite antigua (`celerydb.sqlite` / `results.sqlite`); detén el worker y elimina esos archivos temporales. |
