"""Las facturas que sube el administrador: comprobar lo que son, guardarlas y borrarlas."""
import hashlib
import logging
import os
import unicodedata

from django.core.files.storage import default_storage
from django.db import transaction

from core.images import InvalidPhoto, check_photo
from inspecciones.services.almacen import StorageUnavailable, report_storage_failure

from .models import DOCUMENT_TYPES, FILENAME_MAX, FileDeletion

logger = logging.getLogger(__name__)

MAX_DOCUMENT_BYTES = 10 * 1024 * 1024


class InvalidDocument(ValueError):
    """Por qué no vale el archivo, para enseñarlo."""


def _real_type(data):
    """El tipo por el contenido: ni la extensión ni el tipo que dice el cliente valen."""
    if data.startswith(b'%PDF-') and b'%%EOF' in data[-2048:]:
        return 'application/pdf'
    try:
        found = check_photo(data, '')
    except InvalidPhoto:
        found = None
    if found not in DOCUMENT_TYPES:
        raise InvalidDocument('El archivo no es un PDF, JPG o PNG válido.')
    return found


def _clean_name(name, extension):
    """El nombre que verá quien lo descargue: sin rutas ni caracteres que lo disfracen, y con la
    extensión de lo que es."""
    name = unicodedata.normalize('NFC', str(name or '')).replace('\\', '/').rsplit('/', 1)[-1]
    name = ''.join(c for c in name if unicodedata.category(c)[0] != 'C' and c not in '<>:"|?*').strip(' .')
    stem = os.path.splitext(name)[0].strip(' .') or 'documento'
    return stem[:FILENAME_MAX - len(extension)] + extension


def read_document(upload):
    """Los campos de ClaimDocument que salen del archivo subido, o InvalidDocument."""
    if upload.size > MAX_DOCUMENT_BYTES:
        raise InvalidDocument('El archivo supera el máximo de 10 MB.')
    data = upload.read()
    upload.seek(0)
    content_type = _real_type(data)
    return {
        'content_type': content_type, 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
        'filename': _clean_name(upload.name, DOCUMENT_TYPES[content_type]),
    }


def store_document(document, upload):
    """Sube el archivo sin guardar la fila: fuera de la transacción, que no espere al almacén."""
    try:
        document.file.save(document.filename, upload, save=False)
    except Exception as e:
        report_storage_failure(e, document.item.claim.inspeccion_id)
        raise StorageUnavailable from e


def open_document(document):
    """El archivo ya descargado, o None si no está."""
    try:
        stored = default_storage.open(document.file.name, 'rb')
        stored.file  # S3 lo descarga aquí, y no con la respuesta a medias
        return stored
    except FileNotFoundError:
        return None
    except Exception as e:
        report_storage_failure(e, document.item.claim.inspeccion_id)
        raise StorageUnavailable from e


def drop_files(names):
    """Apunta los archivos para borrarlos tras el commit. Dentro de la transacción que deja de
    usarlos. Los que siga usando otra versión los descarta la tarea."""
    pending = [FileDeletion(name=name) for name in sorted({name for name in names if name})]
    if pending:
        FileDeletion.objects.bulk_create(pending)
        transaction.on_commit(_enqueue_deletions)


def _enqueue_deletions():
    from .tasks import delete_dropped_files
    try:
        delete_dropped_files.apply_async(retry=False)
    except Exception as e:
        # La tarea periódica los borra
        logger.warning('Broker Celery no disponible (%s): archivos pendientes de borrar', type(e).__name__)
