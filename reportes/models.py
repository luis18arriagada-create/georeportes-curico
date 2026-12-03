"""
Modelos de dominio de GeoReportes Curicó.

Define el catálogo de direcciones municipales y feriados chilenos, los reportes
ciudadanos (`UbicacionFotografica`), el dictamen IA/municipal (`AnalisisMunicipal`),
el comprobante PDF verificable (`ComprobantePDF`), perfiles RBAC, auditoría de
errores (`ReporteFallido`) e historial de trazabilidad con folio interno inmutable.
"""

import hashlib
import threading

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, OperationalError, models, transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone

from .utils import generar_codigo_seguimiento

_FOLIO_LOCK = threading.Lock()


class ReporteQuerySet(models.QuerySet):
    """QuerySet que impide eliminar o alterar folios en bloque (ERS-RN-03)."""

    def delete(self):
        raise PermissionDenied(
            'Los reportes con folio no pueden eliminarse (ERS-RN-03: '
            'inmutabilidad de folio y trazabilidad).'
        )

    def update(self, **kwargs):
        for campo in ('folio', 'codigo_seguimiento'):
            if campo in kwargs:
                nuevo_valor = kwargs[campo]
                existentes = self.exclude(**{f'{campo}__isnull': True}).values_list(
                    campo, flat=True
                )
                for guardado in existentes:
                    if guardado and nuevo_valor != guardado:
                        raise ValidationError(
                            f'El campo "{campo}" es inmutable y no puede modificarse (ERS-RN-03).'
                        )
        return super().update(**kwargs)


class UbicacionFotografica(models.Model):
    """
    Representa un reporte ciudadano: una fotografía tomada en terreno,
    junto con su ubicación GPS y una descripción opcional del problema.
    Es el modelo "raíz" del flujo: primero se crea este registro, y luego
    el análisis de IA (AnalisisMunicipal) o el descarte (ReporteFallido)
    se generan a partir de él.
    """

    # Estados del pipeline de análisis por IA. Permite mostrar en la UI
    # si el reporte está esperando turno en Celery, siendo procesado en
    # este momento, o si ya terminó (con éxito o con error).
    ESTADO_ANALISIS_CHOICES = [
        ('PENDIENTE_ANALISIS', 'Pendiente de Análisis'),
        ('SIN_ANALIZAR', 'Sin analizar'),
        ('EN_COLA', 'En cola'),
        ('PROCESANDO', 'Procesando'),
        ('COMPLETADO', 'Completado'),
        ('ERROR', 'Error al analizar'),
    ]

    imagen = models.ImageField(upload_to='imagenes_ubicaciones/')
    latitud = models.DecimalField(max_digits=9, decimal_places=6)
    longitud = models.DecimalField(max_digits=9, decimal_places=6)
    direccion = models.CharField(max_length=255, blank=True, null=True)
    fecha = models.DateTimeField(auto_now_add=True)
    descripcion = models.TextField(blank=True, null=True)
    # Opcional. Solo se usa para avisar el cierre del reporte (ERS-RF-09).
    # NUNCA se envía a la IA (ERS-RNF-04).
    email_contacto = models.EmailField(blank=True, default='')

    # Deduplicación (ERS-RF-05): si este reporte repite una falla ya
    # reportada cerca, queda "adherido" al expediente original (el padre) y
    # no genera una orden de trabajo propia.
    reporte_padre = models.ForeignKey(
        'self', on_delete=models.PROTECT, null=True, blank=True,
        related_name='adhesiones',
        help_text='Expediente original al que se adhirió este reporte duplicado.',
    )

    estado_analisis = models.CharField(
        max_length=20,
        choices=ESTADO_ANALISIS_CHOICES,
        default='PENDIENTE_ANALISIS',
        help_text='Estado del análisis por IA en el pipeline de Celery.',
    )
    codigo_error_ia = models.CharField(
        max_length=20,
        blank=True,
        default='',
        help_text='Código del último error temporal de IA (ej. 503, 429) mientras está pendiente.',
    )
    mensaje_error_ia = models.CharField(
        max_length=255,
        blank=True,
        default='',
        help_text='Aviso amigable visible en seguimiento cuando la IA presenta alta demanda.',
    )

    # Folio correlativo e inmutable (ERS-RN-03). Se genera solo, al crear el
    # reporte, a partir de su ID autoincremental: CUR-AAAA-NNNNNN.
    folio = models.CharField(
        max_length=20, unique=True, null=True, blank=True, editable=False,
        help_text='Folio único correlativo. No se puede modificar.',
    )
    # Código aleatorio que el ciudadano usa para consultar su reporte. Es
    # distinto del folio para que nadie pueda adivinar reportes ajenos
    # probando números consecutivos.
    codigo_seguimiento = models.CharField(
        max_length=9, unique=True, null=True, blank=True, editable=False,
        help_text='Código de seguimiento para el ciudadano (formato XXXX-XXXX).',
    )

    objects = ReporteQuerySet.as_manager()

    CAMPOS_INMUTABLES = ('folio', 'codigo_seguimiento')

    class Meta:
        verbose_name = 'Reporte ciudadano'
        verbose_name_plural = 'Reportes ciudadanos'
        ordering = ['-fecha']

    def save(self, *args, **kwargs):
        """
        Asigna folio correlativo y código de seguimiento al crear el reporte,
        y bloquea cualquier intento de modificarlos después (ERS-RN-03).
        """
        es_nuevo = self._state.adding

        if not es_nuevo:
            self._verificar_campos_inmutables(kwargs.get('update_fields'))
            super().save(*args, **kwargs)
            return

        if not self.codigo_seguimiento:
            self.codigo_seguimiento = self._codigo_unico()

        if self.folio:
            super().save(*args, **kwargs)
            return

        for intento in range(5):
            try:
                with _FOLIO_LOCK:
                    with transaction.atomic():
                        self.folio = self._siguiente_folio()
                        super().save(*args, **kwargs)
                return
            except (IntegrityError, OperationalError):
                if intento == 4:
                    raise
                self.pk = None
                self.folio = None

    def delete(self, *args, **kwargs):
        raise PermissionDenied(
            'Los reportes con folio no pueden eliminarse (ERS-RN-03: '
            'inmutabilidad de folio y trazabilidad).'
        )

    def _verificar_campos_inmutables(self, update_fields):
        """Compara con lo guardado en BD y rechaza cambios de folio/código."""
        campos = [
            c for c in self.CAMPOS_INMUTABLES
            if update_fields is None or c in update_fields
        ]
        if not campos:
            return
        original = type(self).objects.filter(pk=self.pk).values(*campos).first()
        if not original:
            return
        for campo in campos:
            guardado = original[campo]
            if guardado and getattr(self, campo) != guardado:
                raise ValidationError(
                    f'El campo "{campo}" es inmutable y no puede modificarse (ERS-RN-03).'
                )

    @classmethod
    def _siguiente_folio(cls, anio=None):
        """Calcula el siguiente folio correlativo CUR-AAAA-NNNNNN para el año."""
        anio = anio or timezone.localdate().year
        prefijo = f'CUR-{anio}-'
        ultimo = (
            cls.objects
            .filter(folio__startswith=prefijo)
            .order_by('-folio')
            .values_list('folio', flat=True)
            .first()
        )
        correlativo = 0
        if ultimo:
            try:
                correlativo = int(ultimo.rsplit('-', 1)[-1])
            except ValueError:
                correlativo = 0
        return f'{prefijo}{correlativo + 1:06d}'

    @classmethod
    def _codigo_unico(cls):
        """Genera un código de seguimiento que no exista todavía."""
        while True:
            codigo = generar_codigo_seguimiento()
            if not cls.objects.filter(codigo_seguimiento=codigo).exists():
                return codigo

    def __str__(self):
        return f"Registro {self.folio or self.id} - {self.direccion or 'Sin dirección'} ({self.fecha.strftime('%d/%m/%Y')})"


class AnalisisMunicipal(models.Model):
    """
    Resultado del análisis de IA (Gemini) sobre un UbicacionFotografica,
    cuando la IA determina que sí existe una falla real. Relación 1 a 1:
    cada registro tiene como máximo un análisis municipal asociado.
    """

    ESTADO_CHOICES = [
        ('POR_REALIZAR', 'Por Realizar'),
        ('EN_PROCESO', 'En Proceso'),
        ('TERMINADO', 'Terminado'),
    ]

    registro = models.OneToOneField(
        UbicacionFotografica,
        on_delete=models.CASCADE,
        related_name='analisis',
    )

    prioridad = models.CharField(max_length=50, blank=True, null=True)
    # Departamento sugerido por la IA (o elegido en clasificación manual).
    departamento_sugerido = models.ForeignKey(
        'Departamento',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='analisis_sugeridos',
    )
    sector_afectado = models.CharField(max_length=255, blank=True, null=True)

    coincide_con_descripcion = models.BooleanField(default=True)
    diagnostico_ia = models.TextField(blank=True, null=True)

    estado = models.CharField(
        max_length=20,
        choices=ESTADO_CHOICES,
        default='POR_REALIZAR',
    )
    fecha_analisis = models.DateTimeField(auto_now_add=True)

    # ── Gestión municipal (ERS-RF-06, RF-07, RF-08, RF-09) ──
    # Dirección que se hace cargo (la IA sugiere una, el funcionario decide).
    departamento_asignado = models.ForeignKey(
        'Departamento',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='analisis_asignados',
    )
    fecha_inspeccion = models.DateField(null=True, blank=True)
    # Recepción formal: al aceptar el reporte se emite el comprobante y
    # comienza el conteo de días hábiles (Ley 19.880).
    fecha_recepcion = models.DateTimeField(null=True, blank=True)
    # Cierre con evidencia fotográfica.
    fecha_cierre = models.DateTimeField(null=True, blank=True)
    foto_cierre = models.ImageField(upload_to='cierres/', null=True, blank=True)
    observaciones_cierre = models.TextField(blank=True, default='')

    # Origen y validación de la clasificación para contingencia (13.2.b) y KPI P_IA
    ORIGEN_CLASIFICACION_CHOICES = [
        ('IA', 'IA (Gemini)'),
        ('MANUAL', 'Manual'),
    ]
    origen_clasificacion = models.CharField(
        max_length=10,
        choices=ORIGEN_CLASIFICACION_CHOICES,
        default='IA',
    )
    clasificacion_validada = models.BooleanField(
        null=True,
        blank=True,
        help_text='True si el funcionario validó la clasificación IA; False si la corrigió (KPI P_IA).',
    )

    def __str__(self):
        return f"Inspección #{self.id} - Reporte #{self.registro.id} ({self.get_estado_display()})"


class ReporteFallido(models.Model):
    """
    Registro de reportes que la IA descartó (no evidencian una falla real,
    la foto es borrosa/irrelevante, o parece spam). Se guarda igualmente
    para tener trazabilidad de todo lo recibido, aunque no genere trabajo
    municipal.
    """

    MOTIVOS_DESCARTE = [
        ('SIN_DANO', 'No se detecta daño real en la vía/infraestructura'),
        ('IMAGEN_BORROSA', 'La imagen es ilegible o borrosa'),
        ('IMAGEN_IRRELEVANTE', 'La foto no corresponde a infraestructura pública'),
        ('SPAM', 'Contenido tipo prueba, spam o inadecuado'),
        ('MODERACION', 'Rechazado por moderación: lenguaje ofensivo, discriminatorio o datos personales'),
        ('DERIVACION_EXTERNA', 'Derivación externa: delito o emergencia fuera de la competencia municipal'),
        ('FUERA_COMPETENCIA', 'Fuera de la competencia municipal: el tema no corresponde a la municipalidad'),
        ('OTRO', 'Otro motivo'),
    ]

    # A qué tipo de organismo externo corresponde una derivación (ERS-RF-04).
    TIPOS_DERIVACION = [
        ('DELITO', 'Delito (Carabineros 133 / PDI 134)'),
        ('EMERGENCIA_MEDICA', 'Emergencia médica (SAMU 131)'),
        ('INCENDIO', 'Incendio (Bomberos 132)'),
        ('FAUNA_SILVESTRE', 'Fauna silvestre (SAG)'),
    ]

    # Datos recibidos del usuario
    foto = models.ImageField(
        upload_to='reportes_fallidos_fotos/',
        help_text='Foto enviada que no superó la validación.',
    )
    descripcion_ciudadano = models.TextField(
        blank=True,
        null=True,
        help_text='Descripción original enviada por el usuario.',
    )
    direccion = models.CharField(max_length=255, blank=True, null=True)
    latitud = models.FloatField(blank=True, null=True)
    longitud = models.FloatField(blank=True, null=True)

    # Resultados y motivo devueltos por la IA
    motivo_descarte = models.CharField(
        max_length=30, choices=MOTIVOS_DESCARTE, default='SIN_DANO'
    )
    analisis_ia = models.TextField(
        help_text='Explicación/Diagnóstico devuelto por la IA sobre por qué falló la validación.'
    )
    tipo_derivacion = models.CharField(
        max_length=20, choices=TIPOS_DERIVACION, blank=True, default='',
        help_text='Solo para derivaciones externas.',
    )

    # Metadatos
    fecha_descarte = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Reporte Fallido / Inválido'
        verbose_name_plural = 'Reportes Fallidos / Inválidos'
        ordering = ['-fecha_descarte']

    def __str__(self):
        return f'Reporte Fallido #{self.id} - {self.get_motivo_descarte_display()}'


class Departamento(models.Model):
    """
    Dirección municipal responsable de atender un reporte ciudadano
    (Dirección de Obras Municipales (DOM), Aseo y Ornato, Tránsito y
    Dirección de Seguridad Pública). El catálogo base se precarga con IDs
    correlativos (1 al 4) y puede editarse o ampliarse por el rol admin.
    """

    nombre = models.CharField(
        max_length=100,
        unique=True,
        verbose_name="Nombre del Departamento",
    )
    descripcion = models.TextField(
        blank=True,
        null=True,
        verbose_name="Descripción",
    )
    activo = models.BooleanField(
        default=True,
        verbose_name="Activo",
    )
    # A este correo se avisa cuando se asigna un reporte al departamento (RF-07).
    email_notificaciones = models.EmailField(
        blank=True, default='',
        verbose_name="Correo para avisos de asignación",
    )

    class Meta:
        verbose_name = "Departamento"
        verbose_name_plural = "Departamentos"
        ordering = ["id"]

    def __str__(self):
        return self.nombre


class Feriado(models.Model):
    """
    Día festivo de Chile. Junto con sábados y domingos, son días inhábiles
    y se descuentan al contar los plazos legales (ERS-RF-08, Ley 19.880).
    Se cargan con `python manage.py cargar_feriados` o desde el admin.
    """

    fecha = models.DateField(unique=True)
    nombre = models.CharField(max_length=100)

    class Meta:
        ordering = ['fecha']
        verbose_name = 'Feriado'
        verbose_name_plural = 'Feriados'

    def __str__(self):
        return f'{self.fecha:%d/%m/%Y} - {self.nombre}'


class EventoHistorial(models.Model):
    """
    Historial de auditoría de un reporte (ERS-RF-07): quién hizo qué y
    cuándo. Los eventos solo se agregan; no se editan ni se borran.
    """

    ACCIONES = [
        ('ANALISIS_IA', 'Análisis por IA'),
        ('CLASIFICACION_MANUAL', 'Clasificación manual'),
        ('VALIDACION_IA', 'Validación clasificación IA'),
        ('RECEPCION', 'Recepción formal'),
        ('ASIGNACION', 'Asignación'),
        ('CIERRE', 'Cierre con evidencia'),
        ('ADHESION', 'Adhesión de reporte'),
        ('DESVINCULACION', 'Desvinculación de adhesión'),
    ]

    registro = models.ForeignKey(
        UbicacionFotografica, on_delete=models.CASCADE, related_name='historial'
    )
    fecha = models.DateTimeField(auto_now_add=True)
    # Vacío cuando lo hace el sistema (por ejemplo, el análisis automático).
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='+',
    )
    accion = models.CharField(max_length=20, choices=ACCIONES)
    detalle = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['fecha', 'id']
        verbose_name = 'Evento de historial'
        verbose_name_plural = 'Eventos de historial'

    def __str__(self):
        return f'{self.registro_id} - {self.get_accion_display()} ({self.fecha:%d/%m/%Y %H:%M})'

    @classmethod
    def registrar(cls, registro, accion, detalle='', usuario=None):
        """Atajo para dejar constancia de una acción sobre un reporte."""
        return cls.objects.create(
            registro=registro, accion=accion, detalle=detalle, usuario=usuario
        )


class ComprobanteQuerySet(models.QuerySet):
    """Impide eliminar o alterar hashes de comprobantes oficiales en bloque."""

    def delete(self):
        raise PermissionDenied(
            'Los comprobantes oficiales emitidos no pueden eliminarse (ERS-RF-06).'
        )

    def update(self, **kwargs):
        if 'codigo_qr_hash' in kwargs:
            raise ValidationError(
                'El hash de verificación del comprobante es inmutable (ERS-RF-06).'
            )
        return super().update(**kwargs)


class ComprobantePDF(models.Model):
    """
    Registro persistente del Comprobante de Recepción Digital en PDF (ERS-RF-06),
    con hash SHA-256 único para verificación pública mediante código QR y
    timestamp de emisión conforme a la Ley 19.880 y Ley 21.180.
    """

    registro = models.OneToOneField(
        UbicacionFotografica,
        on_delete=models.PROTECT,
        related_name='comprobante',
    )
    codigo_qr_hash = models.CharField(
        max_length=64,
        unique=True,
        editable=False,
        help_text='Hash SHA-256 único para verificar la autenticidad del comprobante.',
    )
    archivo_pdf = models.FileField(
        upload_to='comprobantes/',
        blank=True,
        null=True,
        help_text='Copia del PDF emitido al momento de la recepción formal.',
    )
    timestamp_emision = models.DateTimeField(auto_now_add=True)

    objects = ComprobanteQuerySet.as_manager()

    class Meta:
        ordering = ['-timestamp_emision']
        verbose_name = 'Comprobante PDF'
        verbose_name_plural = 'Comprobantes PDF'

    @staticmethod
    def generar_hash(folio, codigo_seguimiento, fecha_recepcion):
        """Genera un hash SHA-256 determinista a partir de los datos del comprobante."""
        recepcion_iso = fecha_recepcion.isoformat() if fecha_recepcion else ''
        semilla = f'{folio}|{codigo_seguimiento}|{recepcion_iso}'
        return hashlib.sha256(semilla.encode('utf-8')).hexdigest()

    def save(self, *args, **kwargs):
        if not self._state.adding:
            original = (
                type(self).objects.filter(pk=self.pk)
                .values_list('codigo_qr_hash', flat=True)
                .first()
            )
            if original and self.codigo_qr_hash != original:
                raise ValidationError(
                    'El hash de verificación del comprobante es inmutable (ERS-RF-06).'
                )
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionDenied(
            'Los comprobantes oficiales emitidos no pueden eliminarse (ERS-RF-06).'
        )

    def __str__(self):
        return f'Comprobante {self.registro.folio} ({self.codigo_qr_hash[:12]}...)'


class PerfilUsuario(models.Model):
    """
    Rol y datos complementarios de cada usuario para control de acceso RBAC
    (ERS-RNF-03): admin, staff o ciudadano.
    """

    ROL_CHOICES = [
        ('ciudadano', 'Ciudadano'),
        ('staff', 'Funcionario (staff)'),
        ('admin', 'Administrador'),
    ]

    usuario = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='perfil',
    )
    rol = models.CharField(
        max_length=20,
        choices=ROL_CHOICES,
        default='ciudadano',
    )
    rut = models.CharField(max_length=15, blank=True, default='')
    telefono = models.CharField(max_length=20, blank=True, default='')

    class Meta:
        verbose_name = 'Perfil de usuario'
        verbose_name_plural = 'Perfiles de usuario'

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        UserModel = get_user_model()
        # Solo 'admin' accede a Django Admin (is_staff/is_superuser);
        # 'staff' opera únicamente el dashboard y la API operativa.
        es_admin = self.rol == 'admin'
        UserModel.objects.filter(pk=self.usuario_id).update(
            is_staff=es_admin,
            is_superuser=es_admin,
        )

    def __str__(self):
        return f'{self.usuario} ({self.get_rol_display()})'


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def crear_perfil_usuario_automatico(sender, instance, created, **kwargs):
    """Crea automáticamente el PerfilUsuario al registrar una cuenta nueva."""
    if not created:
        return
    if instance.is_superuser:
        rol = 'admin'
    elif instance.is_staff:
        rol = 'staff'
    else:
        rol = 'ciudadano'
    PerfilUsuario.objects.get_or_create(usuario=instance, defaults={'rol': rol})
