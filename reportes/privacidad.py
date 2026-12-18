"""
Anonimización local de rostros y patentes vehiculares en imágenes (ERS-RNF-04).

Utiliza clasificadores Haar de OpenCV ejecutados localmente (sin servicios
externos) y Pillow para eliminar metadatos EXIF antes de publicar o enviar
fotografías de cierre a ciudadanos.
"""

from io import BytesIO
import logging
import os

import cv2
from django.core.files.base import ContentFile
import numpy as np
from PIL import Image, ImageOps

logger = logging.getLogger(__name__)

_CASCADES_DIR = getattr(getattr(cv2, 'data', None), 'haarcascades', '')

_MAX_DETECT_DIM = 1280

_FACE_CASCADE_FILES = (
    'haarcascade_frontalface_default.xml',
    'haarcascade_frontalface_alt2.xml',
    'haarcascade_frontalface_alt.xml',
    'haarcascade_profileface.xml',
)
_PLATE_CASCADE_FILES = (
    'haarcascade_russian_plate_number.xml',
    'haarcascade_license_plate_rus_16stages.xml',
)

_CASCADES_CACHE = None


def _cargar_cascades():
    """Carga y cachea los clasificadores Haar para rostros y patentes."""
    global _CASCADES_CACHE
    if _CASCADES_CACHE is not None:
        return _CASCADES_CACHE

    rostros = []
    patentes = []
    if _CASCADES_DIR and os.path.isdir(_CASCADES_DIR):
        for nombre in _FACE_CASCADE_FILES:
            ruta = os.path.join(_CASCADES_DIR, nombre)
            if os.path.isfile(ruta):
                clf = cv2.CascadeClassifier(ruta)
                if not clf.empty():
                    rostros.append((nombre, clf))
        for nombre in _PLATE_CASCADE_FILES:
            ruta = os.path.join(_CASCADES_DIR, nombre)
            if os.path.isfile(ruta):
                clf = cv2.CascadeClassifier(ruta)
                if not clf.empty():
                    patentes.append((nombre, clf))

    _CASCADES_CACHE = (rostros, patentes)
    return _CASCADES_CACHE


def _aplicar_clahe(gris):
    """Mejora el contraste local con CLAHE para tolerar sombras y contraluz."""
    clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
    return clahe.apply(gris)


def _es_patente_valida(roi_raw, roi_clahe):
    """
    Valida que un recorte candidato tenga rasgos reales de placa patente
    (contraste bimodal fondo claro/caracteres oscuros, transiciones de texto y
    múltiples componentes con proporción de carácter), descartando sombras,
    cielo, muros, parachoques o asfalto.
    """
    if roi_raw.size == 0:
        return False
    h, w = roi_raw.shape[:2]
    if w < 36 or h < 12:
        return False
    if float(np.std(roi_raw)) < 32.0:
        return False
    if float(np.mean(roi_raw)) < 90.0 or float(np.mean(roi_clahe)) < 110.0:
        return False
    if float(np.mean(roi_raw >= 130)) < 0.30 or float(np.mean(roi_raw <= 90)) < 0.08:
        return False

    _, bin_inv = cv2.threshold(roi_raw, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    y_ini = int(h * 0.25)
    y_fin = max(y_ini + 1, int(h * 0.75))
    franja = bin_inv[y_ini:y_fin, :] > 0
    if franja.size == 0:
        return False
    transiciones = float(np.mean(np.sum(np.abs(np.diff(franja.astype(np.int16), axis=1)), axis=1)))
    if transiciones < 7.5:
        return False

    n_comp, _, stats, _ = cv2.connectedComponentsWithStats(bin_inv)
    chars = 0
    for idx in range(1, n_comp):
        cw = int(stats[idx, cv2.CC_STAT_WIDTH])
        ch = int(stats[idx, cv2.CC_STAT_HEIGHT])
        if 0.25 * h <= ch <= 0.85 * h and 0.03 * w <= cw <= 0.28 * w:
            chars += 1
    return chars >= 4


def _detectar_patentes_contornos(gris):
    """
    Heurística complementaria para detectar posibles placas patentes rectangulares
    claras con caracteres oscuros (formato chileno típico), incluso dentro de
    contornos de vehículos o con ligera inclinación.
    """
    alto, ancho = gris.shape[:2]
    if alto < 40 or ancho < 80:
        return []

    gris_clahe = _aplicar_clahe(gris)
    suave = cv2.GaussianBlur(gris_clahe, (5, 5), 0)
    bordes = cv2.Canny(suave, 60, 180)

    # Pasada 1: cierre morfológico sobre bordes Canny (RETR_LIST captura patentes dentro de parachoques)
    kernel_canny = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 3))
    cerrado_canny = cv2.morphologyEx(bordes, cv2.MORPH_CLOSE, kernel_canny)
    cnts_canny, _ = cv2.findContours(cerrado_canny, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)

    # Pasada 2: gradiente horizontal Sobel + umbral Otsu para agrupar caracteres verticales
    grad_x = cv2.Sobel(suave, cv2.CV_16S, 1, 0, ksize=3)
    abs_grad_x = cv2.convertScaleAbs(grad_x)
    _, bin_sobel = cv2.threshold(abs_grad_x, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    kernel_sobel = cv2.getStructuringElement(cv2.MORPH_RECT, (17, 3))
    cerrado_sobel = cv2.morphologyEx(bin_sobel, cv2.MORPH_CLOSE, kernel_sobel)
    cnts_sobel, _ = cv2.findContours(cerrado_sobel, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)

    regiones = []
    area_img = alto * ancho
    area_min = max(450, int(area_img * 0.0005))
    area_max = area_img * 0.18

    for cnt in list(cnts_canny) + list(cnts_sobel):
        x, y, w, h = cv2.boundingRect(cnt)
        if w < 36 or h < 12:
            continue
        area = w * h
        if area < area_min or area > area_max:
            continue

        _, (rw, rh), _ = cv2.minAreaRect(cnt)
        if min(rw, rh) <= 0:
            continue
        ratio_rot = max(rw, rh) / float(min(rw, rh))
        ratio_rect = w / float(h)
        if not (2.0 <= ratio_rot <= 5.2 and 1.5 <= ratio_rect <= 6.0):
            continue

        roi_clahe = gris_clahe[y:y + h, x:x + w]
        roi_raw = gris[y:y + h, x:x + w]
        roi_bordes = bordes[y:y + h, x:x + w]
        densidad_bordes = float(np.count_nonzero(roi_bordes)) / float(area)
        if 0.06 <= densidad_bordes <= 0.60 and _es_patente_valida(roi_raw, roi_clahe):
            regiones.append((int(x), int(y), int(w), int(h)))
    return regiones


def _fusionar_regiones(regiones, iou_umbral=0.25):
    """Unifica cajas solapadas o contenidas para evitar censuras fragmentadas."""
    cajas = [tuple(int(v) for v in r) for r in regiones if r[2] > 0 and r[3] > 0]
    cambiado = True
    while cambiado and len(cajas) > 1:
        cambiado = False
        nuevas = []
        usadas = [False] * len(cajas)
        for i in range(len(cajas)):
            if usadas[i]:
                continue
            x1, y1, w1, h1 = cajas[i]
            x2, y2 = x1 + w1, y1 + h1
            for j in range(i + 1, len(cajas)):
                if usadas[j]:
                    continue
                bx1, by1, bw, bh = cajas[j]
                bx2, by2 = bx1 + bw, by1 + bh
                ix1, iy1 = max(x1, bx1), max(y1, by1)
                ix2, iy2 = min(x2, bx2), min(y2, by2)
                if ix2 <= ix1 or iy2 <= iy1:
                    continue
                inter = float((ix2 - ix1) * (iy2 - iy1))
                area_a = float((x2 - x1) * (y2 - y1))
                area_b = float(bw * bh)
                union = area_a + area_b - inter
                iou = inter / union if union > 0 else 0.0
                contencion = inter / min(area_a, area_b)
                if iou >= iou_umbral or contencion >= 0.65:
                    x1, y1 = min(x1, bx1), min(y1, by1)
                    x2, y2 = max(x2, bx2), max(y2, by2)
                    usadas[j] = True
                    cambiado = True
            nuevas.append((x1, y1, x2 - x1, y2 - y1))
            usadas[i] = True
        cajas = nuevas
    return cajas


def detectar_regiones_sensibles(img_bgr):
    """
    Detecta rectángulos (x, y, w, h) de posibles rostros y patentes en una
    imagen BGR normalizando escala para conservar precisión en fotos grandes.
    """
    if img_bgr is None or img_bgr.size == 0:
        return []

    alto_orig, ancho_orig = img_bgr.shape[:2]
    lado_max = max(alto_orig, ancho_orig)
    escala = 1.0
    if lado_max > _MAX_DETECT_DIM:
        escala = _MAX_DETECT_DIM / float(lado_max)
        nuevo_w = max(1, int(round(ancho_orig * escala)))
        nuevo_h = max(1, int(round(alto_orig * escala)))
        img_det = cv2.resize(img_bgr, (nuevo_w, nuevo_h), interpolation=cv2.INTER_AREA)
    else:
        img_det = img_bgr

    gris_raw = cv2.cvtColor(img_det, cv2.COLOR_BGR2GRAY)
    gris = _aplicar_clahe(gris_raw)
    _, ancho_det = gris.shape[:2]

    rostros_clf, patentes_clf = _cargar_cascades()
    regiones = []

    for nombre, clf in rostros_clf:
        detectados = clf.detectMultiScale(
            gris, scaleFactor=1.08, minNeighbors=5, minSize=(20, 20)
        )
        for (x, y, w, h) in detectados:
            regiones.append((int(x), int(y), int(w), int(h)))
        if 'profileface' in nombre:
            gris_inv = cv2.flip(gris, 1)
            detectados_inv = clf.detectMultiScale(
                gris_inv, scaleFactor=1.08, minNeighbors=5, minSize=(20, 20)
            )
            for (x, y, w, h) in detectados_inv:
                regiones.append((int(ancho_det - x - w), int(y), int(w), int(h)))

    for _, clf in patentes_clf:
        detectados = clf.detectMultiScale(
            gris, scaleFactor=1.08, minNeighbors=4, minSize=(36, 12)
        )
        for (x, y, w, h) in detectados:
            xi, yi, wi, hi = int(x), int(y), int(w), int(h)
            if _es_patente_valida(gris_raw[yi:yi + hi, xi:xi + wi], gris[yi:yi + hi, xi:xi + wi]):
                regiones.append((xi, yi, wi, hi))

    regiones.extend(_detectar_patentes_contornos(gris_raw))

    # Re-escalar y recortar a los límites originales de la imagen
    validas = []
    inv_escala = 1.0 / escala
    for x, y, w, h in regiones:
        if w <= 0 or h <= 0:
            continue
        x_o = int(round(x * inv_escala))
        y_o = int(round(y * inv_escala))
        w_o = int(round(w * inv_escala))
        h_o = int(round(h * inv_escala))
        x0 = max(0, x_o)
        y0 = max(0, y_o)
        x1 = min(ancho_orig, x_o + w_o)
        y1 = min(alto_orig, y_o + h_o)
        if x1 > x0 and y1 > y0:
            validas.append((x0, y0, x1 - x0, y1 - y0))
    return _fusionar_regiones(validas)


def difuminar_regiones(img_bgr, regiones):
    """Aplica pixelado irreversible seguido de desenfoque gaussiano fuerte."""
    resultado = img_bgr.copy()
    alto, ancho = resultado.shape[:2]

    for x, y, w, h in regiones:
        pad_x = max(3, int(w * 0.08))
        pad_y = max(3, int(h * 0.10))
        x0 = max(0, x - pad_x)
        y0 = max(0, y - pad_y)
        x1 = min(ancho, x + w + pad_x)
        y1 = min(alto, y + h + pad_y)
        roi = resultado[y0:y1, x0:x1]
        if roi.size == 0:
            continue

        rh, rw = roi.shape[:2]
        blocks_x = max(2, min(10, rw // 8))
        blocks_y = max(2, min(10, rh // 8))
        pequena = cv2.resize(roi, (blocks_x, blocks_y), interpolation=cv2.INTER_LINEAR)
        pixelado = cv2.resize(pequena, (rw, rh), interpolation=cv2.INTER_NEAREST)

        kernel = max(21, (min(rw, rh) // 2) | 1)
        desenfocado = cv2.GaussianBlur(pixelado, (kernel, kernel), 25)
        resultado[y0:y1, x0:x1] = desenfocado

    return resultado


def anonimizar_imagen_bytes(contenido_bytes, formato='JPEG'):
    """
    Detecta y difumina rostros y patentes en una imagen, elimina metadatos EXIF
    y retorna (bytes_procesados, cantidad_regiones).
    """
    with Image.open(BytesIO(contenido_bytes)) as img:
        img = ImageOps.exif_transpose(img)
        formato_real = (formato or img.format or 'JPEG').upper()
        if formato_real not in ('JPEG', 'PNG'):
            formato_real = 'JPEG'
        if formato_real == 'JPEG' and img.mode not in ('RGB', 'L'):
            img = img.convert('RGB')
        elif formato_real == 'PNG' and img.mode not in ('RGB', 'RGBA', 'L'):
            img = img.convert('RGBA')

        arr = np.array(img)

    if arr.ndim == 2:
        img_bgr = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
    elif arr.shape[2] == 4:
        img_bgr = cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR)
    else:
        img_bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)

    regiones = detectar_regiones_sensibles(img_bgr)
    if regiones:
        img_bgr = difuminar_regiones(img_bgr, regiones)

    img_rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
    salida_pil = Image.fromarray(img_rgb)
    buffer = BytesIO()
    if formato_real == 'PNG':
        salida_pil.save(buffer, format='PNG')
    else:
        salida_pil.save(buffer, format='JPEG', quality=90)
    return buffer.getvalue(), len(regiones)


def anonimizar_archivo_imagen(archivo):
    """
    Recibe un archivo subido (UploadedFile / FieldFile) y retorna un ContentFile
    anonimizado y sin metadatos EXIF conservando el nombre de archivo.
    """
    nombre = os.path.basename(getattr(archivo, 'name', '') or 'imagen.jpg')
    ext = os.path.splitext(nombre)[1].lower()
    formato = 'PNG' if ext == '.png' else 'JPEG'

    posicion = archivo.tell() if hasattr(archivo, 'tell') else None
    try:
        if hasattr(archivo, 'seek'):
            archivo.seek(0)
        contenido = archivo.read()
    finally:
        if posicion is not None and hasattr(archivo, 'seek'):
            archivo.seek(posicion)

    procesado, _ = anonimizar_imagen_bytes(contenido, formato=formato)
    return ContentFile(procesado, name=nombre)


def anonimizar_ruta_en_sitio(ruta_archivo):
    """
    Anonimiza una imagen ya almacenada en disco sobrescribiéndola sin EXIF.
    Retorna la cantidad de regiones difuminadas (0 si no se pudo abrir).
    """
    if not ruta_archivo or not os.path.isfile(ruta_archivo):
        return 0
    ext = os.path.splitext(ruta_archivo)[1].lower()
    formato = 'PNG' if ext == '.png' else 'JPEG'
    try:
        with open(ruta_archivo, 'rb') as f:
            contenido = f.read()
        procesado, total = anonimizar_imagen_bytes(contenido, formato=formato)
        with open(ruta_archivo, 'wb') as f:
            f.write(procesado)
        return total
    except Exception:
        logger.warning('No se pudo anonimizar la imagen en %s', ruta_archivo, exc_info=True)
        return 0


def anonimizar_campo_en_sitio(campo_archivo):
    """
    Anonimiza un FieldFile en sitio sin depender del filesystem local.
    Si existe ruta física (FileSystemStorage), delega a anonimizar_ruta_en_sitio;
    en storages remotos (S3/R2) reescribe el objeto manteniendo su clave.
    """
    if not campo_archivo:
        return 0
    try:
        ruta = campo_archivo.path
    except (NotImplementedError, ValueError, AttributeError):
        ruta = None

    if ruta and os.path.isfile(ruta):
        return anonimizar_ruta_en_sitio(ruta)

    nombre = getattr(campo_archivo, 'name', '') or ''
    if not nombre:
        return 0
    ext = os.path.splitext(nombre)[1].lower()
    formato = 'PNG' if ext == '.png' else 'JPEG'
    try:
        with campo_archivo.open('rb') as fh:
            contenido = fh.read()
        procesado, total = anonimizar_imagen_bytes(contenido, formato=formato)
        storage = campo_archivo.storage
        if storage.exists(nombre):
            storage.delete(nombre)
        guardado = storage.save(nombre, ContentFile(procesado))
        if guardado and guardado != nombre:
            campo_archivo.name = guardado
        return total
    except Exception:
        logger.warning('No se pudo anonimizar el campo de imagen %s', nombre, exc_info=True)
        return 0
