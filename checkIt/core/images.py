"""Comprobaciones de una imagen antes de decodificarla."""
import io
import re
import threading

from celery.exceptions import SoftTimeLimitExceeded
from PIL import Image, ImageOps

# Decodificar una foto ocupa según sus píxeles, no según su archivo: una de 1 MB puede pedir
# gigas. Un JPEG se abre ya reducido; PNG y WEBP, enteros
MAX_JPEG_PIXELS = 60_000_000
MAX_OTHER_PIXELS = 25_000_000
MAX_PHOTO_SIDE = 1200
# La instancia de Render tiene 512 MB para la web y Celery
MAX_DECODE_BYTES = 150_000_000
# De una en una: la web atiende varias peticiones a la vez y cuatro fotos así no caben
decode_lock = threading.Lock()
# Lo que cabe en un JPEG normal. Muchas etiquetas pueden apuntar al mismo bloque y Pillow lo
# copia en cada una: con 7 MB de EXIF ocupaba 800 MB
MAX_EXIF_BYTES = 64 * 1024
# Un JPEG progresivo normal lleva unos 10 barridos: repetidos, 177 KB tardan 38 s
MAX_JPEG_SCANS = 100

HEIC_TYPES = ('image/heic', 'image/heif')
# MPO: un JPEG de móvil con otra imagen dentro
TYPE_BY_FORMAT = {'JPEG': 'image/jpeg', 'MPO': 'image/jpeg', 'PNG': 'image/png', 'WEBP': 'image/webp'}
_HEIC_BRANDS = {b'heic', b'heix', b'heim', b'heis', b'hevc', b'hevx', b'mif1', b'msf1'}
# AVIF usa el mismo contenedor y también declara mif1
_AVIF_BRANDS = {b'avif', b'avis'}


# Un marcador JPEG: FF (con relleno FF) y un byte que no es 00, que va dentro de los datos. Basta el
# último FF del relleno: con `\xff+`, una tira larga sin marcador tarda el cuadrado de su longitud
_JPEG_MARKER = re.compile(rb'\xff([\x01-\xfe])')
_SOS, _EOI, _APP1 = 0xDA, 0xD9, 0xE1
_RESTARTS = range(0xD0, 0xD8)


def _has_length(marker):
    """Los segmentos que Pillow y libjpeg se saltan enteros. Con otro marcador antes de los
    datos no coinciden en dónde sigue el archivo, y libjpeg no lo decodifica."""
    return 0xC0 <= marker <= 0xEF and marker not in (0xC8, *range(0xD0, 0xDA)) or marker == 0xFE


def is_unsafe_jpeg(data):
    """Si es un JPEG preparado para gastar CPU o memoria. Hay que mirarlo antes de abrirlo:
    Pillow ya lee el EXIF al abrir. Se para en el fin de la imagen: detrás puede haber otra
    (MPO) o un vídeo (foto en movimiento)."""
    if data[:2] != b'\xff\xd8':
        return False
    scans = exif = 0
    position = 2
    while found := _JPEG_MARKER.search(data, position):
        marker, position = found[1][0], found.end()
        if marker in _RESTARTS:
            continue
        if not _has_length(marker):
            if not scans:
                return True
            if marker == _EOI:
                break
            continue
        length = int.from_bytes(data[position:position + 2], 'big')
        if marker == _SOS:
            scans += 1
        elif marker == _APP1 and data.startswith(b'Exif\x00\x00', position + 2):
            exif += length
        if scans > MAX_JPEG_SCANS or exif > MAX_EXIF_BYTES:
            return True
        position += max(length, 2)
    return False


def has_oversized_exif(image):
    """Con la imagen ya cargada: en un PNG el EXIF puede ir después de los píxeles."""
    return (
        len(image.info.get('exif') or b'') > MAX_EXIF_BYTES
        or len(image.info.get('Raw profile type exif') or '') > 2 * MAX_EXIF_BYTES  # en hexadecimal
    )


def _decode_bytes(image, full_size):
    """Memoria aproximada para decodificarla, tras `draft`. Pillow gasta 4 bytes por píxel, y
    otros 4 al reducirla con transparencia. Un JPEG progresivo guarda además todos sus
    coeficientes, de 2 bytes, a tamaño completo: `draft` no lo evita."""
    total = image.width * image.height * (8 if image.mode in ('RGBA', 'LA', 'PA') else 4)
    if image.info.get('progressive'):
        samples = [(horizontal, vertical) for _, horizontal, vertical, _ in image.layer]
        largest = max(h for h, _ in samples) * max(v for _, v in samples)
        total += 2 * full_size[0] * full_size[1] * sum(h * v for h, v in samples) // largest
    return total


class InvalidPhoto(ValueError):
    """La foto no se puede decodificar."""


class PhotoTooLarge(InvalidPhoto):
    """Tiene demasiados píxeles para decodificarla."""


class UnknownPhotoFormat(InvalidPhoto):
    """No es de ninguno de los formatos admitidos."""


def load_photo(data):
    """(copia, tipo real) de la foto. La copia es RGB, reducida a MAX_PHOTO_SIDE, enderezada (el móvil apunta el giro en
    EXIF) y sin metadatos."""
    if is_unsafe_jpeg(data):
        raise InvalidPhoto('preparada para gastar recursos')
    try:
        with decode_lock, Image.open(io.BytesIO(data), formats=('JPEG', 'PNG', 'WEBP')) as original:
            photo_type = TYPE_BY_FORMAT[original.format]
            limit = MAX_JPEG_PIXELS if photo_type == 'image/jpeg' else MAX_OTHER_PIXELS
            if original.width * original.height > limit:
                raise PhotoTooLarge(original.size)
            full_size = original.size
            original.draft('RGB', (MAX_PHOTO_SIDE, MAX_PHOTO_SIDE))
            if _decode_bytes(original, full_size) > MAX_DECODE_BYTES:
                raise PhotoTooLarge(full_size)
            original.load()
            if has_oversized_exif(original):
                raise InvalidPhoto('EXIF demasiado grande')
            original.thumbnail((MAX_PHOTO_SIDE, MAX_PHOTO_SIDE))
            photo = ImageOps.exif_transpose(original).convert('RGB')
    except (InvalidPhoto, SoftTimeLimitExceeded):
        # El límite de tiempo de una tarea no dice nada de la foto
        raise
    except Image.DecompressionBombError as exc:
        raise PhotoTooLarge() from exc
    except Image.UnidentifiedImageError as exc:
        raise UnknownPhotoFormat() from exc
    except Exception as exc:  # Pillow lanza de todo ante archivos rotos o preparados
        raise InvalidPhoto() from exc
    photo.info.clear()
    return photo, photo_type


def is_heic(data):
    """Si la cabecera es de un HEIC/HEIF. Solo la cabecera: Pillow no lo decodifica."""
    if data[4:8] != b'ftyp':
        return False
    header = data[:min(int.from_bytes(data[:4], 'big'), 256)]
    brands = {header[8:12], *(header[i:i + 4] for i in range(16, len(header), 4))}
    return bool(brands & _HEIC_BRANDS) and not brands & _AVIF_BRANDS


def check_photo(data, declared_type):
    """Tipo real de la foto. Lanza InvalidPhoto si no es una foto admitida o el acta no podría
    mostrarla. El declarado no es de fiar: el navegador suele sacarlo de la extensión.
    HEIC se admite aunque el acta no lo muestre: el original va en el paquete probatorio."""
    if is_heic(data):
        return declared_type if declared_type in HEIC_TYPES else 'image/heic'
    return load_photo(data)[1]
