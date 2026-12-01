"""
Evaluación reproducible de precisión IA sobre un Golden Set etiquetado
(Sección 12.1.e del informe — GeoReportes Curicó).

Aislamiento:
- Crea una base SQLite temporal y un MEDIA_ROOT temporal antes de llamar a
  django.setup(), por lo que NUNCA lee ni modifica db.sqlite3 ni media/.
- En --modo simulado (por defecto) valida todo el pipeline interno
  (parsear_respuesta_gemini, alias de direcciones, moderación, derivaciones
  externas y persistencia en BD) sin consumir cuota externa.
- En --modo real invoca la API real de Gemini configurada en GEMINI_API_KEY.
"""
import argparse
import io
import json
import os
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from unittest.mock import patch

from PIL import Image

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))


def _crear_imagen_prueba(color_rgb=(45, 95, 145)):
    """Genera un JPEG válido en memoria para adjuntar al registro temporal."""
    buf = io.BytesIO()
    img = Image.new('RGB', (256, 192), color=color_rgb)
    img.save(buf, format='JPEG', quality=85)
    buf.seek(0)
    return buf.getvalue()


def _etiqueta_obtenida(registro):
    """Traduce el resultado persistido en BD a una etiqueta comparable."""
    from reportes.models import AnalisisMunicipal, ReporteFallido

    registro.refresh_from_db()
    origen = registro.reporte_padre or registro
    analisis = (
        AnalisisMunicipal.objects.select_related('departamento_sugerido')
        .filter(registro_id=origen.pk)
        .first()
    )
    if analisis is not None:
        return analisis.departamento_sugerido.nombre

    fallido = ReporteFallido.objects.filter(foto=registro.imagen.name).first()
    if fallido is not None:
        if fallido.tipo_derivacion:
            return fallido.tipo_derivacion
        return fallido.motivo_descarte

    return 'SIN_RESULTADO'


def ejecutar_evaluacion(dataset_path, modo, imagenes_dir, min_accuracy, min_recall_emerg):
    """Ejecuta el Golden Set sobre una BD aislada y calcula accuracy y recall."""
    with tempfile.TemporaryDirectory(
        prefix='georeportes_golden_', ignore_cleanup_errors=True
    ) as tmpdir:
        tmp_path = Path(tmpdir)
        temp_db = tmp_path / 'golden_set.sqlite3'
        temp_media = tmp_path / 'media'
        temp_media.mkdir(parents=True, exist_ok=True)

        # Configurar BD aislada ANTES de django.setup()
        os.environ['DB_ENGINE'] = 'django.db.backends.sqlite3'
        os.environ['DB_NAME'] = str(temp_db)
        os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'core.settings')

        import django
        from django.conf import settings
        from django.core.files.base import ContentFile
        from django.core.management import call_command
        from django.db import connections
        from django.test import override_settings

        django.setup()

        assert Path(settings.DATABASES['default']['NAME']).resolve() == temp_db.resolve(), (
            'Seguridad: evaluar_golden_set.py debe ejecutarse contra una BD temporal.'
        )

        try:
            call_command('migrate', verbosity=0)

            from reportes.models import UbicacionFotografica
            from reportes.tasks import tarea_analizar_registro_gemini

            casos = json.loads(Path(dataset_path).read_text(encoding='utf-8'))
            resultados = []

            with override_settings(
                MEDIA_ROOT=str(temp_media),
                EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                GEOFENCING_ACTIVO=False,
            ):
                for idx, caso in enumerate(casos):
                    img_bytes = None
                    if imagenes_dir and caso.get('imagen'):
                        ruta_img = Path(imagenes_dir) / caso['imagen']
                        if ruta_img.is_file():
                            img_bytes = ruta_img.read_bytes()
                    if img_bytes is None:
                        img_bytes = _crear_imagen_prueba(
                            color_rgb=(30 + (idx * 7) % 180, 90, 140)
                        )

                    registro = UbicacionFotografica(
                        descripcion=caso['descripcion'],
                        latitud=caso.get('lat', -34.9854),
                        longitud=caso.get('lng', -71.2394),
                        email_contacto='evaluacion@curico.local',
                        estado_analisis='SIN_ANALIZAR',
                    )
                    registro.imagen.save(
                        f"{caso['id'].lower()}.jpg",
                        ContentFile(img_bytes),
                        save=False,
                    )
                    registro.save()

                    if modo == 'simulado':
                        payload = json.dumps(
                            caso['respuesta_ia_simulada'],
                            ensure_ascii=False,
                        )
                        with patch(
                            'reportes.tasks.analizar_registro_con_gemini',
                            return_value=payload,
                        ):
                            tarea_analizar_registro_gemini.apply(args=[registro.pk])
                    else:
                        tarea_analizar_registro_gemini.apply(args=[registro.pk])

                    obtenida = _etiqueta_obtenida(registro)
                    esperada = caso['etiqueta_esperada']
                    resultados.append({
                        'id': caso['id'],
                        'esperada': esperada,
                        'obtenida': obtenida,
                        'acierto': obtenida == esperada,
                        'es_emergencia': bool(caso.get('es_emergencia', False)),
                    })
        finally:
            connections.close_all()

        total = len(resultados)
        aciertos = sum(1 for r in resultados if r['acierto'])
        accuracy = (aciertos / total) * 100.0 if total else 0.0

        emergencias = [r for r in resultados if r['es_emergencia']]
        emerg_ok = sum(1 for r in emergencias if r['acierto'])
        recall_emerg = (
            (emerg_ok / len(emergencias)) * 100.0 if emergencias else 100.0
        )

        # Matriz por clase (TP / FP / FN)
        clases = sorted({r['esperada'] for r in resultados} | {r['obtenida'] for r in resultados})
        tp = defaultdict(int)
        fp = defaultdict(int)
        fn = defaultdict(int)
        for r in resultados:
            esp, obt = r['esperada'], r['obtenida']
            if esp == obt:
                tp[esp] += 1
            else:
                fn[esp] += 1
                fp[obt] += 1

        print(f"=== Evaluación Golden Set ({modo}) ===")
        print(f"Dataset: {dataset_path} ({total} casos)")
        print(f"Accuracy global: {accuracy:.2f}% ({aciertos}/{total}) [meta >= {min_accuracy:.1f}%]")
        print(
            f"Recall emergencias: {recall_emerg:.2f}% ({emerg_ok}/{len(emergencias)}) "
            f"[meta >= {min_recall_emerg:.1f}%]"
        )
        print("\nMétricas por clase:")
        for clase in clases:
            c_tp = tp[clase]
            c_fp = fp[clase]
            c_fn = fn[clase]
            prec = (c_tp / (c_tp + c_fp)) * 100.0 if (c_tp + c_fp) else 0.0
            rec = (c_tp / (c_tp + c_fn)) * 100.0 if (c_tp + c_fn) else 0.0
            print(
                f"  - {clase:40s} | TP={c_tp:2d} FP={c_fp:2d} FN={c_fn:2d} | "
                f"Prec={prec:5.1f}% Rec={rec:5.1f}%"
            )

        errores = [r for r in resultados if not r['acierto']]
        if errores:
            print("\nDesaciertos detectados:")
            for err in errores:
                print(
                    f"  * {err['id']}: esperado='{err['esperada']}' "
                    f"obtenido='{err['obtenida']}'"
                )

        cumple = accuracy >= min_accuracy and recall_emerg >= min_recall_emerg
        return 0 if cumple else 1


def main():
    """Punto de entrada CLI para correr la evaluación del Golden Set."""
    parser = argparse.ArgumentParser(
        description='Evalúa precisión del clasificador IA sobre un Golden Set.'
    )
    parser.add_argument(
        '--dataset',
        default=str(BASE_DIR / 'scripts' / 'golden_set_ejemplo.json'),
        help='Ruta al archivo JSON con los casos etiquetados.',
    )
    parser.add_argument(
        '--modo',
        choices=['simulado', 'real'],
        default='simulado',
        help='simulado (offline sin cuota) o real (llama a Gemini API).',
    )
    parser.add_argument(
        '--imagenes-dir',
        default='',
        help='Directorio opcional con fotografías reales referenciadas en el dataset.',
    )
    parser.add_argument(
        '--min-accuracy',
        type=float,
        default=90.0,
        help='Umbral mínimo de accuracy global (%%).',
    )
    parser.add_argument(
        '--min-recall-emergencias',
        type=float,
        default=95.0,
        help='Umbral mínimo de recall para emergencias externas (%%).',
    )
    args = parser.parse_args()
    raise SystemExit(
        ejecutar_evaluacion(
            dataset_path=args.dataset,
            modo=args.modo,
            imagenes_dir=args.imagenes_dir or None,
            min_accuracy=args.min_accuracy,
            min_recall_emerg=args.min_recall_emergencias,
        )
    )


if __name__ == '__main__':
    main()
