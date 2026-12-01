"""
Deduplicación espacial y semántica de reportes (ERS-RF-05).

Un mismo problema (por ejemplo, un bache) puede ser reportado por muchas
personas. Para no enviar varias cuadrillas al mismo lugar, un reporte nuevo
se "adhiere" al expediente original cuando cumple TODO lo siguiente:

  - está a menos de DEDUPLICACION_RADIO_METROS del original (30 m por defecto),
  - fue enviado dentro de la ventana de DEDUPLICACION_VENTANA_HORAS (72 h),
  - la IA lo asignó al MISMO departamento,
  - sus descripciones son semánticamente compatibles (si ambas existen), y
  - el original aún no está cerrado (si ya se resolvió, un reporte nuevo
    significa que el problema volvió y merece su propio expediente).
"""

from collections import Counter
from datetime import timedelta
from io import BytesIO
import math
from pathlib import Path
import re
import unicodedata

import cv2
from django.conf import settings
from django.db.models import Q
import numpy as np
from PIL import Image, ImageOps

from .geo import distancia_metros

_STOPWORDS_ES = frozenset({
    'a', 'al', 'ante', 'bajo', 'con', 'contra', 'de', 'del', 'desde', 'el',
    'ella', 'ellas', 'ellos', 'en', 'entre', 'era', 'es', 'esa', 'ese', 'eso',
    'esta', 'este', 'esto', 'fue', 'ha', 'hacia', 'hasta', 'hay', 'la', 'las',
    'le', 'les', 'lo', 'los', 'mas', 'me', 'mi', 'muy', 'no', 'nos', 'o',
    'para', 'pero', 'por', 'que', 'se', 'sin', 'sobre', 'su', 'sus', 'te',
    'un', 'una', 'unas', 'uno', 'unos', 'y', 'ya',
})


def _normalizar_palabras(texto):
    """Extrae tokens alfanuméricos normalizados (sin tildes ni stopwords)."""
    limpio = (
        unicodedata.normalize('NFKD', str(texto or ''))
        .encode('ascii', 'ignore')
        .decode()
        .lower()
    )
    tokens = re.findall(r'[a-z0-9]{2,}', limpio)
    return [t for t in tokens if t not in _STOPWORDS_ES]


def _trigrama_coseno(texto_a, texto_b):
    """Similitud coseno sobre trigramas de caracteres (tolera plurales/variantes)."""
    def _trigramas(t):
        s = ' '.join(_normalizar_palabras(t))
        if len(s) < 3:
            return Counter([s]) if s else Counter()
        return Counter(s[i:i + 3] for i in range(len(s) - 2))

    va, vb = _trigramas(texto_a), _trigramas(texto_b)
    if not va or not vb:
        return 0.0
    comunes = set(va) & set(vb)
    producto = sum(va[k] * vb[k] for k in comunes)
    norma = math.sqrt(sum(v * v for v in va.values())) * math.sqrt(sum(v * v for v in vb.values()))
    return (producto / norma) if norma else 0.0


def similitud_semantica(texto_a, texto_b):
    """
    Calcula un puntaje determinista de similitud textual entre 0.0 y 1.0
    combinando coincidencia de raíces léxicas (Jaccard) y coseno de trigramas.
    """
    tok_a = _normalizar_palabras(texto_a)
    tok_b = _normalizar_palabras(texto_b)
    if not tok_a or not tok_b:
        return 0.0

    raices_a = {t[:4] for t in tok_a}
    raices_b = {t[:4] for t in tok_b}
    jaccard_raices = len(raices_a & raices_b) / len(raices_a | raices_b)
    coseno = _trigrama_coseno(texto_a, texto_b)
    return round(0.6 * jaccard_raices + 0.4 * coseno, 4)


def _texto_reporte(registro):
    """Construye el texto descriptivo de un reporte existente para comparar."""
    partes = [registro.descripcion or '']
    analisis = getattr(registro, 'analisis', None)
    if analisis is not None:
        if analisis.sector_afectado and analisis.sector_afectado != 'No especificado':
            partes.append(analisis.sector_afectado)
        if analisis.diagnostico_ia:
            partes.append(analisis.diagnostico_ia)
    return ' '.join(p.strip() for p in partes if p and p.strip())


def _cargar_rgb(origen):
    """Abre de forma segura un FieldFile, ruta o bytes como arreglo RGB uint8."""
    if not origen:
        return None
    img = None
    try:
        if isinstance(origen, bytes):
            img = Image.open(BytesIO(origen))
        elif isinstance(origen, (str, Path)):
            img = Image.open(origen)
        else:
            try:
                ruta = getattr(origen, 'path', None)
            except (NotImplementedError, ValueError, AttributeError):
                ruta = None
            if ruta and Path(ruta).exists():
                img = Image.open(ruta)
            elif hasattr(origen, 'open'):
                with origen.open('rb') as fh:
                    datos = fh.read()
                if not datos:
                    return None
                img = Image.open(BytesIO(datos))
            else:
                pos = origen.tell() if hasattr(origen, 'tell') else None
                if hasattr(origen, 'seek'):
                    origen.seek(0)
                datos = origen.read()
                if pos is not None and hasattr(origen, 'seek'):
                    origen.seek(pos)
                if not datos:
                    return None
                img = Image.open(BytesIO(datos))
        img = ImageOps.exif_transpose(img).convert('RGB')
        return np.asarray(img, dtype=np.uint8)
    except Exception:
        return None
    finally:
        if img is not None:
            img.close()


def _dhash_bits(rgb_arr):
    """Calcula el hash perceptual de gradientes horizontales (64 bits)."""
    gris = Image.fromarray(rgb_arr).convert('L').resize((9, 8), Image.Resampling.LANCZOS)
    arr = np.asarray(gris, dtype=np.int16)
    return arr[:, 1:] > arr[:, :-1]


def _similitud_histograma_hsv(rgb_a, rgb_b):
    """Correlación de histogramas HSV (color y luminancia) normalizada a [0.0, 1.0]."""
    hsv_a = cv2.cvtColor(cv2.resize(rgb_a, (128, 128)), cv2.COLOR_RGB2HSV)
    hsv_b = cv2.cvtColor(cv2.resize(rgb_b, (128, 128)), cv2.COLOR_RGB2HSV)

    hist_hs_a = cv2.calcHist([hsv_a], [0, 1], None, [24, 16], [0, 180, 0, 256])
    hist_hs_b = cv2.calcHist([hsv_b], [0, 1], None, [24, 16], [0, 180, 0, 256])
    cv2.normalize(hist_hs_a, hist_hs_a, alpha=0, beta=1, norm_type=cv2.NORM_MINMAX)
    cv2.normalize(hist_hs_b, hist_hs_b, alpha=0, beta=1, norm_type=cv2.NORM_MINMAX)
    corr_hs = cv2.compareHist(hist_hs_a, hist_hs_b, cv2.HISTCMP_CORREL)

    hist_v_a = cv2.calcHist([hsv_a], [2], None, [16], [0, 256])
    hist_v_b = cv2.calcHist([hsv_b], [2], None, [16], [0, 256])
    cv2.normalize(hist_v_a, hist_v_a, alpha=0, beta=1, norm_type=cv2.NORM_MINMAX)
    cv2.normalize(hist_v_b, hist_v_b, alpha=0, beta=1, norm_type=cv2.NORM_MINMAX)
    corr_v = cv2.compareHist(hist_v_a, hist_v_b, cv2.HISTCMP_CORREL)

    return max(0.0, min(1.0, (corr_hs + corr_v) / 2.0))


def _redimensionar_max(gris, lado_max=320):
    """Redimensiona una imagen en escala de grises respetando su relación de aspecto."""
    h, w = gris.shape[:2]
    mayor = max(h, w)
    if mayor <= lado_max:
        return gris
    escala = lado_max / float(mayor)
    return cv2.resize(gris, (max(1, int(w * escala)), max(1, int(h * escala))))


def similitud_visual_imagenes(imagen_a, imagen_b):
    """
    Estima la similitud visual entre dos imágenes en [0.0, 1.0] combinando
    dHash perceptual, correlación de histograma HSV y rasgos locales ORB.
    Devuelve None si alguna imagen no está disponible o no puede leerse.
    """
    rgb_a = _cargar_rgb(imagen_a)
    rgb_b = _cargar_rgb(imagen_b)
    if rgb_a is None or rgb_b is None:
        return None

    dhash_raw = float(np.mean(_dhash_bits(rgb_a) == _dhash_bits(rgb_b)))
    dhash_adj = max(0.0, (dhash_raw - 0.5) * 2.0)
    hist_sim = _similitud_histograma_hsv(rgb_a, rgb_b)

    gris_a = _redimensionar_max(cv2.cvtColor(rgb_a, cv2.COLOR_RGB2GRAY))
    gris_b = _redimensionar_max(cv2.cvtColor(rgb_b, cv2.COLOR_RGB2GRAY))
    orb = cv2.ORB_create(nfeatures=400)
    kp_a, desc_a = orb.detectAndCompute(gris_a, None)
    kp_b, desc_b = orb.detectAndCompute(gris_b, None)

    if (
        desc_a is not None
        and desc_b is not None
        and len(kp_a) >= 15
        and len(kp_b) >= 15
    ):
        matcher = cv2.BFMatcher(cv2.NORM_HAMMING)
        pares = matcher.knnMatch(desc_a, desc_b, k=2)
        buenos = [m for par in pares if len(par) == 2 for m, n in (par,) if m.distance < 0.75 * n.distance]
        good_ratio = len(buenos) / float(min(len(kp_a), len(kp_b)))
        orb_score = min(1.0, good_ratio / 0.25)
        score = 0.40 * dhash_adj + 0.30 * hist_sim + 0.30 * orb_score
    else:
        a32 = cv2.resize(rgb_a, (32, 32)).astype(np.float32)
        b32 = cv2.resize(rgb_b, (32, 32)).astype(np.float32)
        rgb_sim = 1.0 - float(np.mean(np.abs(a32 - b32))) / 255.0
        score = 0.50 * hist_sim + 0.35 * rgb_sim + 0.15 * dhash_adj

    return round(float(max(0.0, min(1.0, score))), 4)


def elegir_padre(candidatos, latitud, longitud, radio_metros):
    """
    De una lista de candidatos (objetos con .latitud y .longitud), devuelve
    (el más cercano dentro del radio, su distancia en metros), o (None, None).
    """
    mejor, mejor_distancia = None, None
    for candidato in candidatos:
        distancia = distancia_metros(latitud, longitud, candidato.latitud, candidato.longitud)
        if distancia <= radio_metros and (mejor is None or distancia < mejor_distancia):
            mejor, mejor_distancia = candidato, distancia
    return mejor, mejor_distancia


def buscar_reporte_padre(registro, departamento, texto_nuevo=None):
    """
    Busca el expediente original al que podría adherirse 'registro'.
    Exige cercanía geográfica, coincidencia temporal y temática, similitud
    textual y compatibilidad visual de fotografías para evitar agrupar
    reportes distintos sobre la misma falla general.
    Devuelve (padre, distancia_en_metros) o (None, None).
    """
    from .models import UbicacionFotografica  # import local: evita ciclos

    radio = getattr(settings, 'DEDUPLICACION_RADIO_METROS', 30)
    horas = getattr(settings, 'DEDUPLICACION_VENTANA_HORAS', 72)
    umbral_semantico = getattr(settings, 'DEDUPLICACION_UMBRAL_SEMANTICO', 0.25)
    umbral_visual = getattr(settings, 'DEDUPLICACION_UMBRAL_VISUAL', 0.55)

    candidatos_qs = (
        UbicacionFotografica.objects
        .filter(
            Q(analisis__departamento_asignado=departamento)
            | Q(
                analisis__departamento_asignado__isnull=True,
                analisis__departamento_sugerido=departamento,
            ),
            reporte_padre__isnull=True,                       # solo expedientes originales
            fecha__gte=registro.fecha - timedelta(hours=horas),
            fecha__lte=registro.fecha + timedelta(hours=horas),
        )
        .exclude(pk=registro.pk)
        .exclude(analisis__estado='TERMINADO')
        .select_related('analisis')
        .order_by('fecha', 'pk')
    )

    texto_base = (texto_nuevo if texto_nuevo is not None else (registro.descripcion or '')).strip()
    candidatos = []
    for cand in candidatos_qs:
        texto_cand = _texto_reporte(cand)
        if texto_base and texto_cand:
            if similitud_semantica(texto_base, texto_cand) < umbral_semantico:
                continue
        if registro.imagen and cand.imagen:
            sim_img = similitud_visual_imagenes(registro.imagen, cand.imagen)
            if sim_img is not None and sim_img < umbral_visual:
                continue
        candidatos.append(cand)

    return elegir_padre(candidatos, registro.latitud, registro.longitud, radio)
