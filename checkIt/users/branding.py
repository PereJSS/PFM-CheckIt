"""Logotipo del cliente: se comprueba, se reduce y se vuelve a codificar antes de guardarlo."""
import io

from PIL import Image, ImageOps

from core.images import decode_lock, has_oversized_exif, is_unsafe_jpeg

MAX_LOGO_BYTES = 2 * 1024 * 1024
# Lo que se guarda en la base de datos, ya procesado
MAX_STORED_BYTES = 200 * 1024
# Decodificar ocupa según los píxeles, no según el archivo
MAX_LOGO_PIXELS = 12_000_000
# De sobra para los 5 cm del acta
MAX_LOGO_SIZE = (800, 400)

NOT_AN_IMAGE = 'El logotipo no se puede leer. Usa un archivo PNG o JPG.'


class InvalidLogo(ValueError):
    """Con el motivo que se enseña a quien lo sube."""


def process_logo(upload):
    """Bytes PNG del logotipo, sin metadatos. El tipo sale del contenido, no de lo que declara
    el cliente. SVG no se admite: puede llevar código."""
    if upload.size > MAX_LOGO_BYTES:
        raise InvalidLogo('El logotipo no puede pesar más de 2 MB.')
    data = upload.read()
    if is_unsafe_jpeg(data):
        raise InvalidLogo(NOT_AN_IMAGE)
    # Hasta el final: al reducirlo y al guardarlo, el original sigue en memoria
    with decode_lock:
        return _process(data)


def _process(data):
    try:
        with Image.open(io.BytesIO(data), formats=('PNG', 'JPEG')) as original:
            if original.width * original.height > MAX_LOGO_PIXELS:
                raise InvalidLogo('El logotipo tiene demasiados píxeles: redúcelo antes de subirlo.')
            # MPO: un JPEG de móvil con otra imagen dentro; se usa la primera
            if original.format != 'MPO' and getattr(original, 'n_frames', 1) > 1:
                raise InvalidLogo('El logotipo no puede ser una imagen animada.')
            original.load()
            if has_oversized_exif(original):
                raise InvalidLogo(NOT_AN_IMAGE)
            image = ImageOps.exif_transpose(original)
            if image.mode.startswith('I'):
                # Gris de 16 bits: Pillow no lo escala y saldría todo blanco
                image = image.convert('I').point(lambda value: value * (1 / 256)).convert('L')
            image = image.convert('RGBA')
    except InvalidLogo:
        raise
    except Exception as exc:  # Pillow lanza de todo ante archivos rotos o preparados
        raise InvalidLogo(NOT_AN_IMAGE) from exc
    if image.getchannel('A').getextrema()[1] == 0:
        raise InvalidLogo('El logotipo es transparente del todo.')
    image.thumbnail(MAX_LOGO_SIZE)
    return _encode(image)


def _encode(image):
    # Una imagen nueva: así no viajan ni el EXIF ni los textos del PNG original
    clean = Image.new('RGBA', image.size)
    clean.paste(image)
    while True:
        out = io.BytesIO()
        clean.save(out, 'PNG', optimize=True)
        if out.tell() <= MAX_STORED_BYTES:
            return out.getvalue()
        # Solo pasa con fotografías: un logotipo de colores planos ocupa unos pocos KB
        clean = clean.resize((max(1, clean.width * 3 // 4), max(1, clean.height * 3 // 4)))
