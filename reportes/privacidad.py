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

_FACE_CASCADE_FILES = (
    'haarcascade_frontalface_default.xml',
    'haarcascade_frontalface_alt2.xml',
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


def _detectar_patentes_contornos(gris):
    """
    Heurística complementaria para detectar posibles placas patentes rectangulares
    claras con alto contraste interno (formato chileno típico) no cubiertas por
    los clasificadores Haar.
    """
    alto, ancho = gris.shape[:2]
    if alto < 40 or ancho < 80:
        return []

    suave = cv2.GaussianBlur(gris, (5, 5), 0)
    bordes = cv2.Canny(suave, 80, 200)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 3))
    cerrado = cv2.morphologyEx(bordes, cv2.MORPH_CLOSE, kernel)
    contornos, _ = cv2.findContours(cerrado, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    regiones = []
    area_img = alto * ancho
    for cnt in contornos:
        x, y, w, h = cv2.boundingRect(cnt)
        if w < 45 or h < 14:
            continue
        ratio = w / float(h)
        area = w * h
        if not (2.0 <= ratio <= 5.0):
            continue
        if area < 600 or area > area_img * 0.25:
            continue
        roi = gris[y:y + h, x:x + w]
        roi_bordes = bordes[y:y + h, x:x + w]
        densidad_bordes = float(np.count_nonzero(roi_bordes)) / float(area)
        if np.mean(roi) >= 130 and np.std(roi) >= 28 and 0.08 <= densidad_bordes <= 0.45:
            regiones.append((int(x), int(y), int(w), int(h)))
    return regiones


def detectar_regiones_sensibles(img_bgr):
    """
    Detecta rectángulos (x, y, w, h) de posibles rostros y patentes en una
    imagen BGR.
    """
    if img_bgr is None or img_bgr.size == 0:
        return []

    gris_raw = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    gris = cv2.equalizeHist(gris_raw)
    alto, ancho = gris.shape[:2]

    rostros_clf, patentes_clf = _cargar_cascades()
    regiones = []

    for nombre, clf in rostros_clf:
        detectados = clf.detectMultiScale(
            gris, scaleFactor=1.1, minNeighbors=4, minSize=(24, 24)
        )
        for (x, y, w, h) in detectados:
            regiones.append((int(x), int(y), int(w), int(h)))
        if 'profileface' in nombre:
            gris_inv = cv2.flip(gris, 1)
            detectados_inv = clf.detectMultiScale(
                gris_inv, scaleFactor=1.1, minNeighbors=4, minSize=(24, 24)
            )
            for (x, y, w, h) in detectados_inv:
                regiones.append((int(ancho - x - w), int(y), int(w), int(h)))

    for _, clf in patentes_clf:
        detectados = clf.detectMultiScale(
            gris, scaleFactor=1.1, minNeighbors=3, minSize=(30, 12)
        )
        for (x, y, w, h) in detectados:
            regiones.append((int(x), int(y), int(w), int(h)))

    regiones.extend(_detectar_patentes_contornos(gris_raw))

    # Recortar a los límites de la imagen
    validas = []
    for x, y, w, h in regiones:
        if w <= 0 or h <= 0:
            continue
        x0 = max(0, x)
        y0 = max(0, y)
        x1 = min(ancho, x + w)
        y1 = min(alto, y + h)
        if x1 > x0 and y1 > y0:
            validas.append((x0, y0, x1 - x0, y1 - y0))
    return validas


def difuminar_regiones(img_bgr, regiones):
    """Aplica desenfoque gaussiano fuerte sobre cada región (x, y, w, h)."""
    resultado = img_bgr.copy()
    alto, ancho = resultado.shape[:2]

    for x, y, w, h in regiones:
        pad_x = max(2, int(w * 0.1))
        pad_y = max(2, int(h * 0.1))
        x0 = max(0, x - pad_x)
        y0 = max(0, y - pad_y)
        x1 = min(ancho, x + w + pad_x)
        y1 = min(alto, y + h + pad_y)
        roi = resultado[y0:y1, x0:x1]
        if roi.size == 0:
            continue
        kernel = max(23, (min(x1 - x0, y1 - y0) // 2) | 1)
        desenfocado = cv2.GaussianBlur(roi, (kernel, kernel), 30)
        desenfocado = cv2.GaussianBlur(desenfocado, (kernel, kernel), 30)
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
