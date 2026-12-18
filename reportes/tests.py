"""
Suite de pruebas automatizadas de `reportes`.

Cubre el flujo ciudadano completo, RBAC (ciudadano/staff/admin), privacidad de
folio interno, comprobante PDF/QR, deduplicación, geocerca, SLA con feriados,
anonimización de imágenes, notificaciones HTML/SMTP, API DRF y cloud readiness.
"""

from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
import json
import math
from pathlib import Path
import shutil
import tempfile
from unittest.mock import patch

from django.conf import settings
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import IntegrityError, connection
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
import numpy as np
from PIL import Image, ImageDraw

from .deduplicacion import buscar_reporte_padre, similitud_semantica, similitud_visual_imagenes
from .forms import AsignacionForm, CierreForm, TAMANO_MAXIMO_IMAGEN, UbicacionFotograficaForm
from .geo import coordenadas_validas, distancia_metros, punto_en_curico
from . import models as reportes_models
from .models import (
    AnalisisMunicipal,
    ComprobantePDF,
    Departamento,
    EventoHistorial,
    Feriado,
    PerfilUsuario,
    ReporteFallido,
    UbicacionFotografica,
)
from .notificaciones import enviar_correo_asignacion, enviar_correo_cierre
from .permisos import obtener_rol_usuario
from .plazos import CalendarioHabil, calcular_semaforo
from .privacidad import (
    anonimizar_archivo_imagen,
    anonimizar_imagen_bytes,
    difuminar_regiones,
)
from .services import (
    GeminiSchemaError,
    RESPUESTA_BLOQUEADA,
    construir_prompt_gemini,
    parsear_respuesta_gemini,
)
from .tasks import calcular_backoff_segundos, tarea_analizar_registro_gemini
from .utils import generar_codigo_seguimiento, normalizar_codigo

TEMP_MEDIA_ROOT = tempfile.mkdtemp(prefix='georeportes_test_media_')


def _bytes_imagen(formato='JPEG', ancho=120, alto=90, color=(80, 110, 150), exif=None):
    """Genera los bytes de una imagen sintética en memoria para pruebas."""
    img = Image.new('RGB', (ancho, alto), color=color)
    buf = BytesIO()
    kwargs = {'format': formato}
    if exif is not None and formato == 'JPEG':
        kwargs['exif'] = exif
    img.save(buf, **kwargs)
    return buf.getvalue()


def _archivo_imagen(nombre='bache.jpg', formato='JPEG', ancho=120, alto=90, exif=None):
    """Construye un `SimpleUploadedFile` con una imagen sintética válida."""
    content_type = 'image/png' if formato == 'PNG' else 'image/jpeg'
    return SimpleUploadedFile(
        nombre,
        _bytes_imagen(formato=formato, ancho=ancho, alto=alto, exif=exif),
        content_type=content_type,
    )


def _offset_lat_metros(lat_base, metros):
    """Retorna una latitud desplazada exactamente `metros` al norte."""
    delta_deg = metros / (6_371_000 * math.pi / 180)
    return round(float(lat_base) + delta_deg, 6)


def _crear_reporte(**kwargs):
    """Crea una instancia de `UbicacionFotografica` con valores válidos en Curicó."""
    defaults = {
        'imagen': _archivo_imagen(),
        'latitud': Decimal('-34.985400'),
        'longitud': Decimal('-71.239400'),
        'direccion': 'Av. Manso de Velasco 500, Curicó',
        'descripcion': 'Luminaria apagada en esquina',
    }
    defaults.update(kwargs)
    return UbicacionFotografica.objects.create(**defaults)


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT)
class DiasHabilesYSemaforoTests(TestCase):
    """Pruebas unitarias UT-01 a UT-07: cómputo de días hábiles y semáforo (RF-08, ERS-RN-01)."""

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEMP_MEDIA_ROOT, ignore_errors=True)

    def _evaluar_rango(self, ingreso, corte, festivos=()):
        calendario = CalendarioHabil(festivos=festivos)
        reg = _crear_reporte()
        tz = timezone.get_current_timezone()
        recepcion = timezone.make_aware(
            timezone.datetime(ingreso.year, ingreso.month, ingreso.day, 10, 0), tz
        )
        analisis = AnalisisMunicipal.objects.create(
            registro=reg,
            prioridad='Media',
            fecha_recepcion=recepcion,
        )
        semaforo = calcular_semaforo(analisis, calendario, hoy=corte)
        return semaforo

    def test_ut01_semana_completa_sin_feriados(self):
        sem = self._evaluar_rango(date(2026, 11, 9), date(2026, 11, 13))
        self.assertEqual(sem['dias'], 4)
        self.assertEqual(sem['color'], 'Verde')

    def test_ut02_limite_verde_amarillo(self):
        sem = self._evaluar_rango(date(2026, 11, 9), date(2026, 11, 16))
        self.assertEqual(sem['dias'], 5)
        self.assertEqual(sem['color'], 'Amarillo')

    def test_ut03_ultimo_dia_amarillo(self):
        sem = self._evaluar_rango(date(2026, 11, 9), date(2026, 11, 19))
        self.assertEqual(sem['dias'], 8)
        self.assertEqual(sem['color'], 'Amarillo')

    def test_ut04_limite_amarillo_rojo(self):
        sem = self._evaluar_rango(date(2026, 11, 9), date(2026, 11, 20))
        self.assertEqual(sem['dias'], 9)
        self.assertEqual(sem['color'], 'Rojo')

    def test_ut05_fin_de_semana_no_cuenta(self):
        sem = self._evaluar_rango(date(2026, 11, 13), date(2026, 11, 15))
        self.assertEqual(sem['dias'], 0)
        self.assertEqual(sem['color'], 'Verde')

    def test_ut06_feriado_fiestas_patrias(self):
        sem = self._evaluar_rango(
            date(2026, 9, 17),
            date(2026, 9, 21),
            festivos=[date(2026, 9, 18), date(2026, 9, 19)],
        )
        self.assertEqual(sem['dias'], 1)
        self.assertEqual(sem['color'], 'Verde')

    def test_ut07_mismo_dia_de_ingreso(self):
        cal = CalendarioHabil()
        self.assertEqual(cal.dias_habiles_transcurridos(date(2026, 11, 9), date(2026, 11, 9)), 0)
        sem = self._evaluar_rango(date(2026, 11, 9), date(2026, 11, 9))
        self.assertEqual(sem['dias'], 0)

    def test_semaforo_cerrado_usa_fecha_cierre(self):
        cal = CalendarioHabil()
        reg = _crear_reporte()
        tz = timezone.get_current_timezone()
        recepcion = timezone.make_aware(timezone.datetime(2026, 11, 9, 10, 0), tz)
        cierre = timezone.make_aware(timezone.datetime(2026, 11, 11, 15, 0), tz)
        analisis = AnalisisMunicipal.objects.create(
            registro=reg,
            estado='TERMINADO',
            fecha_recepcion=recepcion,
            fecha_cierre=cierre,
        )
        sem = calcular_semaforo(analisis, cal, hoy=date(2026, 12, 1))
        self.assertTrue(sem['cerrado'])
        self.assertEqual(sem['dias'], 2)
        self.assertEqual(sem['color'], 'Verde')


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT, GEOFENCING_ACTIVO=True)
class GeofencingYValidacionFormularioTests(TestCase):
    """Pruebas unitarias UT-08 a UT-13 y RF-01 (solo JPG/PNG)."""

    def _post_form(self, lat, lon, archivo=None):
        data = {
            'latitud': lat if lat is not None else '',
            'longitud': lon if lon is not None else '',
            'direccion': 'Curicó',
            'descripcion': 'Bache en calzada',
        }
        files = {'imagen': archivo or _archivo_imagen()}
        return UbicacionFotograficaForm(data=data, files=files)

    def test_ut08_punto_dentro_de_curico(self):
        self.assertTrue(punto_en_curico(-34.9852, -71.2394))
        form = self._post_form('-34.9852', '-71.2394')
        self.assertTrue(form.is_valid(), form.errors)

    def test_ut09_punto_fuera_talca(self):
        self.assertFalse(punto_en_curico(-35.4264, -71.6554))
        form = self._post_form('-35.4264', '-71.6554')
        self.assertFalse(form.is_valid())
        self.assertIn('fuera de la comuna de Curicó', ' '.join(form.non_field_errors()))

    def test_ut10_punto_lejano_santiago(self):
        self.assertFalse(punto_en_curico(-33.4489, -70.6693))
        form = self._post_form('-33.4489', '-70.6693')
        self.assertFalse(form.is_valid())

    def test_ut11_punto_en_borde_del_poligono(self):
        v0 = settings.GEOFENCING_POLIGONO[0]
        v1 = settings.GEOFENCING_POLIGONO[1]
        medio_borde = ((v0[0] + v1[0]) / 2, (v0[1] + v1[1]) / 2)

        self.assertTrue(punto_en_curico(v0[0], v0[1]))
        self.assertTrue(punto_en_curico(medio_borde[0], medio_borde[1]))
        form = self._post_form(f'{v0[0]:.6f}', f'{v0[1]:.6f}')
        self.assertTrue(form.is_valid(), form.errors)

    def test_rn02_poligono_incluye_localidades_curico_y_excluye_vecinas(self):
        dentro = [
            (-34.941, -71.229),  # Sarmiento
            (-34.985, -71.285),  # Tutuquén
            (-34.996, -71.163),  # Zapallar
            (-35.060, -71.158),  # Los Niches
            (-35.165, -71.095),  # Upeo
            (-35.190, -70.980),  # Potrero Grande
        ]
        fuera = [
            (-35.114, -71.282),  # Molina
            (-34.870, -71.162),  # Teno
            (-34.960, -71.127),  # Romeral
            (-34.926, -71.318),  # Rauco
            (-35.002, -71.384),  # Sagrada Familia
        ]
        for lat, lon in dentro:
            self.assertTrue(punto_en_curico(lat, lon), f'Debía aceptar ({lat}, {lon})')
        for lat, lon in fuera:
            self.assertFalse(punto_en_curico(lat, lon), f'Debía rechazar ({lat}, {lon})')

    def test_ut12_coordenadas_invalidas_no_consultan_poligono(self):
        self.assertFalse(coordenadas_validas(95.0, -71.2394))
        with patch('reportes.forms.punto_en_curico') as mock_poligono:
            form = self._post_form('95.0', '-71.2394')
            self.assertFalse(form.is_valid())
            mock_poligono.assert_not_called()

    def test_ut13_coordenadas_ausentes(self):
        form = self._post_form(None, None)
        self.assertFalse(form.is_valid())
        self.assertIn('latitud', form.errors)
        self.assertIn('longitud', form.errors)

    def test_rf01_acepta_jpg_y_png(self):
        form_jpg = self._post_form('-34.9852', '-71.2394', _archivo_imagen('ok.jpg', 'JPEG'))
        form_png = self._post_form('-34.9852', '-71.2394', _archivo_imagen('ok.png', 'PNG'))
        self.assertTrue(form_jpg.is_valid(), form_jpg.errors)
        self.assertTrue(form_png.is_valid(), form_png.errors)

    def test_rf01_rechaza_formatos_distintos_de_jpg_y_png(self):
        gif_file = _archivo_imagen('anim.gif', 'GIF')
        webp_file = _archivo_imagen('foto.webp', 'WEBP')
        texto_disfrazado = SimpleUploadedFile('falso.jpg', b'no es imagen', content_type='image/jpeg')

        for archivo in (gif_file, webp_file, texto_disfrazado):
            form = self._post_form('-34.9852', '-71.2394', archivo)
            self.assertFalse(form.is_valid())
            self.assertIn('imagen', form.errors)

    def test_cierre_form_rechaza_formato_no_jpg_png(self):
        form = CierreForm(
            data={'observaciones': 'Listo'},
            files={'foto_cierre': _archivo_imagen('cierre.gif', 'GIF')},
        )
        self.assertFalse(form.is_valid())
        self.assertIn('foto_cierre', form.errors)

    def test_rf01_rechaza_imagenes_mayores_a_8mb(self):
        archivo = _archivo_imagen('pesada.jpg', 'JPEG')
        archivo.size = TAMANO_MAXIMO_IMAGEN + 1

        form_subir = self._post_form('-34.9852', '-71.2394', archivo)
        self.assertFalse(form_subir.is_valid())
        self.assertIn('imagen', form_subir.errors)

        archivo_cierre = _archivo_imagen('cierre_pesado.png', 'PNG')
        archivo_cierre.size = TAMANO_MAXIMO_IMAGEN + 1
        form_cierre = CierreForm(
            data={'observaciones': 'Listo'},
            files={'foto_cierre': archivo_cierre},
        )
        self.assertFalse(form_cierre.is_valid())
        self.assertIn('foto_cierre', form_cierre.errors)


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT)
class DeduplicacionEspacialTests(TestCase):
    """Pruebas unitarias UT-14 a UT-18: deduplicación espacial (RF-05)."""

    def setUp(self):
        self.dom = Departamento.objects.get(nombre='Dirección de Obras Municipales (DOM)')
        self.aseo = Departamento.objects.get(nombre='Aseo y Ornato')

    def _crear_padre(self, depto, estado='POR_REALIZAR', lat=-34.985400, lon=-71.239400):
        reg = _crear_reporte(latitud=Decimal(str(lat)), longitud=Decimal(str(lon)))
        hace_un_rato = timezone.now() - timedelta(minutes=15)
        UbicacionFotografica.objects.filter(pk=reg.pk).update(fecha=hace_un_rato)
        reg.refresh_from_db()
        AnalisisMunicipal.objects.create(
            registro=reg,
            prioridad='Alta',
            departamento_sugerido=depto,
            sector_afectado='Poste',
            estado=estado,
        )
        return reg

    def test_ut14_misma_categoria_a_10m_agrupa_como_hijo(self):
        padre = self._crear_padre(self.dom)
        lat_b = _offset_lat_metros(padre.latitud, 10)
        hijo = _crear_reporte(latitud=Decimal(str(lat_b)), longitud=padre.longitud)

        encontrado, dist = buscar_reporte_padre(hijo, self.dom)
        self.assertEqual(encontrado, padre)
        self.assertLessEqual(dist, 30)

    def test_ut15_justo_en_radio_30m_es_inclusivo(self):
        padre = self._crear_padre(self.dom)
        lat_borde = Decimal('-34.985131')  # ~29.91 m al norte de -34.985400
        hijo = _crear_reporte(latitud=lat_borde, longitud=padre.longitud)
        dist_real = distancia_metros(padre.latitud, padre.longitud, hijo.latitud, hijo.longitud)

        with override_settings(DEDUPLICACION_RADIO_METROS=dist_real):
            encontrado, dist = buscar_reporte_padre(hijo, self.dom)
        self.assertEqual(encontrado, padre)
        self.assertAlmostEqual(dist, dist_real, places=6)

    def test_ut16_fuera_del_radio_80m_separados(self):
        padre = self._crear_padre(self.dom)
        lat_80 = _offset_lat_metros(padre.latitud, 80)
        otro = _crear_reporte(latitud=Decimal(str(lat_80)), longitud=padre.longitud)

        encontrado, _ = buscar_reporte_padre(otro, self.dom)
        self.assertIsNone(encontrado)

    def test_ut17_misma_ubicacion_otra_categoria_separados(self):
        self._crear_padre(self.dom)
        lat_5 = _offset_lat_metros(-34.9854, 5)
        otro = _crear_reporte(latitud=Decimal(str(lat_5)), longitud=Decimal('-71.239400'))

        encontrado, _ = buscar_reporte_padre(otro, self.aseo)
        self.assertIsNone(encontrado)

    def test_ut18_padre_cerrado_crea_expediente_nuevo(self):
        padre = self._crear_padre(self.dom, estado='TERMINADO')
        lat_10 = _offset_lat_metros(padre.latitud, 10)
        nuevo = _crear_reporte(latitud=Decimal(str(lat_10)), longitud=padre.longitud)

        encontrado, _ = buscar_reporte_padre(nuevo, self.dom)
        self.assertIsNone(encontrado)

    def test_rf05_similitud_semantica_agrupa_iguales_y_separa_distintos(self):
        self.assertGreater(
            similitud_semantica('Poste con luminaria apagada en esquina', 'Luminaria apagada en el poste'),
            0.25,
        )
        self.assertLess(
            similitud_semantica('Luminaria apagada en esquina', 'Cable eléctrico cortado en altura'),
            0.15,
        )

        padre = _crear_reporte(descripcion='Luminaria apagada en esquina')
        hace_un_rato = timezone.now() - timedelta(minutes=10)
        UbicacionFotografica.objects.filter(pk=padre.pk).update(fecha=hace_un_rato)
        padre.refresh_from_db()
        AnalisisMunicipal.objects.create(
            registro=padre,
            prioridad='Media',
            departamento_sugerido=self.dom,
            sector_afectado='Poste de luz',
            diagnostico_ia='Luminaria apagada en esquina',
        )

        lat_10 = _offset_lat_metros(padre.latitud, 10)
        similar = _crear_reporte(
            latitud=Decimal(str(lat_10)),
            longitud=padre.longitud,
            descripcion='Foco de luminaria apagado en la esquina',
        )
        distinto = _crear_reporte(
            latitud=Decimal(str(lat_10)),
            longitud=padre.longitud,
            descripcion='Cable eléctrico cortado caído sobre reja',
        )

        self.assertEqual(buscar_reporte_padre(similar, self.dom)[0], padre)
        self.assertIsNone(buscar_reporte_padre(distinto, self.dom)[0])

    def test_rf05_reportes_simultaneos_no_crean_dos_padres(self):
        r1 = _crear_reporte(descripcion='Luminaria apagada en plaza')
        r2 = _crear_reporte(descripcion='Luminaria apagada en la plaza')
        mismo_instante = timezone.now()
        UbicacionFotografica.objects.filter(pk__in=[r1.pk, r2.pk]).update(fecha=mismo_instante)

        payload = json.dumps({
            'categoria': 'Luminarias',
            'pertinencia_municipal': True,
            'nivel_urgencia': 'Alta',
            'resumen': 'Luminaria apagada en plaza',
        })
        with patch('reportes.tasks.analizar_registro_con_gemini', return_value=payload):
            tarea_analizar_registro_gemini.apply(args=[r1.pk])
            tarea_analizar_registro_gemini.apply(args=[r2.pk])

        r1.refresh_from_db()
        r2.refresh_from_db()
        self.assertEqual(AnalisisMunicipal.objects.filter(registro__in=[r1, r2]).count(), 1)
        self.assertIsNone(r1.reporte_padre)
        self.assertEqual(r2.reporte_padre, r1)

    @staticmethod
    def _escena_texturizada(variante='a'):
        img = Image.new('RGB', (240, 180), color=(30, 40, 60) if variante == 'a' else (180, 70, 30))
        draw = ImageDraw.Draw(img)
        if variante == 'a':
            for x in range(10, 230, 24):
                draw.rectangle([x, 15, x + 12, 165], fill=(60, 140, 220))
            for y in range(20, 160, 35):
                draw.ellipse([30, y, 60, y + 25], fill=(240, 240, 240))
            draw.polygon([(120, 20), (210, 90), (150, 160)], fill=(40, 200, 120))
        else:
            for y in range(0, 180, 20):
                for x in range(0, 240, 30):
                    if ((x // 30) + (y // 20)) % 2 == 0:
                        draw.rectangle([x, y, x + 28, y + 18], fill=(245, 210, 50))
            draw.line([(0, 0), (240, 180)], fill=(20, 20, 20), width=8)
            draw.line([(0, 180), (240, 0)], fill=(255, 255, 255), width=6)
        return img

    def test_rf05_imagenes_distintas_mismo_lugar_y_tema_no_se_adhieren(self):
        img_a = self._escena_texturizada('a')
        img_b = self._escena_texturizada('b')
        buf_a, buf_b = BytesIO(), BytesIO()
        img_a.save(buf_a, format='JPEG', quality=90)
        img_b.save(buf_b, format='JPEG', quality=90)

        sim = similitud_visual_imagenes(buf_a.getvalue(), buf_b.getvalue())
        self.assertIsNotNone(sim)
        self.assertLess(sim, 0.55)

        padre = _crear_reporte(
            imagen=SimpleUploadedFile('a.jpg', buf_a.getvalue(), content_type='image/jpeg'),
            descripcion='Luminaria apagada en esquina',
        )
        UbicacionFotografica.objects.filter(pk=padre.pk).update(
            fecha=timezone.now() - timedelta(minutes=10)
        )
        padre.refresh_from_db()
        AnalisisMunicipal.objects.create(
            registro=padre,
            prioridad='Alta',
            departamento_sugerido=self.dom,
            sector_afectado='Poste de luz',
            diagnostico_ia='Luminaria apagada en esquina',
        )

        otro = _crear_reporte(
            imagen=SimpleUploadedFile('b.jpg', buf_b.getvalue(), content_type='image/jpeg'),
            latitud=padre.latitud,
            longitud=padre.longitud,
            descripcion='Luminaria apagada en esquina',
        )
        encontrado, _ = buscar_reporte_padre(otro, self.dom)
        self.assertIsNone(encontrado)

    def test_rf05_misma_imagen_con_variacion_leve_si_se_adhiere(self):
        img_a = self._escena_texturizada('a')
        w, h = img_a.size
        recorte = img_a.crop((6, 4, w - 6, h - 4)).resize((w, h), Image.Resampling.LANCZOS)
        arr_var = np.clip(np.asarray(recorte, dtype=np.int16) + 10, 0, 255).astype(np.uint8)
        img_var = Image.fromarray(arr_var)

        buf_a, buf_v = BytesIO(), BytesIO()
        img_a.save(buf_a, format='JPEG', quality=92)
        img_var.save(buf_v, format='JPEG', quality=82)

        sim = similitud_visual_imagenes(buf_a.getvalue(), buf_v.getvalue())
        self.assertIsNotNone(sim)
        self.assertGreaterEqual(sim, 0.55)

        padre = _crear_reporte(
            imagen=SimpleUploadedFile('a1.jpg', buf_a.getvalue(), content_type='image/jpeg'),
            descripcion='Luminaria apagada en esquina',
        )
        UbicacionFotografica.objects.filter(pk=padre.pk).update(
            fecha=timezone.now() - timedelta(minutes=10)
        )
        padre.refresh_from_db()
        AnalisisMunicipal.objects.create(
            registro=padre,
            prioridad='Alta',
            departamento_sugerido=self.dom,
            sector_afectado='Poste de luz',
            diagnostico_ia='Luminaria apagada en esquina',
        )

        similar = _crear_reporte(
            imagen=SimpleUploadedFile('a2.jpg', buf_v.getvalue(), content_type='image/jpeg'),
            latitud=Decimal(str(_offset_lat_metros(padre.latitud, 10))),
            longitud=padre.longitud,
            descripcion='Luminaria apagada en esquina',
        )
        encontrado, _ = buscar_reporte_padre(similar, self.dom)
        self.assertEqual(encontrado, padre)


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT)
class GeneracionEInmutabilidadFolioTests(TestCase):
    """Pruebas unitarias UT-19 a UT-22: generación e inmutabilidad de folio (RF-06, ERS-RN-03)."""

    def test_ut19_primer_folio_anio_2026(self):
        self.assertEqual(UbicacionFotografica.objects.count(), 0)
        with patch('reportes.models.timezone.localdate', return_value=date(2026, 11, 27)):
            reg = _crear_reporte()
        self.assertEqual(reg.folio, 'CUR-2026-000001')

    def test_ut20_folio_correlativo_siguiente_al_41(self):
        with patch('reportes.models.timezone.localdate', return_value=date(2026, 11, 27)):
            _crear_reporte(folio='CUR-2026-000041')
            siguiente = _crear_reporte()
        self.assertEqual(siguiente.folio, 'CUR-2026-000042')

    def test_ut21_unicidad_100_folios_en_secuencia(self):
        with patch('reportes.models.timezone.localdate', return_value=date(2026, 11, 27)):
            folios = [_crear_reporte().folio for _ in range(100)]
        self.assertEqual(len(set(folios)), 100)
        self.assertEqual(folios[0], 'CUR-2026-000001')
        self.assertEqual(folios[-1], 'CUR-2026-000100')

    def test_ut22_inmutabilidad_en_orm_queryset_y_bd(self):
        reg = _crear_reporte()
        folio_original = reg.folio

        # 1. Intento vía save()
        reg.folio = 'CUR-2026-999999'
        with self.assertRaises(ValidationError):
            reg.save()
        reg.refresh_from_db()
        self.assertEqual(reg.folio, folio_original)

        # 2. Intento vía QuerySet.update()
        with self.assertRaises(ValidationError):
            UbicacionFotografica.objects.filter(pk=reg.pk).update(folio='CUR-2026-999999')
        reg.refresh_from_db()
        self.assertEqual(reg.folio, folio_original)

        # 3. Intento directo a nivel de base de datos (trigger SQL)
        with connection.cursor() as cursor:
            with self.assertRaises(IntegrityError):
                cursor.execute(
                    'UPDATE reportes_ubicacionfotografica SET folio = %s WHERE id = %s',
                    ['CUR-2026-999999', reg.pk],
                )
        reg.refresh_from_db()
        self.assertEqual(reg.folio, folio_original)

        # 4. Eliminación bloqueada en ORM y BD
        with self.assertRaises(PermissionDenied):
            reg.delete()
        with self.assertRaises(PermissionDenied):
            UbicacionFotografica.objects.filter(pk=reg.pk).delete()
        with connection.cursor() as cursor:
            with self.assertRaises(IntegrityError):
                cursor.execute(
                    'DELETE FROM reportes_ubicacionfotografica WHERE id = %s',
                    [reg.pk],
                )
        self.assertTrue(UbicacionFotografica.objects.filter(pk=reg.pk).exists())


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT)
class ParseoGeminiYReintentosTests(TestCase):
    """Pruebas unitarias UT-23 a UT-28 y ERS-IS-01 (contrato JSON, backoff y Pendiente de Análisis)."""

    def test_ut23_json_valido(self):
        payload = json.dumps({
            'categoria': 'Luminarias',
            'pertinencia_municipal': True,
            'nivel_urgencia': 'Alta',
            'resumen': 'Luminaria apagada en calle',
        })
        ficha = parsear_respuesta_gemini(payload)
        self.assertEqual(ficha.categoria, 'Luminarias')
        self.assertIs(ficha.pertinencia_municipal, True)
        self.assertEqual(ficha.nivel_urgencia, 'Alta')
        self.assertEqual(ficha.resumen, 'Luminaria apagada en calle')

        reg = _crear_reporte()
        with patch('reportes.tasks.analizar_registro_con_gemini', return_value=payload):
            resultado = tarea_analizar_registro_gemini.apply(args=[reg.pk]).result
        self.assertIn('OK', resultado)
        reg.refresh_from_db()
        self.assertEqual(reg.estado_analisis, 'COMPLETADO')
        self.assertEqual(reg.analisis.prioridad, 'Alta')
        self.assertEqual(
            reg.analisis.departamento_sugerido.nombre,
            'Dirección de Obras Municipales (DOM)',
        )
        self.assertEqual(reg.analisis.diagnostico_ia, 'Luminaria apagada en calle')

    def test_ut24_urgencia_fuera_de_catalogo_rechazada_y_pendiente(self):
        payload = json.dumps({
            'categoria': 'Luminarias',
            'pertinencia_municipal': True,
            'nivel_urgencia': 'Urgente',
            'resumen': 'Poste caído',
        })
        with self.assertRaises(GeminiSchemaError):
            parsear_respuesta_gemini(payload)

        reg = _crear_reporte()
        with patch('reportes.tasks.analizar_registro_con_gemini', return_value=payload):
            tarea_analizar_registro_gemini.apply(args=[reg.pk])
        reg.refresh_from_db()
        self.assertEqual(reg.estado_analisis, 'PENDIENTE_ANALISIS')
        self.assertEqual(reg.get_estado_analisis_display(), 'Pendiente de Análisis')
        self.assertFalse(AnalisisMunicipal.objects.filter(registro=reg).exists())

    def test_ut25_campo_faltante_rechazado(self):
        payload = json.dumps({
            'pertinencia_municipal': True,
            'nivel_urgencia': 'Alta',
            'resumen': 'Falta categoría',
        })
        with self.assertRaises(GeminiSchemaError):
            parsear_respuesta_gemini(payload)

    def test_ut26_pertinencia_texto_si_rechazado(self):
        payload = json.dumps({
            'categoria': 'Luminarias',
            'pertinencia_municipal': 'si',
            'nivel_urgencia': 'Alta',
            'resumen': 'No debería aceptar string',
        })
        with self.assertRaises(GeminiSchemaError):
            parsear_respuesta_gemini(payload)

    def test_ut27_texto_no_json_error_controlado(self):
        with self.assertRaises(GeminiSchemaError):
            parsear_respuesta_gemini('Lo siento, no puedo ayudar')

        reg = _crear_reporte()
        with patch('reportes.tasks.analizar_registro_con_gemini', return_value='Lo siento, no puedo ayudar'):
            res = tarea_analizar_registro_gemini.apply(args=[reg.pk])
        self.assertEqual(res.status, 'SUCCESS')
        reg.refresh_from_db()
        self.assertEqual(reg.estado_analisis, 'PENDIENTE_ANALISIS')

    def test_ut28_emergencia_detectada_derivacion_externa(self):
        payload = json.dumps({
            'categoria': 'Delito',
            'pertinencia_municipal': False,
            'nivel_urgencia': 'Alta',
            'resumen': 'Asalto con arma en la vía pública',
        })
        reg = _crear_reporte()
        with patch('reportes.tasks.analizar_registro_con_gemini', return_value=payload):
            tarea_analizar_registro_gemini.apply(args=[reg.pk])

        reg.refresh_from_db()
        self.assertEqual(reg.estado_analisis, 'COMPLETADO')
        fallido = ReporteFallido.objects.get(foto=reg.imagen)
        self.assertEqual(fallido.motivo_descarte, 'DERIVACION_EXTERNA')
        self.assertEqual(fallido.tipo_derivacion, 'DELITO')

        resp = self.client.get(reverse('seguimiento'), {'codigo': reg.codigo_seguimiento})
        self.assertContains(resp, 'Derivado a organismo externo')
        self.assertContains(resp, '133')

    def test_reintentos_backoff_exponencial_y_recuperacion_ers_is_01(self):
        self.assertEqual(calcular_backoff_segundos(0), 30)
        self.assertEqual(calcular_backoff_segundos(1), 60)
        self.assertEqual(calcular_backoff_segundos(2), 120)

        reg = _crear_reporte()
        valido = json.dumps({
            'categoria': 'Aseo',
            'pertinencia_municipal': True,
            'nivel_urgencia': 'Media',
            'resumen': 'Microbasural acumulado',
        })
        efectos = [RuntimeError('429 Resource Exhausted'), TimeoutError('timeout'), valido]
        countdowns = []
        orig_retry = tarea_analizar_registro_gemini.retry

        def spy_retry(*args, **kwargs):
            countdowns.append(kwargs.get('countdown'))
            return orig_retry(*args, **kwargs)

        with (
            patch('reportes.tasks.analizar_registro_con_gemini', side_effect=efectos),
            patch.object(tarea_analizar_registro_gemini, 'retry', side_effect=spy_retry),
        ):
            res = tarea_analizar_registro_gemini.apply(args=[reg.pk])

        self.assertEqual(countdowns, [30, 60])
        self.assertIn('OK', res.result)
        reg.refresh_from_db()
        self.assertEqual(reg.estado_analisis, 'COMPLETADO')
        self.assertEqual(reg.analisis.departamento_sugerido.nombre, 'Aseo y Ornato')

    def test_respuesta_bloqueada_valida_contra_esquema(self):
        ficha = parsear_respuesta_gemini(json.dumps(RESPUESTA_BLOQUEADA))
        self.assertFalse(ficha.pertinencia_municipal)
        self.assertEqual(ficha.motivo_descarte, 'MODERACION')

    def test_error_503_alta_demanda_visible_en_seguimiento_y_api(self):
        reg = _crear_reporte(descripcion='Bache en acceso norte')
        with patch(
            'reportes.tasks.analizar_registro_con_gemini',
            side_effect=RuntimeError('503 UNAVAILABLE: This model is experiencing high demand.'),
        ):
            tarea_analizar_registro_gemini.apply(args=[reg.pk])

        reg.refresh_from_db()
        self.assertEqual(reg.estado_analisis, 'PENDIENTE_ANALISIS')
        self.assertEqual(reg.codigo_error_ia, '503')
        self.assertIn('alta demanda', reg.mensaje_error_ia.lower())

        resp_web = self.client.get(reverse('seguimiento'), {'codigo': reg.codigo_seguimiento})
        self.assertContains(resp_web, 'Error 503')
        self.assertContains(resp_web, 'alta demanda')

        resp_api = self.client.get(reverse('api_seguimiento', args=[reg.codigo_seguimiento]))
        self.assertEqual(resp_api.status_code, 200)
        estado_api = resp_api.json()['estado']
        self.assertEqual(estado_api['codigo_error_ia'], '503')
        self.assertIn('alta demanda', estado_api['aviso_ia'].lower())

        # Al recuperarse Gemini en un reintento, se limpia el aviso temporal.
        payload_ok = json.dumps({
            'categoria': 'Dirección de Obras Municipales (DOM)',
            'pertinencia_municipal': True,
            'nivel_urgencia': 'Alta',
            'resumen': 'Bache profundo en calzada',
        })
        with patch('reportes.tasks.analizar_registro_con_gemini', return_value=payload_ok):
            tarea_analizar_registro_gemini.apply(args=[reg.pk])

        reg.refresh_from_db()
        self.assertEqual(reg.estado_analisis, 'COMPLETADO')
        self.assertEqual(reg.codigo_error_ia, '')
        self.assertEqual(reg.mensaje_error_ia, '')

    def test_catalogo_y_enrutamiento_cuatro_direcciones_del_informe(self):
        catalogo = list(Departamento.objects.order_by('id').values_list('id', 'nombre'))
        self.assertEqual(
            catalogo,
            [
                (1, 'Dirección de Obras Municipales (DOM)'),
                (2, 'Aseo y Ornato'),
                (3, 'Tránsito'),
                (4, 'Dirección de Seguridad Pública'),
            ],
        )
        casos = [
            ('Semáforo', 'Tránsito', -34.985400),
            ('Control animal', 'Dirección de Seguridad Pública', -34.985400),
            ('Inspección Municipal', 'Dirección de Seguridad Pública', _offset_lat_metros(-34.985400, 250)),
        ]
        for categoria_ia, depto_esperado, lat in casos:
            reg = _crear_reporte(latitud=Decimal(str(lat)))
            payload = json.dumps({
                'categoria': categoria_ia,
                'pertinencia_municipal': True,
                'nivel_urgencia': 'Alta',
                'resumen': f'Incidencia de {categoria_ia}',
            })
            with patch('reportes.tasks.analizar_registro_con_gemini', return_value=payload):
                tarea_analizar_registro_gemini.apply(args=[reg.pk])
            reg.refresh_from_db()
            self.assertEqual(reg.analisis.departamento_sugerido.nombre, depto_esperado)


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT)
class PrivacidadYAnonimizacionTests(TestCase):
    """Pruebas de privacidad y anonimización RNF-04."""

    def test_prompt_gemini_no_incluye_datos_personales(self):
        reg = _crear_reporte(
            email_contacto='vecino.secreto@curico.cl',
            descripcion='Fuga de agua en esquina',
        )
        prompt = construir_prompt_gemini(reg)
        self.assertNotIn('vecino.secreto@curico.cl', prompt)
        self.assertIn('Fuga de agua en esquina', prompt)

    def test_difuminado_modifica_region_detectada(self):
        img = np.zeros((100, 100, 3), dtype=np.uint8)
        # Patrón de alto contraste dentro de la región (20, 20, 40, 40)
        img[20:60, 20:60:2] = 255
        salida = difuminar_regiones(img, [(20, 20, 40, 40)])
        self.assertFalse(np.array_equal(img[20:60, 20:60], salida[20:60, 20:60]))

    def test_anonimizar_elimina_exif_y_desenfoca_rostros_o_patentes(self):
        exif = Image.Exif()
        exif[0x010F] = 'CamaraSecreta'
        cruda = _bytes_imagen(formato='JPEG', exif=exif.tobytes())
        archivo = SimpleUploadedFile('cierre.jpg', cruda, content_type='image/jpeg')

        with patch('reportes.privacidad.detectar_regiones_sensibles', return_value=[(10, 10, 40, 40)]):
            salida = anonimizar_archivo_imagen(archivo)

        with Image.open(BytesIO(salida.read())) as img_out:
            self.assertEqual(len(img_out.getexif()), 0)
            self.assertEqual(img_out.format, 'JPEG')

        # También verifica ejecución directa de anonimizar_imagen_bytes en PNG
        png_bytes = _bytes_imagen(formato='PNG')
        out_png, n = anonimizar_imagen_bytes(png_bytes, formato='PNG')
        self.assertGreater(len(out_png), 0)
        self.assertEqual(n, 0)

    def test_detectar_patentes_contornos_y_anonimizar_en_sitio(self):
        import os
        import cv2
        from .privacidad import _detectar_patentes_contornos, anonimizar_ruta_en_sitio

        # Imagen sintética con un rectángulo blanco tipo patente y texto oscuro dentro
        gris = np.full((180, 260), 40, dtype=np.uint8)
        cv2.rectangle(gris, (60, 70), (200, 110), 235, -1)
        cv2.putText(gris, 'ABCD12', (68, 100), cv2.FONT_HERSHEY_SIMPLEX, 0.9, 15, 2)
        regiones = _detectar_patentes_contornos(gris)
        self.assertGreaterEqual(len(regiones), 1)

        fd, ruta = tempfile.mkstemp(suffix='.jpg', dir=TEMP_MEDIA_ROOT)
        os.close(fd)
        cv2.imwrite(ruta, cv2.cvtColor(gris, cv2.COLOR_GRAY2BGR))
        total = anonimizar_ruta_en_sitio(ruta)
        self.assertGreaterEqual(total, 1)

    def test_fusionar_regiones_unifica_cajas_solapadas(self):
        from .privacidad import _fusionar_regiones

        cajas = [(10, 10, 40, 20), (20, 12, 42, 20), (200, 200, 30, 15)]
        fusionadas = _fusionar_regiones(cajas)
        self.assertEqual(len(fusionadas), 2)
        self.assertIn((10, 10, 52, 22), fusionadas)
        self.assertIn((200, 200, 30, 15), fusionadas)

    def test_detectar_patente_en_sombra_y_escala_grande(self):
        import cv2
        from .privacidad import _detectar_patentes_contornos, detectar_regiones_sensibles

        # Patente en tono medio (sombra) dentro de contorno exterior de parachoques
        gris = np.full((300, 460), 65, dtype=np.uint8)
        cv2.rectangle(gris, (70, 80), (390, 220), 40, 3)  # parachoques exterior
        cv2.rectangle(gris, (160, 130), (300, 168), 145, -1)  # placa en sombra
        cv2.putText(gris, 'BCDF34', (168, 158), cv2.FONT_HERSHEY_SIMPLEX, 0.85, 20, 2)
        regiones = _detectar_patentes_contornos(gris)
        self.assertGreaterEqual(len(regiones), 1)

        # Imagen grande (> 1280 px) reescalada correctamente sin salir de límites
        grande = np.full((1200, 1600, 3), 50, dtype=np.uint8)
        cv2.rectangle(grande, (600, 520), (880, 595), (225, 225, 225), -1)
        cv2.putText(grande, 'GHJK56', (618, 575), cv2.FONT_HERSHEY_SIMPLEX, 1.7, (15, 15, 15), 3)
        detectadas = detectar_regiones_sensibles(grande)
        self.assertGreaterEqual(len(detectadas), 1)
        for (x, y, w, h) in detectadas:
            self.assertGreaterEqual(x, 0)
            self.assertGreaterEqual(y, 0)
            self.assertLessEqual(x + w, 1600)
            self.assertLessEqual(y + h, 1200)

    def test_difuminado_es_irreversible_con_pixelado(self):
        img = np.zeros((120, 160, 3), dtype=np.uint8)
        img[30:80, 40:120:2] = 255
        salida = difuminar_regiones(img, [(40, 30, 80, 50)])
        roi_orig = img[35:75, 45:115].astype(np.float32)
        roi_out = salida[35:75, 45:115].astype(np.float32)
        diff_orig = float(np.mean(np.abs(np.diff(roi_orig, axis=1))))
        diff_out = float(np.mean(np.abs(np.diff(roi_out, axis=1))))
        self.assertGreater(np.std(roi_orig), 100.0)
        self.assertLess(np.std(roi_out), 40.0)
        self.assertGreater(diff_orig, 200.0)
        self.assertLess(diff_out, 5.0)

    @override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT)
    def test_ingesta_anonimiza_inmediatamente_al_guardar_formulario(self):
        from .forms import UbicacionFotograficaForm

        exif = Image.Exif()
        exif[0x010F] = 'TelefonoConGPS'
        cruda = _bytes_imagen(formato='JPEG', exif=exif.tobytes())
        archivo = SimpleUploadedFile('denuncia.jpg', cruda, content_type='image/jpeg')

        form = UbicacionFotograficaForm(
            data={
                'latitud': '-34.982500',
                'longitud': '-71.239500',
                'direccion': 'Alameda 100',
                'descripcion': 'Bache profundo frente al parque',
                'email_contacto': 'vecino@curico.cl',
            },
            files={'imagen': archivo},
        )
        self.assertTrue(form.is_valid(), form.errors)

        with patch('reportes.forms.anonimizar_archivo_imagen', wraps=anonimizar_archivo_imagen) as spy_anon:
            registro = form.save()

        spy_anon.assert_called_once()
        with registro.imagen.open('rb') as fh, Image.open(fh) as img_guardada:
            self.assertEqual(len(img_guardada.getexif()), 0)


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT)
class FlujoCompletoVistasYServiciosTests(TestCase):
    """Pruebas de vistas, RBAC (RNF-03), comprobante PDF, correos y comandos."""

    def setUp(self):
        User = get_user_model()
        self.staff = User.objects.create_user(
            username='funcionario', password='secret123', is_staff=True
        )
        self.admin = User.objects.create_superuser(
            username='admin_muni', email='admin@curico.cl', password='secret123'
        )
        self.vecino = User.objects.create_user(
            username='vecino', password='secret123', is_staff=False
        )
        self.depto = Departamento.objects.get(
            nombre='Dirección de Obras Municipales (DOM)'
        )
        self.depto.email_notificaciones = 'obras@curico.cl'
        self.depto.save(update_fields=['email_notificaciones'])

    def test_rbac_vistas_internas_restringidas_a_staff(self):
        for nombre in ('lista_ubicaciones', 'mapa_calor', 'tabla_departamentos'):
            resp = self.client.get(reverse(nombre))
            self.assertEqual(resp.status_code, 302)
            self.assertIn('/login/', resp['Location'])

        self.client.force_login(self.vecino)
        for nombre in ('lista_ubicaciones', 'mapa_calor', 'tabla_departamentos'):
            resp = self.client.get(reverse(nombre))
            self.assertEqual(resp.status_code, 403)
        self.assertEqual(self.client.get('/admin/').status_code, 302)

        # 'staff' accede al dashboard/app, pero NO a Django Admin
        self.client.force_login(self.staff)
        for nombre in ('lista_ubicaciones', 'mapa_calor', 'tabla_departamentos'):
            resp = self.client.get(reverse(nombre))
            self.assertEqual(resp.status_code, 200)
        resp_admin_panel = self.client.get('/admin/')
        self.assertEqual(resp_admin_panel.status_code, 302)
        self.assertIn('/admin/login/', resp_admin_panel['Location'])

        # 'admin' accede solo a Django Admin, NO al dashboard operativo
        self.client.force_login(self.admin)
        for nombre in ('lista_ubicaciones', 'mapa_calor', 'tabla_departamentos'):
            resp = self.client.get(reverse(nombre))
            self.assertEqual(resp.status_code, 403)
        self.assertEqual(self.client.get('/admin/').status_code, 200)

    def test_flujo_ciudadano_y_gestion_completa_con_anonimizacion(self):
        with patch('reportes.views.tarea_analizar_registro_gemini.delay') as mock_delay:
            resp_subir = self.client.post(
                reverse('subir_ubicacion'),
                {
                    'imagen': _archivo_imagen('bache.jpg', 'JPEG'),
                    'latitud': '-34.985400',
                    'longitud': '-71.239400',
                    'direccion': 'Prat 123, Curicó',
                    'descripcion': 'Bache profundo',
                    'email_contacto': 'vecino@curico.cl',
                },
            )
        self.assertEqual(resp_subir.status_code, 302)
        mock_delay.assert_called_once()

        reg = UbicacionFotografica.objects.first()
        self.assertEqual(reg.estado_analisis, 'PENDIENTE_ANALISIS')

        # Confirmación y seguimiento inicial
        self.assertEqual(
            self.client.get(reverse('confirmacion_ubicacion', args=[reg.codigo_seguimiento])).status_code,
            200,
        )
        seg = self.client.get(reverse('seguimiento'), {'codigo': reg.codigo_seguimiento})
        self.assertContains(seg, 'Pendiente de Análisis')

        # Comprobante aún no disponible -> 404
        self.assertEqual(
            self.client.get(reverse('comprobante_pdf', args=[reg.codigo_seguimiento])).status_code,
            404,
        )

        # IA clasifica el reporte
        payload = json.dumps({
            'categoria': 'Vías públicas',
            'pertinencia_municipal': True,
            'nivel_urgencia': 'Alta',
            'resumen': 'Bache en calzada',
        })
        with patch('reportes.tasks.analizar_registro_con_gemini', return_value=payload):
            tarea_analizar_registro_gemini.apply(args=[reg.pk])

        # Funcionario acepta, asigna y cierra con evidencia anonimizada
        self.client.force_login(self.staff)
        detalle_url = reverse('detalle_ubicacion', args=[reg.pk])
        self.client.post(detalle_url, {'accion': 'recepcionar'})

        pdf_resp = self.client.get(reverse('comprobante_pdf', args=[reg.codigo_seguimiento]))
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp['Content-Type'], 'application/pdf')
        self.assertIn(reg.codigo_seguimiento, pdf_resp['Content-Disposition'])
        self.assertNotIn(reg.folio, pdf_resp['Content-Disposition'])
        self.assertTrue(pdf_resp.content.startswith(b'%PDF'))

        # RF-06: ComprobantePDF persistido con hash SHA-256, archivo y verificación pública (sin exponer folio)
        comprobante = ComprobantePDF.objects.get(registro=reg)
        self.assertEqual(len(comprobante.codigo_qr_hash), 64)
        self.assertIn(reg.codigo_seguimiento, comprobante.archivo_pdf.name)
        self.assertNotIn(reg.folio, comprobante.archivo_pdf.name)
        self.assertIsNotNone(comprobante.timestamp_emision)

        conf_resp = self.client.get(reverse('confirmacion_ubicacion', args=[reg.codigo_seguimiento]))
        self.assertEqual(conf_resp.status_code, 200)
        self.assertContains(conf_resp, reg.codigo_seguimiento)
        self.assertNotContains(conf_resp, reg.folio)

        seg_pub_resp = self.client.get(reverse('seguimiento'), {'codigo': reg.codigo_seguimiento})
        self.assertEqual(seg_pub_resp.status_code, 200)
        self.assertContains(seg_pub_resp, reg.codigo_seguimiento)
        self.assertNotContains(seg_pub_resp, reg.folio)

        verif_resp = self.client.get(
            reverse('verificar_comprobante', args=[comprobante.codigo_qr_hash])
        )
        self.assertEqual(verif_resp.status_code, 200)
        self.assertContains(verif_resp, 'Comprobante oficial verificado')
        self.assertContains(verif_resp, reg.codigo_seguimiento)
        self.assertNotContains(verif_resp, reg.folio)
        self.assertContains(verif_resp, comprobante.codigo_qr_hash)
        self.assertNotContains(verif_resp, 'vecino@curico.cl')

        self.assertEqual(
            self.client.get(reverse('verificar_comprobante', args=['hash-inexistente'])).status_code,
            404,
        )

        comprobante.codigo_qr_hash = '0' * 64
        with self.assertRaises(ValidationError):
            comprobante.save()
        with self.assertRaises(PermissionDenied):
            comprobante.delete()
        with self.assertRaises(PermissionDenied):
            ComprobantePDF.objects.filter(pk=comprobante.pk).delete()

        manana = (timezone.localdate() + timedelta(days=1)).isoformat()
        self.client.post(
            detalle_url,
            {
                'accion': 'asignar',
                'departamento': self.depto.pk,
                'fecha_inspeccion': manana,
            },
        )
        self.assertEqual(len(mail.outbox), 2)

        with patch('reportes.views.anonimizar_archivo_imagen', wraps=anonimizar_archivo_imagen) as spy_anon:
            self.client.post(
                detalle_url,
                {
                    'accion': 'cerrar',
                    'foto_cierre': _archivo_imagen('reparado.jpg', 'JPEG'),
                    'observaciones': 'Bache reparado con asfalto.',
                },
            )
            spy_anon.assert_called_once()

        self.assertEqual(len(mail.outbox), 3)
        seg_final = self.client.get(reverse('seguimiento'), {'codigo': reg.codigo_seguimiento})
        self.assertContains(seg_final, 'Resuelto')
        self.assertContains(seg_final, 'Bache reparado con asfalto.')

        # Vistas de panel y filtros
        self.assertEqual(
            self.client.get(reverse('lista_ubicaciones'), {'estado': 'terminado'}).status_code,
            200,
        )
        self.assertEqual(self.client.get(reverse('mapa_calor')).status_code, 200)

    def test_utils_notificaciones_comandos_y_formularios(self):
        codigo = generar_codigo_seguimiento()
        self.assertEqual(len(codigo), 9)
        self.assertEqual(normalizar_codigo(codigo.lower().replace('-', ' ')), codigo)
        self.assertEqual(normalizar_codigo('abc'), 'ABC')

        # Asignación en pasado inválida
        form_asig = AsignacionForm(data={
            'departamento': self.depto.pk,
            'fecha_inspeccion': (timezone.localdate() - timedelta(days=1)).isoformat(),
        })
        self.assertFalse(form_asig.is_valid())

        # Comandos de gestión
        call_command('cargar_feriados')
        self.assertTrue(Feriado.objects.filter(fecha=date(2026, 9, 18)).exists())
        call_command('cargar_departamentos')

        # Notificaciones sin correo no fallan
        reg = _crear_reporte(email_contacto='')
        analisis = AnalisisMunicipal.objects.create(registro=reg, prioridad='Baja')
        self.assertFalse(enviar_correo_cierre(reg, analisis, 'http://localhost/seguimiento/'))
        depto_sin_correo = Departamento.objects.create(nombre='Temporal', email_notificaciones='')
        self.assertFalse(enviar_correo_asignacion(reg, analisis, depto_sin_correo, 'http://localhost/'))

        # Inicio público
        self.assertEqual(self.client.get(reverse('inicio')).status_code, 200)
        # Código inexistente
        resp_no = self.client.get(reverse('seguimiento'), {'codigo': 'ZZZZ-9999'})
        self.assertContains(resp_no, 'No encontramos ningún reporte')


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT)
class RBACRolesYApiTests(TestCase):
    """Pruebas de roles (admin, staff, ciudadano) y capa API REST con DRF (ERS-RNF-03)."""

    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_superuser(
            username='rbac_admin', email='admin@curico.cl', password='secret123'
        )
        self.staff = User.objects.create_user(
            username='rbac_staff', password='secret123', is_staff=True
        )
        self.ciudadano = User.objects.create_user(
            username='rbac_ciudadano', password='secret123', is_staff=False
        )

    def test_perfil_usuario_creacion_y_sincronizacion_de_roles(self):
        self.assertEqual(obtener_rol_usuario(self.admin), 'admin')
        self.assertEqual(obtener_rol_usuario(self.staff), 'staff')
        self.assertEqual(obtener_rol_usuario(self.ciudadano), 'ciudadano')

        self.staff.refresh_from_db()
        self.assertFalse(self.staff.is_staff)
        self.assertFalse(self.staff.is_superuser)
        self.assertTrue(self.admin.is_staff)
        self.assertTrue(self.admin.is_superuser)

        perfil = PerfilUsuario.objects.get(usuario=self.ciudadano)
        perfil.rol = 'staff'
        perfil.save()
        self.ciudadano.refresh_from_db()
        self.assertFalse(self.ciudadano.is_staff)
        self.assertFalse(self.ciudadano.is_superuser)
        self.assertEqual(obtener_rol_usuario(self.ciudadano), 'staff')

    def test_login_redirige_segun_rol(self):
        for usuario, destino in (
            (self.admin, '/admin/'),
            (self.staff, reverse('lista_ubicaciones')),
            (self.ciudadano, reverse('inicio')),
        ):
            self.client.logout()
            resp = self.client.post(
                reverse('login'),
                {'username': usuario.username, 'password': 'secret123'},
            )
            self.assertEqual(resp.status_code, 302)
            self.assertEqual(resp['Location'], destino)

    def test_api_perfil_actual_y_permisos_por_rol(self):
        url_me = reverse('api_perfil_actual')
        self.assertEqual(self.client.get(url_me).status_code, 403)

        for usuario, rol_esperado, es_func, es_adm in (
            (self.ciudadano, 'ciudadano', False, False),
            (self.staff, 'staff', True, False),
            (self.admin, 'admin', False, True),
        ):
            self.client.force_login(usuario)
            resp = self.client.get(url_me)
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertEqual(data['rol'], rol_esperado)
            self.assertIs(data['es_funcionario'], es_func)
            self.assertIs(data['es_admin'], es_adm)

    def test_api_ingesta_publica_y_acceso_interno_restringido(self):
        url_reportes = reverse('api_reportes')

        # Anónimo y ciudadano no pueden listar expedientes internos
        self.assertEqual(self.client.get(url_reportes).status_code, 403)
        self.client.force_login(self.ciudadano)
        self.assertEqual(self.client.get(url_reportes).status_code, 403)
        self.client.logout()

        # Ingesta ciudadana pública (POST)
        with patch('reportes.views.tarea_analizar_registro_gemini.delay') as mock_delay:
            resp_post = self.client.post(
                url_reportes,
                {
                    'imagen': _archivo_imagen('api_bache.jpg', 'JPEG'),
                    'latitud': '-34.985400',
                    'longitud': '-71.239400',
                    'direccion': 'Merced 321, Curicó',
                    'descripcion': 'Bache en calzada',
                    'email_contacto': 'privado@curico.cl',
                },
            )
        self.assertEqual(resp_post.status_code, 201)
        mock_delay.assert_called_once()
        creado = resp_post.json()
        self.assertNotIn('folio', creado)
        self.assertEqual(creado['estado_analisis'], 'PENDIENTE_ANALISIS')

        # Rechaza formato inválido en API
        resp_bad = self.client.post(
            url_reportes,
            {
                'imagen': _archivo_imagen('mal.gif', 'GIF'),
                'latitud': '-34.985400',
                'longitud': '-71.239400',
            },
        )
        self.assertEqual(resp_bad.status_code, 400)

        # Seguimiento público por API no filtra datos personales ni folio interno
        resp_seg = self.client.get(
            reverse('api_seguimiento', args=[creado['codigo_seguimiento']])
        )
        self.assertEqual(resp_seg.status_code, 200)
        seg_json = resp_seg.json()
        self.assertNotIn('folio', seg_json)
        self.assertNotIn('agrupado_con', seg_json)
        self.assertIn('agrupado', seg_json)
        self.assertNotIn('privado@curico.cl', resp_seg.content.decode('utf-8'))

        # Detalle interno restringido exclusivamente a staff (admin, ciudadano y anónimo -> 403)
        url_det = reverse('api_reporte_detalle', args=[creado['id']])
        self.assertEqual(self.client.get(url_det).status_code, 403)
        self.client.force_login(self.ciudadano)
        self.assertEqual(self.client.get(url_det).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(url_reportes).status_code, 403)
        self.assertEqual(self.client.get(url_det).status_code, 403)

        self.client.force_login(self.staff)
        resp_staff_list = self.client.get(url_reportes)
        resp_staff_det = self.client.get(url_det)
        self.assertEqual(resp_staff_list.status_code, 200)
        self.assertEqual(resp_staff_det.status_code, 200)
        self.assertIn('folio', resp_staff_det.json())

    def test_api_departamentos_solo_admin_puede_crear(self):
        url_deptos = reverse('api_departamentos')

        self.assertEqual(self.client.get(url_deptos).status_code, 403)
        self.assertEqual(self.client.post(url_deptos, {'nombre': 'Tránsito'}).status_code, 403)

        self.client.force_login(self.ciudadano)
        self.assertEqual(self.client.get(url_deptos).status_code, 403)
        self.assertEqual(self.client.post(url_deptos, {'nombre': 'Tránsito'}).status_code, 403)

        # staff puede leer en la app, pero NO crear
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(url_deptos).status_code, 200)
        self.assertEqual(self.client.post(url_deptos, {'nombre': 'Tránsito'}).status_code, 403)

        # admin NO consulta dashboard operativo, pero sí crea/edita departamentos (y entra a /admin/)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(url_deptos).status_code, 403)
        resp_admin = self.client.post(
            url_deptos,
            {
                'nombre': 'Tránsito Urbano',
                'descripcion': 'Semáforos y señalización',
                'email_notificaciones': 'transito.urbano@curico.cl',
            },
        )
        self.assertEqual(resp_admin.status_code, 201)
        datos_creado = resp_admin.json()
        self.assertEqual(datos_creado['id'], 5)
        self.assertEqual(datos_creado['email_notificaciones'], 'transito.urbano@curico.cl')
        self.assertTrue(Departamento.objects.filter(nombre='Tránsito Urbano').exists())

        from .services import construir_prompt_gemini
        from .tasks import _resolver_departamento

        reg_prueba = _crear_reporte(descripcion='Cruce sin demarcación')
        prompt = construir_prompt_gemini(reg_prueba)
        self.assertIn('Tránsito Urbano', prompt)
        self.assertEqual(_resolver_departamento('Transito Urbano').pk, datos_creado['id'])

        url_det_depto = reverse('api_departamento_detalle', args=[datos_creado['id']])
        resp_patch = self.client.patch(
            url_det_depto,
            data=json.dumps({
                'nombre': 'Movilidad Urbana',
                'email_notificaciones': 'movilidad@curico.cl',
                'activo': True,
            }),
            content_type='application/json',
        )
        self.assertEqual(resp_patch.status_code, 200)
        self.assertEqual(resp_patch.json()['nombre'], 'Movilidad Urbana')
        self.assertEqual(resp_patch.json()['email_notificaciones'], 'movilidad@curico.cl')

        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(url_det_depto).status_code, 200)
        self.assertEqual(
            self.client.patch(url_det_depto, data=json.dumps({'nombre': 'X'}), content_type='application/json').status_code,
            403,
        )
        self.client.force_login(self.ciudadano)
        self.assertEqual(
            self.client.patch(url_det_depto, data=json.dumps({'nombre': 'X'}), content_type='application/json').status_code,
            403,
        )

    def test_admin_organizacion_y_edicion_usuario_desde_perfil(self):
        from .admin import PerfilUsuarioAdminForm

        # UbicacionFotografica se muestra como Reportes ciudadanos y TipoReporte ya no existe
        self.assertEqual(UbicacionFotografica._meta.verbose_name, 'Reporte ciudadano')
        self.assertEqual(UbicacionFotografica._meta.verbose_name_plural, 'Reportes ciudadanos')
        self.assertIn(Departamento, admin.site._registry)
        self.assertFalse(hasattr(reportes_models, 'TipoReporte'))

        perfil = PerfilUsuario.objects.get(usuario=self.ciudadano)
        form = PerfilUsuarioAdminForm(
            data={
                'username': 'vecino_editado',
                'first_name': 'Luis',
                'last_name': 'Arriagada',
                'email': 'luis@curico.cl',
                'is_active': True,
                'nueva_contrasena': 'NuevaClave2026!',
                'rol': 'staff',
                'rut': '12.345.678-9',
                'telefono': '+56912345678',
            },
            instance=perfil,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()

        self.ciudadano.refresh_from_db()
        perfil.refresh_from_db()
        self.assertEqual(self.ciudadano.username, 'vecino_editado')
        self.assertEqual(self.ciudadano.first_name, 'Luis')
        self.assertEqual(self.ciudadano.email, 'luis@curico.cl')
        self.assertTrue(self.ciudadano.check_password('NuevaClave2026!'))
        self.assertEqual(perfil.rol, 'staff')
        self.assertEqual(perfil.rut, '12.345.678-9')

        # Vistas de Admin accesibles para el rol admin
        self.client.force_login(self.admin)
        for ruta in (
            '/admin/reportes/perfilusuario/',
            '/admin/reportes/ubicacionfotografica/',
            '/admin/auth/user/',
        ):
            self.assertEqual(self.client.get(ruta).status_code, 200)

    def test_rf03_moderacion_envia_correo_al_ciudadano(self):
        reg = _crear_reporte(email_contacto='vecino.mod@curico.cl')
        payload = json.dumps({
            'categoria': 'Moderación',
            'pertinencia_municipal': False,
            'nivel_urgencia': 'Baja',
            'resumen': 'El texto contiene insultos hacia terceros.',
            'motivo_descarte': 'MODERACION',
        })
        mail.outbox.clear()
        with patch('reportes.tasks.analizar_registro_con_gemini', return_value=payload):
            tarea_analizar_registro_gemini.apply(args=[reg.pk])

        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['vecino.mod@curico.cl'])
        self.assertIn('moderación', mail.outbox[0].subject.lower())
        self.assertIn('insultos hacia terceros', mail.outbox[0].body)

    def test_rf07_clasificacion_manual_validacion_ia_y_kpis(self):
        # 1. Contingencia: clasificación manual cuando la IA está pendiente
        reg_manual = _crear_reporte(descripcion='Rejilla rota')
        self.client.force_login(self.staff)
        depto_obras = Departamento.objects.get(
            nombre='Dirección de Obras Municipales (DOM)'
        )
        resp_manual = self.client.post(
            reverse('detalle_ubicacion', args=[reg_manual.pk]),
            {
                'accion': 'clasificar_manual',
                'departamento': depto_obras.pk,
                'prioridad': 'Alta',
                'sector_afectado': 'Sumidero en calzada',
                'diagnostico': 'Clasificado manualmente durante caída de IA.',
            },
        )
        self.assertEqual(resp_manual.status_code, 302)
        reg_manual.refresh_from_db()
        self.assertEqual(reg_manual.estado_analisis, 'COMPLETADO')
        self.assertEqual(reg_manual.analisis.origen_clasificacion, 'MANUAL')

        # 2. Validación implícita de IA al aceptar + corrección discreta (KPI P_IA)
        reg_ia = _crear_reporte(descripcion='Luminaria apagada')
        payload = json.dumps({
            'categoria': 'Luminarias',
            'pertinencia_municipal': True,
            'nivel_urgencia': 'Media',
            'resumen': 'Luminaria sin encendido',
        })
        with patch('reportes.tasks.analizar_registro_con_gemini', return_value=payload):
            tarea_analizar_registro_gemini.apply(args=[reg_ia.pk])

        # Al recepcionar sin editar, queda validado automáticamente sin botón extra
        self.client.post(
            reverse('detalle_ubicacion', args=[reg_ia.pk]),
            {'accion': 'recepcionar'},
        )
        reg_ia.analisis.refresh_from_db()
        self.assertIs(reg_ia.analisis.clasificacion_validada, True)

        # Un segundo reporte en otro punto donde la IA se equivoca y el funcionario usa "Corregir clasificación"
        reg_corr = _crear_reporte(
            latitud=Decimal(str(_offset_lat_metros(-34.985400, 120))),
            descripcion='Semáforo apagado en cruce',
        )
        payload_corr = json.dumps({
            'categoria': 'Luminarias',
            'pertinencia_municipal': True,
            'nivel_urgencia': 'Media',
            'resumen': 'Poste o foco con falla eléctrica',
        })
        with patch('reportes.tasks.analizar_registro_con_gemini', return_value=payload_corr):
            tarea_analizar_registro_gemini.apply(args=[reg_corr.pk])

        depto_transito = Departamento.objects.get(nombre='Tránsito')
        resp_corr = self.client.post(
            reverse('detalle_ubicacion', args=[reg_corr.pk]),
            {
                'accion': 'corregir_ia',
                'corregir-departamento': depto_transito.pk,
                'corregir-prioridad': 'Crítica',
                'corregir-sector_afectado': 'Semáforo en intersección',
                'corregir-diagnostico': 'Corregido manualmente a Tránsito.',
            },
        )
        self.assertEqual(resp_corr.status_code, 302)
        reg_corr.analisis.refresh_from_db()
        self.assertEqual(reg_corr.analisis.departamento_sugerido, depto_transito)
        self.assertEqual(reg_corr.analisis.prioridad, 'Crítica')
        self.assertIs(reg_corr.analisis.clasificacion_validada, False)

        # Recepcionar después NO debe pisar la corrección registrada
        self.client.post(
            reverse('detalle_ubicacion', args=[reg_corr.pk]),
            {'accion': 'recepcionar'},
        )
        reg_corr.analisis.refresh_from_db()
        self.assertIs(reg_corr.analisis.clasificacion_validada, False)

        # Si al asignar un reporte validado se cambia a otra dirección, pasa a corregida
        self.client.post(
            reverse('detalle_ubicacion', args=[reg_ia.pk]),
            {
                'accion': 'asignar',
                'departamento': depto_transito.pk,
                'fecha_inspeccion': timezone.localdate().isoformat(),
            },
        )
        reg_ia.analisis.refresh_from_db()
        self.assertIs(reg_ia.analisis.clasificacion_validada, False)

        # Agregamos otro reporte independiente validado al aceptar para probar 1/3 (33.3%) en /api/kpis/
        reg_ok = _crear_reporte(
            latitud=Decimal(str(_offset_lat_metros(-34.985400, 250))),
            descripcion='Poste apagado en plaza',
        )
        with patch('reportes.tasks.analizar_registro_con_gemini', return_value=payload):
            tarea_analizar_registro_gemini.apply(args=[reg_ok.pk])
        self.client.post(
            reverse('detalle_ubicacion', args=[reg_ok.pk]),
            {'accion': 'recepcionar'},
        )

        resp_kpis = self.client.get(reverse('api_kpis'))
        self.assertEqual(resp_kpis.status_code, 200)
        kpis = resp_kpis.json()
        self.assertEqual(kpis['ia_evaluados'], 3)
        self.assertEqual(kpis['ia_validados'], 1)
        self.assertEqual(kpis['p_ia'], 33.3)

        # admin y ciudadano no acceden a /api/kpis/
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse('api_kpis')).status_code, 403)

    def test_frontend_curico_renderiza_todas_las_vistas_principales(self):
        for nombre in ('inicio', 'subir_ubicacion', 'seguimiento', 'login'):
            resp = self.client.get(reverse(nombre))
            self.assertEqual(resp.status_code, 200, nombre)
            self.assertContains(resp, 'curico.css')
            self.assertContains(resp, 'Curicó')

        self.client.force_login(self.staff)
        for nombre in ('lista_ubicaciones', 'mapa_calor', 'tabla_departamentos'):
            resp = self.client.get(reverse(nombre))
            self.assertEqual(resp.status_code, 200, nombre)
            self.assertContains(resp, 'curico.css')
            self.assertContains(resp, 'Curicó')

    def test_modo_oscuro_y_camara_pantalla_completa(self):
        for nombre in ('inicio', 'subir_ubicacion', 'seguimiento', 'login'):
            resp = self.client.get(reverse(nombre))
            self.assertEqual(resp.status_code, 200, nombre)
            html = resp.content.decode('utf-8')
            self.assertIn('curico.css?v=', html)
            self.assertIn('data-theme-toggle', html)
            self.assertIn('curico-theme', html)
            self.assertIn('data-bs-theme', html)
            self.assertLess(html.index('data-theme-toggle'), html.index('navbar-collapse'))

        resp_subir = self.client.get(reverse('subir_ubicacion'))
        self.assertContains(resp_subir, 'curico-camera-overlay')
        self.assertContains(resp_subir, 'curico-camera-stage')
        self.assertContains(resp_subir, 'caps.zoom.min')
        self.assertContains(resp_subir, 'Enfoque el problema y presione el botón')
        self.assertContains(resp_subir, 'preview-contenedor')
        self.assertContains(resp_subir, 'btn-eliminar-imagen')
        self.assertContains(resp_subir, 'btn-cambiar-camara')
        self.assertContains(resp_subir, 'btn-capturar-foto')
        self.assertContains(resp_subir, 'btn-cerrar-camara')

        self.client.force_login(self.staff)
        for nombre in ('lista_ubicaciones', 'mapa_calor', 'tabla_departamentos'):
            resp = self.client.get(reverse(nombre))
            self.assertEqual(resp.status_code, 200, nombre)
            html = resp.content.decode('utf-8')
            self.assertIn('curico.css?v=', html)
            self.assertIn('data-theme-toggle', html)
            self.assertIn('curico-theme', html)
            self.assertLess(html.index('data-theme-toggle'), html.index('navbar-collapse'))

        css_path = Path(settings.BASE_DIR) / 'reportes' / 'static' / 'reportes' / 'css' / 'curico.css'
        css_texto = css_path.read_text(encoding='utf-8')
        self.assertIn('[data-bs-theme="dark"]', css_texto)
        self.assertIn('html[data-bs-theme="dark"] body.curico-body', css_texto)
        self.assertIn('.curico-camera-overlay', css_texto)
        self.assertIn('object-fit: contain', css_texto)

    def test_panel_muestra_adhesiones_y_desvincular_separa_expediente(self):
        dom = Departamento.objects.get(nombre='Dirección de Obras Municipales (DOM)')
        padre = _crear_reporte(
            descripcion='Poste apagado en plaza norte',
            estado_analisis='COMPLETADO',
        )
        AnalisisMunicipal.objects.create(
            registro=padre,
            prioridad='Alta',
            departamento_sugerido=dom,
            sector_afectado='Plaza norte',
            diagnostico_ia='Poste sin luz',
        )
        solo = _crear_reporte(descripcion='Bache aislado sin adhesiones')
        hijo = _crear_reporte(
            reporte_padre=padre,
            descripcion='Foco apagado mismo poste desde otra vereda',
            estado_analisis='COMPLETADO',
        )

        self.client.force_login(self.staff)

        resp_panel = self.client.get(reverse('lista_ubicaciones'))
        self.assertEqual(resp_panel.status_code, 200)
        self.assertContains(resp_panel, f'adhesiones-{padre.pk}')
        self.assertContains(resp_panel, hijo.folio)
        self.assertContains(resp_panel, 'Foco apagado mismo poste')

        resp_filtrado = self.client.get(reverse('lista_ubicaciones'), {'adhesiones': '1'})
        self.assertContains(resp_filtrado, padre.folio)
        self.assertNotContains(resp_filtrado, solo.folio)

        resp_detalle = self.client.get(reverse('detalle_ubicacion', args=[padre.pk]))
        self.assertContains(resp_detalle, 'Reportes adheridos a este expediente (1)')
        self.assertContains(resp_detalle, hijo.folio)
        self.assertContains(resp_detalle, 'Desvincular')

        resp_desvincular = self.client.post(
            reverse('detalle_ubicacion', args=[padre.pk]),
            {'accion': 'desvincular_adhesion', 'hijo_id': hijo.pk},
        )
        self.assertEqual(resp_desvincular.status_code, 302)

        hijo.refresh_from_db()
        self.assertIsNone(hijo.reporte_padre)
        self.assertEqual(hijo.estado_analisis, 'SIN_ANALIZAR')
        self.assertTrue(
            EventoHistorial.objects.filter(registro=hijo, accion='DESVINCULACION').exists()
        )
        self.assertTrue(
            EventoHistorial.objects.filter(registro=padre, accion='DESVINCULACION').exists()
        )

        # Al reanalizar un reporte ya desvinculado manualmente, no se vuelve a adherir al padre.
        payload = json.dumps({
            'categoria': 'Luminarias',
            'pertinencia_municipal': True,
            'nivel_urgencia': 'Alta',
            'resumen': 'Poste sin luz',
        })
        with patch('reportes.tasks.analizar_registro_con_gemini', return_value=payload):
            tarea_analizar_registro_gemini.apply(args=[hijo.pk])

        hijo.refresh_from_db()
        self.assertIsNone(hijo.reporte_padre)
        self.assertTrue(AnalisisMunicipal.objects.filter(registro=hijo).exists())

    def test_kpi_tiempo_clasificacion_y_hardening_seguridad(self):
        from datetime import timedelta
        from django.conf import settings as django_settings

        dom = Departamento.objects.get(nombre='Dirección de Obras Municipales (DOM)')
        reg = _crear_reporte(
            descripcion='Socavón en calzada de Alameda Manso de Velasco',
            estado_analisis='COMPLETADO',
        )
        analisis = AnalisisMunicipal.objects.create(
            registro=reg,
            prioridad='Alta',
            departamento_sugerido=dom,
            origen_clasificacion='IA',
            sector_afectado='Alameda',
            diagnostico_ia='Hundimiento en vía pública.',
        )
        t_fin = reg.fecha + timedelta(seconds=6)
        AnalisisMunicipal.objects.filter(pk=analisis.pk).update(fecha_analisis=t_fin)

        self.client.force_login(self.staff)
        resp_kpis = self.client.get(reverse('api_kpis'))
        self.assertEqual(resp_kpis.status_code, 200)
        kpis = resp_kpis.json()
        self.assertEqual(kpis['t_clasificacion_muestras'], 1)
        self.assertEqual(kpis['t_clasificacion_seg'], 6.0)
        self.assertTrue(kpis['t_clasificacion_cumple_sla'])
        self.assertGreater(kpis['reduccion_t_clasificacion'], 99.9)

        resp_panel = self.client.get(reverse('lista_ubicaciones'))
        self.assertEqual(resp_panel.status_code, 200)
        self.assertContains(resp_panel, 'Tiempo clasificación (T_clasif.)')
        self.assertContains(resp_panel, '6,0 s')

        # Hardening OWASP y configuración SMTP vía settings
        self.assertTrue(django_settings.SESSION_COOKIE_HTTPONLY)
        self.assertTrue(django_settings.SECURE_CONTENT_TYPE_NOSNIFF)
        self.assertEqual(django_settings.X_FRAME_OPTIONS, 'DENY')
        self.assertEqual(resp_panel.headers.get('X-Frame-Options'), 'DENY')
        self.assertEqual(resp_panel.headers.get('X-Content-Type-Options'), 'nosniff')
        self.assertTrue(hasattr(django_settings, 'EMAIL_HOST'))
        self.assertTrue(hasattr(django_settings, 'EMAIL_PORT'))
        self.assertTrue(hasattr(django_settings, 'EMAIL_USE_TLS'))

    def test_cloud_readiness_healthcheck_storage_y_gemini_configurable(self):
        from types import SimpleNamespace
        from unittest.mock import PropertyMock
        from .privacidad import anonimizar_campo_en_sitio
        from .services import analizar_registro_con_gemini

        # 1. Endpoint /health/ público para Docker / balanceadores
        resp_health = self.client.get(reverse('healthcheck'))
        self.assertEqual(resp_health.status_code, 200)
        self.assertEqual(resp_health.json(), {'status': 'ok', 'database': 'ok'})

        # 2. Imagen grande (2000x1000) simulando storage remoto (sin .path local)
        reg = _crear_reporte(
            descripcion='Bache grande en Av. Alemania',
            imagen=_archivo_imagen('bache_grande.jpg', ancho=2000, alto=1000),
            email_contacto='vecino@curico.local',
        )

        dom = Departamento.objects.get(nombre='Dirección de Obras Municipales (DOM)')
        dom.email_notificaciones = 'dom@curico.local'
        dom.save(update_fields=['email_notificaciones'])
        analisis = AnalisisMunicipal.objects.create(
            registro=reg,
            prioridad='Alta',
            departamento_sugerido=dom,
            departamento_asignado=dom,
            diagnostico_ia='Bache en calzada.',
            foto_cierre=SimpleUploadedFile(
                'cierre.jpg', _bytes_imagen(color=(20, 160, 80)), content_type='image/jpeg'
            ),
        )

        # 3. Verificar analizar_registro_con_gemini, correos, privacidad y deduplicación con .path bloqueado
        resp_mock = SimpleNamespace(
            text='{"categoria":"Tránsito","pertinencia_municipal":true,"nivel_urgencia":"Alta","resumen":"OK"}',
            candidates=[],
        )
        prop_patch = patch(
            'django.db.models.fields.files.FieldFile.path',
            new_callable=PropertyMock,
            side_effect=NotImplementedError('S3 remoto'),
        )
        with (
            prop_patch,
            override_settings(GEMINI_MODEL='gemini-test-flash', GEMINI_MAX_IMAGE_PX=1024),
            patch('reportes.services.genai.Client') as mock_client_cls,
        ):
            mock_gen = mock_client_cls.return_value.models.generate_content
            mock_gen.return_value = resp_mock

            salida = analizar_registro_con_gemini(reg)
            self.assertIn('Tránsito', salida)
            llamada_kwargs = mock_gen.call_args.kwargs
            self.assertEqual(llamada_kwargs['model'], 'gemini-test-flash')
            img_enviada = llamada_kwargs['contents'][0]
            self.assertLessEqual(max(img_enviada.size), 1024)

            mail.outbox.clear()
            self.assertTrue(
                enviar_correo_asignacion(reg, analisis, dom, 'http://curico.local/detalle/1/')
            )
            self.assertTrue(
                enviar_correo_cierre(reg, analisis, 'http://curico.local/seguimiento/')
            )
            self.assertEqual(len(mail.outbox), 2)
            self.assertEqual(len(mail.outbox[0].attachments), 1)
            self.assertEqual(len(mail.outbox[1].attachments), 1)

            self.assertEqual(anonimizar_campo_en_sitio(reg.imagen), 0)
            sim = similitud_visual_imagenes(reg.imagen, reg.imagen)
            self.assertIsNotNone(sim)
            self.assertGreater(sim, 0.9)

    def test_correos_html_curico_y_aceptacion_con_comprobante_pdf(self):
        from .notificaciones import enviar_correo_moderacion

        dom = Departamento.objects.get(nombre='Dirección de Obras Municipales (DOM)')
        dom.email_notificaciones = 'obras@curico.local'
        dom.save(update_fields=['email_notificaciones'])

        reg = _crear_reporte(
            descripcion='Socavón en calle Carmen con Yungay',
            email_contacto='ciudadano@curico.local',
            estado_analisis='COMPLETADO',
        )
        analisis = AnalisisMunicipal.objects.create(
            registro=reg,
            prioridad='Alta',
            departamento_sugerido=dom,
            origen_clasificacion='IA',
            sector_afectado='Calzada centro',
            diagnostico_ia='Socavón en calzada.',
        )

        # 1. Al aceptar formalmente (recepcionar) se envía correo HTML con el PDF adjunto
        mail.outbox.clear()
        self.client.force_login(self.staff)
        resp = self.client.post(
            reverse('detalle_ubicacion', args=[reg.pk]),
            {'accion': 'recepcionar'},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        msg_rec = mail.outbox[0]
        self.assertEqual(msg_rec.to, ['ciudadano@curico.local'])
        self.assertNotIn(reg.folio, msg_rec.subject)
        self.assertNotIn(reg.folio, msg_rec.body)
        self.assertIn(reg.codigo_seguimiento, msg_rec.body)
        self.assertEqual(len(msg_rec.alternatives), 1)
        html_rec, mime_rec = msg_rec.alternatives[0]
        self.assertEqual(mime_rec, 'text/html')
        self.assertIn('Ilustre Municipalidad de Curicó', html_rec)
        self.assertNotIn(reg.folio, html_rec)
        self.assertIn(reg.codigo_seguimiento, html_rec)
        self.assertIn('REPORTE ACEPTADO', html_rec)
        self.assertEqual(len(msg_rec.attachments), 1)
        nombre_pdf, bytes_pdf, mime_pdf = msg_rec.attachments[0]
        self.assertEqual(nombre_pdf, f'comprobante_{reg.codigo_seguimiento}.pdf')
        self.assertEqual(mime_pdf, 'application/pdf')
        self.assertTrue(bytes_pdf.startswith(b'%PDF'))

        # 2. Asignación y cierre incluyen alternativa HTML institucional sin exponer folio
        mail.outbox.clear()
        self.assertTrue(
            enviar_correo_asignacion(reg, analisis, dom, 'https://reportes.curico.cl/detalle/1/')
        )
        analisis.foto_cierre = _archivo_imagen('cierre_ok.jpg')
        analisis.observaciones_cierre = 'Calzada reparada.'
        analisis.save(update_fields=['foto_cierre', 'observaciones_cierre'])
        self.assertTrue(
            enviar_correo_cierre(reg, analisis, 'https://reportes.curico.cl/seguimiento/')
        )
        self.assertEqual(len(mail.outbox), 2)
        self.assertNotIn(reg.folio, mail.outbox[0].subject)
        self.assertNotIn(reg.folio, mail.outbox[0].body)
        self.assertNotIn(reg.folio, mail.outbox[0].alternatives[0][0])
        self.assertEqual(mail.outbox[0].alternatives[0][1], 'text/html')
        self.assertIn('Ilustre Municipalidad de Curicó', mail.outbox[0].alternatives[0][0])
        self.assertNotIn(reg.folio, mail.outbox[1].subject)
        self.assertNotIn(reg.folio, mail.outbox[1].body)
        self.assertNotIn(reg.folio, mail.outbox[1].alternatives[0][0])
        self.assertEqual(mail.outbox[1].alternatives[0][1], 'text/html')
        self.assertIn('CASO RESUELTO', mail.outbox[1].alternatives[0][0])

        # 3. Moderación con SITE_URL incluye enlace de seguimiento en texto y HTML sin folio
        mail.outbox.clear()
        reg_mod = _crear_reporte(
            descripcion='Texto ofensivo contra persona',
            email_contacto='vecino_mod@curico.local',
            estado_analisis='SIN_ANALIZAR',
        )
        payload_mod = json.dumps({
            'categoria': 'Moderación',
            'pertinencia_municipal': False,
            'nivel_urgencia': 'Baja',
            'resumen': 'Lenguaje ofensivo no permitido.',
            'motivo_descarte': 'MODERACION',
        })
        with (
            override_settings(SITE_URL='https://reportes.curico.cl'),
            patch('reportes.tasks.analizar_registro_con_gemini', return_value=payload_mod),
        ):
            tarea_analizar_registro_gemini.apply(args=[reg_mod.pk])

        self.assertEqual(len(mail.outbox), 1)
        msg_mod = mail.outbox[0]
        url_esp = f'https://reportes.curico.cl/seguimiento/?codigo={reg_mod.codigo_seguimiento}'
        self.assertNotIn(reg_mod.folio, msg_mod.subject)
        self.assertNotIn(reg_mod.folio, msg_mod.body)
        self.assertNotIn(reg_mod.folio, msg_mod.alternatives[0][0])
        self.assertIn(url_esp, msg_mod.body)
        self.assertIn(url_esp, msg_mod.alternatives[0][0])
        self.assertIn('RECHAZADO POR MODERACIÓN', msg_mod.alternatives[0][0])

    def test_aws_postgres_trigger_y_config_produccion(self):
        from importlib import import_module
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        mig_0016 = import_module('reportes.migrations.0016_folio_inmutable_y_estado_pendiente')
        schema_editor = MagicMock()
        schema_editor.connection = SimpleNamespace(vendor='postgresql')

        mig_0016.crear_triggers_folio_inmutable(None, schema_editor)
        self.assertEqual(schema_editor.execute.call_count, 3)
        sqls = [call.args[0] for call in schema_editor.execute.call_args_list]
        self.assertIn('CREATE OR REPLACE FUNCTION fn_proteger_folio_ubicacion', sqls[0])
        self.assertNotIn('CREATE TRIGGER', sqls[1])
        self.assertIn('DROP TRIGGER IF EXISTS', sqls[1])
        self.assertIn('CREATE TRIGGER trg_ubicacion_folio_inmutable', sqls[2])

        schema_editor.execute.reset_mock()
        mig_0016.eliminar_triggers_folio_inmutable(None, schema_editor)
        self.assertEqual(schema_editor.execute.call_count, 2)

        self.assertEqual(settings.STATIC_URL, '/static/')
        self.assertTrue(settings.CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP)
        self.assertEqual(settings.DATA_UPLOAD_MAX_MEMORY_SIZE, 15 * 1024 * 1024)

        from core.settings import _construir_opciones_s3

        opc_lab = _construir_opciones_s3(bucket_name='mi-bucket', region_name='us-east-1')
        self.assertEqual(opc_lab['bucket_name'], 'mi-bucket')
        self.assertNotIn('access_key', opc_lab)
        self.assertNotIn('secret_key', opc_lab)
        self.assertNotIn('security_token', opc_lab)

        opc_llaves = _construir_opciones_s3(
            bucket_name='mi-bucket',
            access_key='AKIATEST',
            secret_key='SECRETTEST',
            session_token='TOKENTEST',
        )
        self.assertEqual(opc_llaves['access_key'], 'AKIATEST')
        self.assertEqual(opc_llaves['secret_key'], 'SECRETTEST')
        self.assertEqual(opc_llaves['security_token'], 'TOKENTEST')
        self.assertIsNone(settings.AWS_S3_ENDPOINT_URL)
        self.assertIsNone(settings.AWS_ACCESS_KEY_ID)
        self.assertIsNone(settings.AWS_SECRET_ACCESS_KEY)

    def test_contingencia_manual_durante_procesamiento_y_recarga_30s(self):
        reg = _crear_reporte(
            direccion='Camino Santa Julia, Curicó',
            latitud=Decimal('-34.985123'),
            longitud=Decimal('-71.239456'),
            descripcion='Cables caídos frente a la plaza',
            estado_analisis='PROCESANDO',
        )
        self.client.force_login(self.staff)

        url_detalle = reverse('detalle_ubicacion', args=[reg.pk])
        resp_lista = self.client.get(reverse('lista_ubicaciones'))
        self.assertEqual(resp_lista.status_code, 200)
        self.assertContains(resp_lista, f'href="{url_detalle}"')
        self.assertNotContains(resp_lista, 'Trabajando...')
        self.assertContains(resp_lista, '30000')

        resp_detalle = self.client.get(url_detalle)
        self.assertEqual(resp_detalle.status_code, 200)
        self.assertContains(resp_detalle, reg.imagen.url)
        self.assertContains(resp_detalle, 'Datos del reporte ciudadano')
        self.assertContains(resp_detalle, 'Camino Santa Julia, Curicó')
        self.assertContains(resp_detalle, '-34,985123')
        self.assertContains(resp_detalle, '-71,239456')
        self.assertContains(resp_detalle, 'Cables caídos frente a la plaza')
        self.assertContains(resp_detalle, 'id="form-clasificacion-manual"')
        self.assertContains(resp_detalle, '30000')

        depto = Departamento.objects.get(nombre='Dirección de Obras Municipales (DOM)')
        resp_manual = self.client.post(
            url_detalle,
            {
                'accion': 'clasificar_manual',
                'departamento': depto.pk,
                'prioridad': 'Alta',
                'sector_afectado': 'Poste y cableado en vereda',
                'diagnostico': 'Clasificación manual realizada durante espera IA.',
            },
        )
        self.assertEqual(resp_manual.status_code, 302)
        reg.refresh_from_db()
        self.assertEqual(reg.estado_analisis, 'COMPLETADO')
        self.assertEqual(reg.analisis.origen_clasificacion, 'MANUAL')
        self.assertEqual(reg.analisis.departamento_sugerido, depto)

        with patch('reportes.tasks.analizar_registro_con_gemini') as mock_gemini:
            resultado_tarea = tarea_analizar_registro_gemini.apply(args=[reg.pk]).result
        mock_gemini.assert_not_called()
        self.assertIn('OMITIDO', resultado_tarea)
        reg.refresh_from_db()
        self.assertEqual(reg.estado_analisis, 'COMPLETADO')
        self.assertEqual(reg.analisis.origen_clasificacion, 'MANUAL')
        self.assertEqual(reg.analisis.departamento_sugerido, depto)

        reg_pendiente = _crear_reporte(estado_analisis='PENDIENTE_ANALISIS')
        resp_seg = self.client.get(reverse('seguimiento'), {'codigo': reg_pendiente.codigo_seguimiento})
        self.assertEqual(resp_seg.status_code, 200)
        self.assertContains(resp_seg, '30000')





