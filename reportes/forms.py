"""
Formularios Django de entrada ciudadana y gestión operativa municipal.

Incluye validaciones de formato/peso de imagen JPG/PNG, saneamiento de texto,
geofencing comunal de Curicó y formularios de clasificación manual, asignación
a cuadrilla y cierre con evidencia fotográfica para funcionarios `staff`.
"""

import os

from django import forms
from django.utils import timezone
from PIL import Image, UnidentifiedImageError

from .geo import coordenadas_validas, punto_en_curico
from .models import Departamento, UbicacionFotografica
from .privacidad import anonimizar_archivo_imagen

EXTENSIONES_IMAGEN_PERMITIDAS = ('.jpg', '.jpeg', '.png')
FORMATOS_IMAGEN_PERMITIDOS = ('JPEG', 'MPO', 'PNG')
TAMANO_MAXIMO_IMAGEN = 8 * 1024 * 1024  # 8 MB


def validar_imagen_jpg_png(archivo, tamano_maximo=TAMANO_MAXIMO_IMAGEN):
    """
    Valida que el archivo subido sea una imagen real en formato JPG o PNG
    y no supere el tamaño máximo permitido (ERS-RF-01, ERS-RF-09).
    """
    if not archivo:
        return archivo

    if getattr(archivo, 'size', 0) > tamano_maximo:
        mb = tamano_maximo // (1024 * 1024)
        raise forms.ValidationError(
            f'La imagen supera el tamaño máximo permitido de {mb} MB.'
        )

    extension = os.path.splitext(getattr(archivo, 'name', '') or '')[1].lower()
    if extension not in EXTENSIONES_IMAGEN_PERMITIDAS:
        raise forms.ValidationError(
            'Formato de imagen no permitido. Solo se aceptan archivos JPG o PNG.'
        )

    posicion = archivo.tell() if hasattr(archivo, 'tell') else None
    try:
        if hasattr(archivo, 'seek'):
            archivo.seek(0)
        with Image.open(archivo) as img:
            formato = (img.format or '').upper()
            img.verify()
        if formato not in FORMATOS_IMAGEN_PERMITIDOS:
            raise forms.ValidationError(
                f'Formato de imagen no permitido ({formato}). Solo se aceptan imágenes JPG o PNG.'
            )
    except forms.ValidationError:
        raise
    except (UnidentifiedImageError, OSError, ValueError):
        raise forms.ValidationError(
            'El archivo no es una imagen JPG o PNG válida.'
        )
    finally:
        if posicion is not None and hasattr(archivo, 'seek'):
            archivo.seek(posicion)

    return archivo


class UbicacionFotograficaForm(forms.ModelForm):
    """
    Formulario de carga de un nuevo reporte ciudadano.

    Los campos 'latitud' y 'longitud' se muestran como readonly porque
    se espera que se completen automáticamente por JavaScript (geolocalización
    del navegador) en la plantilla 'subir.html', no que el usuario los
    escriba a mano.
    """

    class Meta:
        model = UbicacionFotografica
        fields = ['imagen', 'latitud', 'longitud', 'direccion', 'descripcion', 'email_contacto']
        widgets = {
            'imagen': forms.ClearableFileInput(
                attrs={
                    'class': 'form-control',
                    'accept': 'image/jpeg,image/png,.jpg,.jpeg,.png',
                }
            ),
            'latitud': forms.NumberInput(
                attrs={
                    'class': 'form-control',
                    'step': 'any',
                    'id': 'id_latitud',
                    'readonly': 'readonly',
                }
            ),
            'longitud': forms.NumberInput(
                attrs={
                    'class': 'form-control',
                    'step': 'any',
                    'id': 'id_longitud',
                    'readonly': 'readonly',
                }
            ),
            'direccion': forms.TextInput(
                attrs={
                    'class': 'form-control',
                    'id': 'id_direccion',
                    'placeholder': 'Obteniendo dirección por GPS...',
                }
            ),
            'email_contacto': forms.EmailInput(
                attrs={'class': 'form-control', 'placeholder': 'tucorreo@ejemplo.cl'}
            ),
            'descripcion': forms.Textarea(
                attrs={
                    'class': 'form-control',
                    'rows': 3,
                    'placeholder': 'Descripción o detalles del lugar...',
                }
            ),
        }

    def clean_imagen(self):
        return validar_imagen_jpg_png(self.cleaned_data.get('imagen'))

    def clean(self):
        """
        Validaciones que dependen de las coordenadas:
        - que sean coordenadas reales del planeta, y
        - geofencing comunal (ERS-RN-02): el punto debe estar en Curicó.

        Se lanzan como errores "generales" del formulario para que
        subir.html los muestre en el cuadro rojo superior.
        """
        datos = super().clean()
        latitud = datos.get('latitud')
        longitud = datos.get('longitud')

        # Si faltan, los errores de "campo obligatorio" ya los registró Django.
        if latitud is None or longitud is None:
            return datos

        if not coordenadas_validas(latitud, longitud):
            raise forms.ValidationError('Las coordenadas GPS recibidas no son válidas.')

        if not punto_en_curico(latitud, longitud):
            raise forms.ValidationError(
                'Tu ubicación está fuera de la comuna de Curicó. Este sistema '
                'solo recibe reportes de infraestructura dentro de la comuna.'
            )
        return datos

    def save(self, commit=True):
        """
        Anonimiza la fotografía (elimina EXIF/GPS y censura rostros/patentes)
        inmediatamente antes de persistirla en almacenamiento o enviarla a IA.
        """
        instancia = super().save(commit=False)
        imagen_subida = self.cleaned_data.get('imagen')
        if imagen_subida and 'imagen' in self.changed_data:
            instancia.imagen = anonimizar_archivo_imagen(imagen_subida)
        if commit:
            instancia.save()
            self.save_m2m()
        return instancia


class AsignacionForm(forms.Form):
    """Asignación de un reporte a una dirección municipal (ERS-RF-07)."""

    departamento = forms.ModelChoiceField(
        queryset=Departamento.objects.filter(activo=True).order_by('id'),
        label='Dirección / departamento a cargo',
        empty_label='Selecciona un departamento',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    fecha_inspeccion = forms.DateField(
        label='Fecha programada de inspección',
        widget=forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}, format='%Y-%m-%d'),
    )

    def clean_fecha_inspeccion(self):
        fecha = self.cleaned_data['fecha_inspeccion']
        if fecha < timezone.localdate():
            raise forms.ValidationError('La fecha de inspección no puede estar en el pasado.')
        return fecha


class CierreForm(forms.Form):
    """Cierre del expediente con fotografía de evidencia (ERS-RF-09)."""

    TAMANO_MAXIMO = TAMANO_MAXIMO_IMAGEN

    foto_cierre = forms.ImageField(
        label='Fotografía del trabajo terminado',
        widget=forms.FileInput(
            attrs={
                'class': 'form-control',
                'accept': 'image/jpeg,image/png,.jpg,.jpeg,.png',
            }
        ),
    )
    observaciones = forms.CharField(
        label='Observaciones finales',
        required=False,
        widget=forms.Textarea(attrs={
            'class': 'form-control', 'rows': 3,
            'placeholder': 'Qué se hizo para resolver el problema...',
        }),
    )

    def clean_foto_cierre(self):
        return validar_imagen_jpg_png(
            self.cleaned_data['foto_cierre'],
            tamano_maximo=self.TAMANO_MAXIMO,
        )


class ClasificacionManualForm(forms.Form):
    """Clasificación manual de respaldo cuando Gemini no está disponible (13.2.b, RF-07)."""

    PRIORIDAD_CHOICES = [
        ('Crítica', 'Crítica'),
        ('Alta', 'Alta'),
        ('Media', 'Media'),
        ('Baja', 'Baja'),
    ]

    departamento = forms.ModelChoiceField(
        queryset=Departamento.objects.filter(activo=True).order_by('id'),
        label='Departamento / área responsable',
        empty_label='Selecciona un departamento',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    prioridad = forms.ChoiceField(
        choices=PRIORIDAD_CHOICES,
        initial='Media',
        label='Nivel de urgencia',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    sector_afectado = forms.CharField(
        max_length=255,
        label='Sector / elemento afectado',
        widget=forms.TextInput(
            attrs={'class': 'form-control', 'placeholder': 'Ej. Calzada vehicular, luminaria, acera...'}
        ),
    )
    diagnostico = forms.CharField(
        required=False,
        label='Resumen técnico del funcionario',
        widget=forms.Textarea(
            attrs={
                'class': 'form-control',
                'rows': 3,
                'placeholder': 'Descripción breve del problema observado...',
            }
        ),
    )
